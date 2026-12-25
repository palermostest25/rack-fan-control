package io.github.palermostest25.fancontrol

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SegmentedButton
import androidx.compose.material3.SegmentedButtonDefaults
import androidx.compose.material3.SingleChoiceSegmentedButtonRow
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.LocalUriHandler
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.delay
import kotlin.math.roundToInt

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ServerScreen(m: AppModel, snack: SnackbarHostState) {
    val s = m.server(m.openId)
    val f = m.floor
    Scaffold(topBar = { TopAppBar({ Text(s?.name ?: "", style = MaterialTheme.typography.titleLarge, maxLines = 1) },
        navigationIcon = { TextButton({ m.leave() }) { Text("‹ All") } }) }, snackbarHost = { SnackbarHost(snack) }) { pad ->
        Box(Modifier.fillMaxSize().padding(pad), Alignment.TopCenter) {
            Column(Modifier.widthIn(max = 720.dp).verticalScroll(rememberScrollState()).padding(horizontal = 16.dp).padding(bottom = 32.dp), Arrangement.spacedBy(14.dp)) {
                m.error?.let { Notice("$it These are the last readings.") }
                when {
                    s == null -> Text("This server is gone.")
                    s.floors && f == null -> Column(Modifier.fillMaxWidth().padding(60.dp), horizontalAlignment = Alignment.CenterHorizontally) { CircularProgressIndicator() }
                    s.floors && f != null -> FloorPage(m, s, f)
                    else -> PlainPage(m, s)
                }
            }
        }
    }
}

@Composable
private fun FloorPage(m: AppModel, s: Server, f: Floor) {
    val admin = m.overview?.admin == true && !s.stale
    if (s.stale) Notice(s.error ?: "Offline: these are the last readings.") else s.error?.let { Notice(it) }
    f.alert?.let { Notice(it, bad = f.status.tone == Tone.BAD) }
    Card {
        Row(Modifier.fillMaxWidth(), Arrangement.SpaceBetween, Alignment.CenterVertically) {
            Text(f.model ?: "", Modifier.weight(1f), color = LocalPalette.current.ink2, style = MaterialTheme.typography.bodyMedium)
            Pill(if (s.stale) s.status else f.status)
        }
        Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
            Readout("Hottest CPU", deg(f.cpu), Modifier.weight(1f), hot = f.cpu != null && f.cpu >= f.cpuEmergency - 8, size = 56.sp)
            Readout("Fans", pct(s.fanPct), Modifier.weight(1f), size = 56.sp)
        }
        Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
            Readout(if (f.mode == "control") "Asked: at least" else "Would ask", pct(f.requested), Modifier.weight(1f), size = 28.sp,
                sub = when { f.mode != "control" -> "nothing is sent"; f.confirmed != null -> "confirmed ${pct(f.confirmed)}"; else -> "being confirmed" })
            if (f.inlet != null) Readout("Inlet air", deg(f.inlet), Modifier.weight(1f), size = 28.sp, sub = f.watts?.let { "${it.roundToInt()} W" })
            else Readout("Hottest drive", deg(f.hottestDrive?.value), Modifier.weight(1f), size = 28.sp, sub = f.hottestDrive?.name)
        }
        f.reason?.let { Text(it.replaceFirstChar(Char::uppercase), color = LocalPalette.current.ink2, style = MaterialTheme.typography.bodyMedium) }
    }
    if (f.runtime.isNotEmpty()) Running(m, f, admin)
    if (admin) AskCard(m, f)
    CurveCard(m, f, admin)
    History(m)
    Fans(f)
    Temperatures(f)
    if (admin) Mode(m, f)
}

@Composable
private fun Running(m: AppModel, f: Floor, admin: Boolean) = Card(title = "Now") {
    var now by remember { mutableLongStateOf(System.currentTimeMillis()) }
    LaunchedEffect(Unit) { while (true) { delay(1000); now = System.currentTimeMillis() } }
    f.runtime.forEach { r ->
        Column {
            Text(r.text, style = MaterialTheme.typography.bodyLarge)
            Text(if (r.left == null) "until cancelled" else "${left(r.left - (now - m.floorAt) / 1000.0)} left", color = LocalPalette.current.ink2, style = MaterialTheme.typography.bodySmall)
            if (admin) Row {
                TextButton({ m.cancel(listOf(r.key)) }, enabled = !m.busy) { Text("Cancel") }
                if (r.left != null) TextButton({ m.extend(r.key) }, enabled = !m.busy) { Text("+30 min") }
            }
        }
    }
}

