package io.github.palermostest25.fancontrol

import org.json.JSONArray
import org.json.JSONObject
import kotlin.math.roundToInt

/** What the server's API says, read leniently: a field that is missing or null is null here, never zero. */
private fun JSONObject.num(k: String): Double? = if (isNull(k)) null else optDouble(k).takeIf { it.isFinite() }
private fun JSONObject.str(k: String): String? = if (isNull(k)) null else optString(k).takeIf { it.isNotBlank() }
private fun JSONObject.obj(k: String): JSONObject? = optJSONObject(k)
private fun JSONObject.list(k: String): List<JSONObject> = optJSONArray(k).objects()
private fun JSONArray?.objects(): List<JSONObject> = if (this == null) emptyList() else (0 until length()).mapNotNull { optJSONObject(it) }

enum class Tone { OK, WARN, BAD, QUIET }

data class Overview(val servers: List<Server>, val systems: List<SystemLink>, val admin: Boolean, val auth: Boolean, val version: String) {
    companion object {
        fun parse(o: JSONObject) = Overview(
            servers = o.getJSONArray("servers").objects().map(Server::parse),
            systems = o.list("agents").map { SystemLink(it.str("name") ?: "?", it.str("error")) },
            admin = o.str("role") == "admin" || !o.optBoolean("auth", true),
            auth = o.optBoolean("auth", true),
            version = o.str("version") ?: "?",
        )
    }
}

data class SystemLink(val name: String, val error: String?)

data class Server(
    val id: String, val name: String, val model: String?, val system: String?, val cpu: Double?, val inlet: Double?, val watts: Double?,
    val fanPct: Double?, val fanRpm: Double?, val phase: String?, val effective: String?, val failsafe: Boolean, val error: String?, val stale: Boolean,
    val requested: Double?, val confirmed: Double?, val profile: String?, val reason: String?, val updated: Double?, val floors: Boolean,
    val spark: List<Point>,
) {
    val status: Status
        get() = when {
            stale -> Status("Offline", Tone.BAD)
            error != null -> Status("No reading", Tone.BAD)
            floors -> Status.of(phase, profile)
            failsafe -> Status("Failsafe", Tone.WARN)
            effective == "monitor" -> Status("Monitoring", Tone.OK)
            effective == null -> Status("Starting", Tone.QUIET)
            else -> Status(effective.replaceFirstChar(Char::uppercase), Tone.OK)
        }

    companion object {
        fun parse(o: JSONObject) = Server(
            id = o.getString("id"), name = o.str("name") ?: o.getString("id"), model = o.str("model"), system = o.str("agent_name"),
            cpu = o.num("cpu_temp"), inlet = o.num("inlet"), watts = o.num("watts"), fanPct = o.num("fan_pct"), fanRpm = o.num("fan_rpm"),
            phase = o.str("phase"), effective = o.str("effective"), failsafe = o.optBoolean("failsafe"), error = o.str("error"), stale = o.optBoolean("stale"),
            requested = o.num("requested"), confirmed = o.num("confirmed"), profile = o.str("profile"), reason = o.str("reason"), updated = o.num("updated"),
            floors = o.str("semantics") == "minimum_floor",
            spark = o.optJSONArray("spark").let { a ->
                if (a == null) emptyList() else (0 until a.length()).mapNotNull { i ->
                    a.optJSONArray(i)?.let { p -> Point(p.optDouble(0), p.optDouble(1).takeIf(Double::isFinite), null) }
                }
            },
        )
    }
}

data class Status(val text: String, val tone: Tone) {
    companion object {
        fun of(phase: String?, profile: String? = null) = when (phase) {
            "monitoring" -> Status("Monitoring", Tone.OK)
            "dry run" -> Status("Dry run", Tone.WARN)
            "active" -> Status(profile ?: "Active", Tone.OK)
            "testing" -> Status("Testing", Tone.WARN)
            "handover" -> Status("Handing back", Tone.WARN)
            "emergency" -> Status("Emergency cooling", Tone.BAD)
            "failsafe" -> Status("Failsafe", Tone.WARN)
            "degraded" -> Status("Degraded", Tone.BAD)
            "reconnecting" -> Status("Reconnecting", Tone.WARN)
            "security" -> Status("Security stop", Tone.BAD)
            else -> Status("Starting", Tone.QUIET)
        }
    }
}

data class Point(val t: Double, val cpu: Double?, val fan: Double?) {
    companion object {
        fun parse(o: JSONObject): List<Point> = o.list("points").map { Point(it.optDouble("t"), it.num("cpu"), it.num("fanpct") ?: it.num("speed")) }
    }
}

data class Fan(val number: Int, val name: String, val pct: Double?, val rpm: Double?, val ok: Boolean, val fresh: Boolean, val minimum: Double?)
data class Reading(val key: String, val name: String, val kind: String, val value: Double?, val ok: Boolean)
data class Request(val key: String, val text: String, val left: Double?, val by: String?)

