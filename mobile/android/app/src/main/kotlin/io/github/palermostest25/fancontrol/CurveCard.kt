package io.github.palermostest25.fancontrol

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.gestures.drag
import androidx.compose.foundation.gestures.waitForUpOrCancellation
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Slider
import androidx.compose.material3.SliderDefaults
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.drawText
import androidx.compose.ui.text.rememberTextMeasurer
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlin.math.hypot
import kotlin.math.roundToInt

private const val COLD = 15.0
private const val HOT = 100.0

/** A slider that says its value, with steps of one for the last bit. */
@Composable
fun Dial(label: String, value: Float, range: ClosedFloatingPointRange<Float>, unit: String, onChange: (Float) -> Unit) = Column {
    Row(Modifier.fillMaxWidth(), Arrangement.SpaceBetween, Alignment.CenterVertically) {
        Text(label, style = MaterialTheme.typography.bodyMedium)
        Row(verticalAlignment = Alignment.CenterVertically) {
            Step("−", "Lower: $label") { onChange((value.roundToInt() - 1f).coerceIn(range)) }
            Text("${value.roundToInt()}$unit", style = MaterialTheme.typography.titleMedium)
            Step("+", "Raise: $label") { onChange((value.roundToInt() + 1f).coerceIn(range)) }
        }
    }
    Slider(value.coerceIn(range), { onChange(it.roundToInt().toFloat()) }, Modifier.semantics { contentDescription = label }, valueRange = range,
        colors = SliderDefaults.colors(inactiveTrackColor = LocalPalette.current.rule))
}

@Composable
private fun Step(text: String, says: String, enabled: Boolean = true, run: () -> Unit) =
    TextButton(run, Modifier.semantics { contentDescription = says }, enabled) { Text(text, style = MaterialTheme.typography.titleLarge) }

/** The curves of a profile, with points to drag as in a PC's fan tool. */
@Composable
fun CurveCard(m: AppModel, f: Floor, admin: Boolean) = Card(title = "Fan curve") {
    val palette = LocalPalette.current
    var shown by remember { mutableStateOf(f.profile ?: f.profiles.first().id) }
    var which by remember { mutableIntStateOf(0) }
    var picked by remember { mutableStateOf<Int?>(null) }
    val saved = f.profiles.find { it.id == shown } ?: f.profiles.first()
    val p = m.draft?.takeIf { it.id == saved.id } ?: saved
    val dirty = m.draft != null

    // stays in its place while there is something to save: the graph must not move under the finger
    Choices(f.profiles.map { it.id to if (it.id == f.profile) "${it.name} · in use" else it.name }, saved.id, !dirty) { shown = it; which = 0; picked = null }
    if (p.curves.size > 1) Choices(p.curves.mapIndexed { i, c -> i to c.name }, which.coerceAtMost(p.curves.size - 1)) { which = it; picked = null }

    p.curves.getOrNull(which.coerceIn(0, maxOf(0, p.curves.size - 1)))?.let { c ->
        val i = which.coerceIn(0, p.curves.size - 1)
        Graph(c, p, f.now(c.source), if (c.source == "cpu") f.cpuEmergency else null, picked, admin, { picked = it }) { m.edit(p.with(i, it)) }
        val at = picked?.takeIf { it < c.points.size }
        if (admin && at != null) {
            val q = c.points[at]
            Row(Modifier.fillMaxWidth(), Arrangement.SpaceBetween, Alignment.CenterVertically) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Step("−", "Cooler") { m.edit(p.with(i, c.moved(at, q.celsius - 1, q.percent))) }
                    Text("${q.celsius.roundToInt()}°C")
                    Step("+", "Warmer") { m.edit(p.with(i, c.moved(at, q.celsius + 1, q.percent))) }
                }
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Step("−", "Slower") { m.edit(p.with(i, c.moved(at, q.celsius, q.percent - 1))) }
                    Text("${q.percent.roundToInt()}%")
                    Step("+", "Faster") { m.edit(p.with(i, c.moved(at, q.celsius, q.percent + 1))) }
                }
            }
            if (c.points.size > 2) TextButton({ picked = null; m.edit(p.with(i, c.removed(at))) }) { Text("Remove this point", color = palette.bad) }
        } else if (admin) Text("Drag a point, or tap the graph to add one.", color = palette.ink3, style = MaterialTheme.typography.bodySmall)
    }

    if (admin) {
        Dial("Never below", p.least.toFloat(), 0f..100f, "%") { m.edit(p.copy(least = it.toDouble(), most = maxOf(p.most, it.toDouble(), 10.0))) }
        Dial("Never ask above", p.most.toFloat(), 10f..100f, "%") { m.edit(p.copy(most = it.toDouble(), least = minOf(p.least, it.toDouble()))) }
        Text("The limit gives way close to the emergency temperature, and the server can always go faster on its own.", color = palette.ink3, style = MaterialTheme.typography.bodySmall)
        Row(Modifier.fillMaxWidth(), Arrangement.SpaceBetween, Alignment.CenterVertically) {
            Text("Hold a CPU temperature", style = MaterialTheme.typography.bodyMedium)
            Switch(p.target != null, { m.edit(p.copy(target = if (it) 65.0 else null)) }, Modifier.semantics { contentDescription = "Hold a CPU temperature" })
        }
        p.target?.let { t -> Dial("Keep the CPU under", t.toFloat(), 40f..f.targetTop.toFloat(), "°C") { m.edit(p.copy(target = it.toDouble())) } }
        if (dirty) {
            m.draftSays?.let { Text(it, color = palette.ink2, style = MaterialTheme.typography.bodySmall) }
            Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                OutlinedButton({ picked = null; m.edit(null) }, Modifier.weight(1f)) { Text("Discard") }
                Button({ m.save() }, Modifier.weight(1f), enabled = !m.busy) { Text("Save") }
            }
        }
    } else Text("From ${pct(p.least)} to ${pct(p.most)}" + (p.target?.let { ", keeping the CPU under ${it.roundToInt()}°C" } ?: ""), color = palette.ink2, style = MaterialTheme.typography.bodySmall)
}