private enum class Kind(val label: String) { MINIMUM("Minimum"), HOLD("Hold a temperature"), MORE("More cooling"), PROFILE("Profile"), FULL("Full speed") }

@Composable
private fun AskCard(m: AppModel, f: Floor) = Card(title = "Right now") {
    var kind by rememberSaveable { mutableStateOf(Kind.MINIMUM) }
    var least by rememberSaveable { mutableFloatStateOf((f.requested ?: 40.0).toFloat()) }
    var points by rememberSaveable { mutableStateOf(10) }
    var celsius by rememberSaveable { mutableFloatStateOf((f.target ?: 65.0).toFloat()) }
    var profile by rememberSaveable { mutableStateOf(f.profile ?: f.profiles.firstOrNull()?.id ?: "") }
    var minutes by rememberSaveable { mutableStateOf<Int?>(30) }
    val ask = when (kind) {
        Kind.MINIMUM -> Ask.Minimum(least.roundToInt(), minutes)
        Kind.HOLD -> Ask.Target(celsius.roundToInt(), minutes)
        Kind.MORE -> Ask.Boost(points, minutes)
        Kind.PROFILE -> Ask.UseProfile(profile, minutes)
        Kind.FULL -> Ask.Full(minutes)
    }
    LaunchedEffect(ask) { m.previewAsk(ask) }

    Choices(Kind.entries.map { it to it.label }, kind) { kind = it }
    when (kind) {
        Kind.MINIMUM -> Dial("Fans at least", least, 5f..100f, "%") { least = it }
        Kind.HOLD -> Dial("Keep the CPU under", celsius, 40f..f.targetTop.toFloat(), "°C") { celsius = it }
        Kind.MORE -> Choices(listOf(5, 10, 20, 30, 40).map { it to "+$it points" }, points) { points = it }
        Kind.PROFILE -> {
            Choices(f.profiles.map { it.id to it.name }, profile) { profile = it }
            f.profiles.find { it.id == profile }?.note?.let { Text(it, color = LocalPalette.current.ink2, style = MaterialTheme.typography.bodySmall) }
        }
        Kind.FULL -> Text("Every fan at its fastest. Loud.", color = LocalPalette.current.ink2)
    }
    Text("For", color = LocalPalette.current.ink2, style = MaterialTheme.typography.bodySmall)
    Choices(listOf(15 to "15 min", 30 to "30 min", 60 to "1 h", 120 to "2 h", null to "Until cancelled"), minutes) { minutes = it }
    m.preview?.let { p ->
        Column {
            Text(listOfNotNull(p.text, p.floor?.let { "now at least ${pct(it)}" }).joinToString(" · "), color = LocalPalette.current.ink2, style = MaterialTheme.typography.bodySmall)
            p.warnings.forEach { Text(it, color = LocalPalette.current.accent, style = MaterialTheme.typography.bodySmall) }
        }
    }
    Button({ m.ask(ask) }, Modifier.fillMaxWidth().height(50.dp), enabled = !m.busy) { Text("Apply") }
}

@Composable
private fun History(m: AppModel) = Card(title = "History") {
    Choices(listOf(6 to "6 h", 24 to "24 h", 168 to "7 days"), m.hours) { m.showHours(it) }
    Chart(m.history, m.hours)
}

@Composable
private fun Fans(f: Floor) = Card(title = "Fans") {
    val p = LocalPalette.current
    if (f.fans.isEmpty()) Text("No fan readings", color = p.ink2)
    f.fans.forEach { fan ->
        Column(Modifier.semantics(mergeDescendants = true) {}, Arrangement.spacedBy(6.dp)) {
            Row(Modifier.fillMaxWidth(), Arrangement.SpaceBetween) {
                Text(fan.name, style = MaterialTheme.typography.bodyMedium)
                Text(if (!fan.ok) "Fault" else listOfNotNull(pct(fan.pct), fan.rpm?.let { "${it.roundToInt()} RPM" }).joinToString(" · "),
                    color = if (fan.ok) p.ink else p.bad, style = MaterialTheme.typography.bodyMedium)
            }
            BoxWithConstraints(Modifier.fillMaxWidth().height(8.dp)) {
                Box(Modifier.fillMaxWidth().height(8.dp).clip(CircleShape).background(p.rule))
                Box(Modifier.fillMaxWidth(((fan.pct ?: 0.0) / 100).toFloat().coerceIn(0f, 1f)).height(8.dp).clip(CircleShape).background(if (!fan.ok) p.bad else if (fan.fresh) p.cool else p.ink3))
                fan.minimum?.let { Box(Modifier.offset(x = (maxWidth - 3.dp) * (it / 100).toFloat().coerceIn(0f, 1f)).width(3.dp).height(8.dp).background(p.ink)) }
            }
        }
    }
    if (f.fans.any { it.minimum != null }) Text("The mark is the confirmed minimum. The server can always go faster on its own.", color = p.ink3, style = MaterialTheme.typography.bodySmall)
}