/** A point of a curve: at this temperature, at least this percent. */
data class CurvePoint(val celsius: Double, val percent: Double)

data class Curve(val name: String, val source: String, val points: List<CurvePoint>, private val raw: JSONObject) {
    fun at(t: Double): Double {
        if (t <= points.first().celsius) return points.first().percent
        for ((a, b) in points.zipWithNext()) if (t <= b.celsius) return a.percent + (b.percent - a.percent) * (t - a.celsius) / (b.celsius - a.celsius)
        return points.last().percent
    }

    /** A point stays between its neighbours: temperatures rise, and a floor never falls as it gets hotter. */
    fun moved(i: Int, t: Double, v: Double): Curve {
        val lo = points.getOrNull(i - 1)
        val hi = points.getOrNull(i + 1)
        val p = CurvePoint(t.roundToInt().toDouble().coerceIn((lo?.celsius ?: 9.0) + 1, (hi?.celsius ?: 111.0) - 1), v.roundToInt().toDouble().coerceIn(lo?.percent ?: 0.0, hi?.percent ?: 100.0))
        return copy(points = points.toMutableList().also { it[i] = p })
    }

    fun added(t: Double): Curve {
        val c = t.roundToInt().toDouble()
        return if (points.size >= 20 || points.any { it.celsius == c }) this else copy(points = (points + CurvePoint(c, at(c).roundToInt().toDouble())).sortedBy { it.celsius })
    }

    fun removed(i: Int) = if (points.size <= 2) this else copy(points = points.filterIndexed { n, _ -> n != i })

    fun json() = JSONObject(raw.toString()).put("points", JSONArray(points.map { JSONArray(listOf(it.celsius, it.percent)) }))

    companion object {
        fun parse(o: JSONObject) = Curve(o.str("name") ?: "Curve", o.str("source") ?: "cpu", o.getJSONArray("points").let { a ->
            (0 until a.length()).map { i -> a.getJSONArray(i).let { CurvePoint(it.getDouble(0), it.getDouble(1)) } } }, o)
    }
}

data class Profile(val id: String, val name: String, val note: String?, val least: Double, val most: Double, val target: Double?, val curves: List<Curve>, private val raw: JSONObject) {
    /** The whole profile as the server keeps it, with what was edited: what the app does not know stays as it was. */
    fun json(): JSONObject = JSONObject(raw.toString()).put("min_floor", least).put("max_floor", most).put("target", target ?: JSONObject.NULL).put("curves", JSONArray(curves.map { it.json() }))
    fun with(i: Int, c: Curve) = copy(curves = curves.toMutableList().also { it[i] = c })

    companion object {
        fun parse(id: String, o: JSONObject) = Profile(id, o.str("name") ?: id, o.str("note"), o.num("min_floor") ?: 0.0, o.num("max_floor") ?: 100.0, o.num("target"),
            o.list("curves").map(Curve::parse), o)
    }
}

data class Supply(val name: String, val ok: Boolean, val state: String)