@Composable
private fun Graph(curve: Curve, p: Profile, now: Double?, emergency: Double?, picked: Int?, admin: Boolean, pick: (Int?) -> Unit, change: (Curve) -> Unit) {
    val palette = LocalPalette.current
    val current by rememberUpdatedState(curve)
    val measure = rememberTextMeasurer()
    val small = TextStyle(fontFamily = Archivo, fontSize = 11.sp, color = palette.ink3)
    val says = "${curve.name}: " + curve.points.joinToString { "${it.celsius.roundToInt()} degrees, ${it.percent.roundToInt()} percent" }
    val touch = if (!admin) Modifier else Modifier.pointerInput(Unit) {
        val area = Area(size.width.toFloat(), size.height.toFloat(), density)
        awaitEachGesture {
            val down = awaitFirstDown()
            val near = current.points.indices.minByOrNull { (area.at(current.points[it]) - down.position).getDistance() }
                ?.takeIf { (area.at(current.points[it]) - down.position).let { d -> hypot(d.x, d.y) } < 28.dp.toPx() }
            if (near != null) {
                down.consume()
                pick(near)
                drag(down.id) { it.consume(); change(current.moved(near, area.celsius(it.position.x), area.percent(it.position.y))) }
            } else waitForUpOrCancellation()?.let { up ->
                val t = area.celsius(up.position.x)
                if (t in 16.0..99.0) { val c = current.added(t); if (c != current) { change(c); pick(c.points.indexOfFirst { it.celsius == t.roundToInt().toDouble() }) } }
            }
        }
    }
    Canvas(Modifier.fillMaxWidth().height(230.dp).testTag("curve").semantics { contentDescription = says }.then(touch)) {
        val a = Area(size.width, size.height, density)
        for (v in 0..100 step 25) {
            drawLine(palette.rule, Offset(a.left, a.y(v.toDouble())), Offset(a.right, a.y(v.toDouble())), 1f)
            val t = measure.measure("$v%", small)
            drawText(t, topLeft = Offset(a.left - t.size.width - 6 * density, a.y(v.toDouble()) - t.size.height / 2))
        }
        for (c in 20..100 step 20) measure.measure("$c°", small).let { drawText(it, topLeft = Offset((a.x(c.toDouble()) - it.size.width / 2).coerceAtMost(size.width - it.size.width), a.bottom + 5 * density)) }
        val shade = palette.ink.copy(alpha = .07f)
        if (p.least > 0) drawRect(shade, Offset(a.left, a.y(p.least)), Size(a.right - a.left, a.bottom - a.y(p.least)))
        if (p.most < 100) drawRect(shade, Offset(a.left, a.top), Size(a.right - a.left, a.y(p.most) - a.top))
        emergency?.let { drawLine(palette.bad.copy(alpha = .6f), Offset(a.x(it), a.top), Offset(a.x(it), a.bottom), 1.5f * density) }
        val line = Path().apply {
            moveTo(a.left, a.y(curve.points.first().percent))
            curve.points.forEach { a.at(it).let { q -> lineTo(q.x, q.y) } }
            lineTo(a.right, a.y(curve.points.last().percent))
        }
        drawPath(line, palette.ink, style = Stroke(2.5f * density, cap = StrokeCap.Round, join = StrokeJoin.Round))
        now?.let {
            val here = Offset(a.x(it), a.y(curve.at(it)))
            drawLine(palette.accent, here, Offset(here.x, a.bottom), 1.5f * density)
            drawCircle(palette.accent, 5 * density, here)
            val t = measure.measure("${it.roundToInt()}° now", small.copy(color = palette.accent))
            drawText(t, topLeft = Offset(if (it > 75) here.x - t.size.width - 6 * density else here.x + 6 * density, a.bottom - t.size.height - 3 * density))
        }
        curve.points.forEachIndexed { i, q ->
            drawCircle(palette.surface, (if (i == picked) 11 else 8) * density, a.at(q))
            drawCircle(if (i == picked) palette.accent else palette.ink, (if (i == picked) 9 else 6) * density, a.at(q))
        }
    }
}

/** Where temperatures and percents are on the graph. */
private class Area(width: Float, height: Float, density: Float) {
    val left = 38 * density
    val right = width - 12 * density
    val top = 12 * density
    val bottom = height - 24 * density
    fun x(t: Double) = (left + (t.coerceIn(COLD, HOT) - COLD) / (HOT - COLD) * (right - left)).toFloat()
    fun y(v: Double) = (bottom - v / 100 * (bottom - top)).toFloat()
    fun at(p: CurvePoint) = Offset(x(p.celsius), y(p.percent))
    fun celsius(x: Float) = COLD + (x - left) / (right - left) * (HOT - COLD)
    fun percent(y: Float) = ((bottom - y) / (bottom - top) * 100).toDouble()
}