@Composable
private fun Temperatures(f: Floor) {
    var all by rememberSaveable { mutableStateOf(false) }
    val rows = f.readings.filter { it.kind != "cpu_core" && it.value != null && it.ok }.sortedByDescending { it.value }
    if (rows.isEmpty()) return
    Card(title = "Temperatures", trailing = { if (rows.size > 6) TextButton({ all = !all }) { Text(if (all) "Fewer" else "All ${rows.size}") } }) {
        (if (all) rows else rows.take(6)).forEach {
            Row(Modifier.fillMaxWidth().semantics(mergeDescendants = true) {}, Arrangement.SpaceBetween) {
                Text(it.name, Modifier.weight(1f).padding(end = 12.dp), style = MaterialTheme.typography.bodyMedium, maxLines = 1)
                Text(deg(it.value), style = MaterialTheme.typography.bodyMedium)
            }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun Mode(m: AppModel, f: Floor) = Card(title = "Mode") {
    var asked by remember { mutableStateOf<String?>(null) }
    val modes = listOf("monitor" to "Monitor", "dry_run" to "Dry run", "control" to "Control")
    SingleChoiceSegmentedButtonRow(Modifier.fillMaxWidth()) {
        modes.forEachIndexed { i, (id, label) ->
            SegmentedButton(f.mode == id, { if (f.mode != id) { if (id == "control" || f.mode == "control") asked = id else m.setMode(id) } },
                SegmentedButtonDefaults.itemShape(i, modes.size), enabled = !m.busy, icon = {}) { Text(label, maxLines = 1) }
        }
    }
    if (f.mode != "control" && f.openChecks.isNotEmpty()) Text("Before Control: " + f.openChecks.joinToString("; "), color = LocalPalette.current.ink2, style = MaterialTheme.typography.bodySmall)
    asked?.let { to ->
        val on = to == "control"
        AlertDialog({ asked = null }, title = { Text(if (on) "Turn control on?" else "Stop controlling?") },
            text = { Text(if (on) "The profile raises the fans' minimum speeds from now on. The server can always go faster on its own."
                else "The native minimums are restored first if the server is cool; otherwise the raised ones stay.") },
            confirmButton = { TextButton({ asked = null; m.setMode(to) }) { Text(if (on) "Turn on" else "Stop") } }, dismissButton = { TextButton({ asked = null }) { Text("Cancel") } })
    }
}

/** A server that is driven by set speeds: its readings, with the web page for its settings. */
@Composable
private fun PlainPage(m: AppModel, s: Server) {
    val uri = LocalUriHandler.current
    s.error?.let { Notice(it) }
    Card {
        Row(Modifier.fillMaxWidth(), Arrangement.SpaceBetween, Alignment.CenterVertically) { Text(s.model ?: "", Modifier.weight(1f), color = LocalPalette.current.ink2); Pill(s.status) }
        Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
            Readout("Hottest CPU", deg(s.cpu), Modifier.weight(1f), size = 56.sp)
            Readout("Fans", pct(s.fanPct), Modifier.weight(1f), size = 56.sp, sub = s.fanRpm?.let { "${it.roundToInt()} RPM" })
        }
        s.reason?.let { Text(it, color = LocalPalette.current.ink2) }
    }
    History(m)
    Card {
        Text("This server's fan settings are on its web page.", color = LocalPalette.current.ink2)
        Button({ uri.openUri("${m.address}/#/server/${s.id}") }, Modifier.fillMaxWidth()) { Text("Open the web page") }
    }
}
