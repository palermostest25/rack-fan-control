package io.github.palermostest25.fancontrol

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.FilterChip
import androidx.compose.material3.FilterChipDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.unit.TextUnit
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import kotlin.math.roundToInt

@Composable
fun Card(modifier: Modifier = Modifier, title: String? = null, trailing: @Composable () -> Unit = {}, content: @Composable ColumnScope.() -> Unit) {
    Column(modifier.fillMaxWidth().clip(RoundedCornerShape(16.dp)).background(LocalPalette.current.surface).padding(18.dp), Arrangement.spacedBy(12.dp)) {
        if (title != null) Row(Modifier.fillMaxWidth(), Arrangement.SpaceBetween, Alignment.CenterVertically) {
            Text(title, style = MaterialTheme.typography.titleMedium, modifier = Modifier.semantics { heading() })
            trailing()
        }
        content()
    }
}

@Composable
fun Pill(s: Status) {
    val color = LocalPalette.current.of(s.tone)
    Row(Modifier.clip(CircleShape).background(color.copy(alpha = .13f)).padding(horizontal = 11.dp, vertical = 5.dp), Arrangement.spacedBy(7.dp), Alignment.CenterVertically) {
        Box(Modifier.size(7.dp).background(color, CircleShape))
        Text(s.text, color = color, style = MaterialTheme.typography.labelLarge)
    }
}

/** A large value under its name. */
@Composable
fun Readout(label: String, value: String, modifier: Modifier = Modifier, sub: String? = null, hot: Boolean = false, size: TextUnit = 44.sp) {
    val p = LocalPalette.current
    Column(modifier.semantics(mergeDescendants = true) {}) {
        Text(label, color = p.ink2, style = MaterialTheme.typography.bodySmall, maxLines = 1)
        Text(value, color = if (hot) p.accent else p.ink, style = TextStyle(fontFamily = Narrow, fontSize = size, lineHeight = size * 1.12, fontFeatureSettings = "tnum"), maxLines = 1)
        if (sub != null) Text(sub, color = p.ink3, style = MaterialTheme.typography.bodySmall, maxLines = 2)
    }
}

/** In percent, or in turns where the server only tells those. */
@Composable
fun FanReadout(s: Server, modifier: Modifier, size: TextUnit = 44.sp) =
    if (s.fanPct == null && s.fanRpm != null) Readout("Fans, RPM", "${s.fanRpm.roundToInt()}", modifier, size = size) else Readout("Fans", pct(s.fanPct), modifier, size = size)

@Composable
fun Notice(text: String, bad: Boolean = true) {
    val color = if (bad) LocalPalette.current.bad else LocalPalette.current.accent
    Text(text, Modifier.fillMaxWidth().clip(RoundedCornerShape(12.dp)).background(color.copy(alpha = .12f)).padding(14.dp), color = LocalPalette.current.ink,
        style = MaterialTheme.typography.bodyMedium)
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
fun <T> Choices(options: List<Pair<T, String>>, selected: T, enabled: Boolean = true, onSelect: (T) -> Unit) {
    val p = LocalPalette.current
    FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        options.forEach { (value, label) ->
            FilterChip(value == selected, { onSelect(value) }, { Text(label, style = MaterialTheme.typography.labelLarge) }, enabled = enabled, shape = CircleShape,
                colors = FilterChipDefaults.filterChipColors(selectedContainerColor = p.ink, selectedLabelColor = p.bg, labelColor = p.ink2))
        }
    }
}

/** CPU temperature (°C) and fan speed (%), which share one scale from 0 to 100. A gap in the readings stays a gap. */
@Composable
fun Chart(points: List<Point>, hours: Int) {
    val p = LocalPalette.current
    val label = points.mapNotNull { it.cpu }.let { v -> if (v.isEmpty()) "No readings" else "CPU between ${deg(v.min())} and ${deg(v.max())} in the last $hours hours" }
    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
        Canvas(Modifier.fillMaxWidth().height(150.dp).semantics { contentDescription = label }) {
            for (i in 0..4) drawLine(p.rule, Offset(0f, size.height * i / 4), Offset(size.width, size.height * i / 4), 1f)
            val now = System.currentTimeMillis() / 1000.0
            val from = now - hours * 3600
            line(points, from, now, p.cool) { it.fan }
            line(points, from, now, p.accent) { it.cpu }
        }
        Row(Modifier.fillMaxWidth(), Arrangement.SpaceBetween) {
            val f = SimpleDateFormat(if (hours > 24) "EEE d" else "HH:mm", Locale.getDefault())
            listOf(1.0, .5, 0.0).forEach { back ->
                Text(if (back == 0.0) "now" else f.format(Date(System.currentTimeMillis() - (back * hours * 3600_000).toLong())), color = p.ink3, style = MaterialTheme.typography.labelMedium)
            }
        }
        Row(horizontalArrangement = Arrangement.spacedBy(16.dp)) { Legend(p.accent, "CPU °C"); Legend(p.cool, "Fans %"); Text("0–100", color = p.ink3, style = MaterialTheme.typography.labelMedium) }
    }
}

@Composable
private fun Legend(color: Color, text: String) = Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
    Box(Modifier.size(12.dp, 3.dp).background(color, CircleShape))
    Text(text, color = LocalPalette.current.ink2, style = MaterialTheme.typography.labelMedium)
}

@Composable
fun Spark(points: List<Point>, modifier: Modifier) {
    val p = LocalPalette.current
    Canvas(modifier) {
        val now = System.currentTimeMillis() / 1000.0
        line(points, now - 3600, now, p.accent, 20f, 95f) { it.cpu }
    }
}

private fun androidx.compose.ui.graphics.drawscope.DrawScope.line(points: List<Point>, from: Double, to: Double, color: Color, low: Float = 0f, high: Float = 100f, value: (Point) -> Double?) {
    val path = Path()
    var last: Double? = null
    val gap = (to - from) / 24
    for (q in points) {
        val v = value(q)
        if (v == null || q.t < from) { last = null; continue }
        val x = ((q.t - from) / (to - from) * size.width).toFloat()
        val y = size.height * (1 - ((v.toFloat() - low) / (high - low)).coerceIn(0f, 1f))
        if (last == null || q.t - last > maxOf(gap, 900.0)) path.moveTo(x, y) else path.lineTo(x, y)
        last = q.t
    }
    drawPath(path, color, style = Stroke(2.dp.toPx(), cap = StrokeCap.Round, join = StrokeJoin.Round))
}