data class Floor(
    val phase: String?, val phaseWhy: String?, val mode: String, val model: String?, val cpu: Double?, val inlet: Double?, val watts: Double?,
    val reason: String?, val requested: Double?, val confirmed: Double?, val profile: String?, val target: Double?, val targetUnmet: Boolean,
    val fans: List<Fan>, val readings: List<Reading>, val runtime: List<Request>, val profiles: List<Profile>, val supplies: List<Supply>,
    val openChecks: List<String>, val leftRaised: String?, val cpuEmergency: Double, val inletAlert: Double,
) {
    val profileName get() = profiles.find { it.id == profile }?.name
    val status get() = Status.of(phase, profileName)
    val targetTop get() = minOf(90.0, cpuEmergency - 3)
    /** Every profile, with [edited] in the place of the one it came from. */
    fun with(edited: Profile): JSONObject = JSONObject().apply { profiles.forEach { put(it.id, (if (it.id == edited.id) edited else it).json()) } }

    /** What a curve follows, now. */
    fun now(source: String): Double? {
        val kind = when (source) { "cpu" -> "cpu_package"; "storage" -> "storage"; "inlet" -> "inlet"; else -> null }
        return readings.filter { it.ok && it.value != null && (if (kind != null) it.kind == kind else it.key == source) }.maxOfOrNull { it.value!! }
    }
    val hottestDrive get() = readings.filter { it.kind == "storage" && it.ok && it.value != null }.maxByOrNull { it.value!! }

    /** The one thing to say on top, or null. */
    val alert: String?
        get() = when {
            phase in setOf("emergency", "failsafe", "degraded", "security", "reconnecting") -> phaseWhy ?: status.text
            targetUnmet -> "The target of ${target?.roundToInt()}°C cannot be reached: the fans are at their most and it is still warmer."
            inlet != null && inlet >= inletAlert -> "The air going in is ${inlet.roundToInt()}°C. Fans cannot cool the room."
            leftRaised != null -> "Raised minimums were left in place: $leftRaised"
            supplies.any { !it.ok } -> supplies.filter { !it.ok }.joinToString("; ") { "${it.name}: ${it.state}" }
            else -> null
        }

    companion object {
        fun parse(o: JSONObject): Floor {
            val config = o.getJSONObject("config")
            val safety = config.obj("safety") ?: JSONObject()
            val runtime = o.obj("runtime") ?: JSONObject()
            val profiles = config.obj("profiles") ?: JSONObject()
            return Floor(
                phase = o.str("phase"), phaseWhy = o.str("phase_why"), mode = o.str("mode") ?: "monitor", model = o.str("model"),
                cpu = o.num("cpu"), inlet = o.num("inlet"), watts = o.num("watts"), reason = o.str("reason"),
                requested = o.num("requested"), confirmed = o.num("confirmed"), profile = o.str("profile"),
                target = o.obj("target")?.num("celsius"), targetUnmet = o.obj("target")?.optBoolean("unmet") == true,
                fans = o.list("fans").map { Fan(it.optInt("n"), it.str("name") ?: "Fan", it.num("pct"), it.num("rpm"), it.optBoolean("ok", true), it.str("quality") == "ok", it.num("minimum")) },
                readings = o.list("readings").map { Reading(it.str("key") ?: "", it.str("name") ?: "", it.str("kind") ?: "", it.num("value"), it.str("quality") == "ok") },
                runtime = runtime.keys().asSequence().mapNotNull { k -> runtime.obj(k)?.let { Request(k, it.str("text") ?: k, it.num("left"), it.str("by")) } }.toList(),
                profiles = profiles.keys().asSequence().mapNotNull { k -> profiles.obj(k)?.let { Profile.parse(k, it) } }.toList(),
                supplies = o.list("supplies").map { Supply(it.str("name") ?: "Power supply", it.optBoolean("ok", true), it.str("state") ?: "") },
                openChecks = o.list("checks").filter { it.opt("ok") != true }.map { listOfNotNull(it.str("label"), it.str("detail")).joinToString(": ") },
                leftRaised = o.obj("left_raised")?.str("why"),
                cpuEmergency = safety.num("cpu_emergency") ?: 85.0, inletAlert = safety.num("inlet_alert") ?: 35.0,
            )
        }
    }
}

data class Preview(val text: String, val floor: Double?, val warnings: List<String>) {
    companion object {
        fun parse(o: JSONObject) = Preview(o.str("text") ?: "", o.num("floor"),
            o.optJSONArray("warnings").let { a -> if (a == null) emptyList() else (0 until a.length()).map { a.optString(it) } })
    }
}

/** What can be asked for, for a while. [minutes] null: until cancelled. */
sealed interface Ask {
    val minutes: Int?
    fun json(): JSONObject

    data class Boost(val points: Int, override val minutes: Int?) : Ask {
        override fun json() = body("boost").put("points", points).put("scope", "all")
    }
    data class Target(val celsius: Int, override val minutes: Int?) : Ask {
        override fun json() = body("target").put("celsius", celsius).put("scope", "all")
    }
    data class Minimum(val pct: Int, override val minutes: Int?) : Ask {
        override fun json() = body("absolute").put("pct", pct).put("scope", "all")
    }
    data class UseProfile(val id: String, override val minutes: Int?) : Ask {
        override fun json() = body("override").put("profile", id)
    }
    data class Full(override val minutes: Int?) : Ask {
        override fun json() = body("full")
    }

    fun body(key: String): JSONObject = JSONObject().put("key", key).put("minutes", minutes ?: JSONObject.NULL)
}

fun deg(v: Double?) = if (v == null) "—" else "${v.roundToInt()}°"
fun pct(v: Double?) = if (v == null) "—" else "${v.roundToInt()}%"

fun left(seconds: Double): String {
    val s = seconds.toLong().coerceAtLeast(0)
    return when {
        s >= 86400 -> "${s / 86400} d ${s % 86400 / 3600} h"
        s >= 3600 -> "${s / 3600} h ${s % 3600 / 60} min"
        s >= 60 -> "${s / 60} min"
        else -> "$s s"
    }
}

/** Whether version [a] is newer than [b]; anything that is no version never is. */
fun newer(a: String, b: String): Boolean {
    fun parts(v: String): List<Int>? {
        return v.removePrefix("v").split("-")[0].split(".").map { it.toIntOrNull() ?: return null }
    }
    val x = parts(a) ?: return false
    val y = parts(b) ?: return false
    for (i in 0 until maxOf(x.size, y.size)) {
        val d = x.getOrElse(i) { 0 } - y.getOrElse(i) { 0 }
        if (d != 0) return d > 0
    }
    return false
}
