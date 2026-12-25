package io.github.palermostest25.fancontrol

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.GridItemSpan
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.LocalUriHandler
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.launch

const val RELEASES = "https://github.com/palermostest25/rack-fan-control/releases/latest"

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun OverviewScreen(m: AppModel, snack: SnackbarHostState) {
    val scope = rememberCoroutineScope()
    val uri = LocalUriHandler.current
    var pulling by remember { mutableStateOf(false) }
    var about by remember { mutableStateOf(false) }
    val seen = m.overview
    Scaffold(topBar = { TopAppBar({ Text("Fan Control", style = MaterialTheme.typography.titleLarge) }, actions = { TextButton({ about = true }) { Text("Account") } }) },
        snackbarHost = { SnackbarHost(snack) }) { pad ->
        PullToRefreshBox(pulling, { scope.launch { pulling = true; m.refresh(); pulling = false } }, Modifier.fillMaxSize().padding(pad)) {
            LazyVerticalGrid(GridCells.Adaptive(340.dp), Modifier.fillMaxSize().padding(horizontal = 16.dp), horizontalArrangement = Arrangement.spacedBy(14.dp),
                verticalArrangement = Arrangement.spacedBy(14.dp)) {
                val wide: androidx.compose.foundation.lazy.grid.LazyGridItemSpanScope.() -> GridItemSpan = { GridItemSpan(maxLineSpan) }
                m.error?.let { e -> item(span = wide) { Notice(if (seen == null) e else "$e These are the last readings.") } }
                m.update?.let { v -> item(span = wide) {
                    Row(Modifier.fillMaxWidth(), Arrangement.SpaceBetween, Alignment.CenterVertically) {
                        Text("App version ${v.removePrefix("v")} is out", color = LocalPalette.current.ink2)
                        TextButton({ uri.openUri(RELEASES) }) { Text("Get it") }
                    }
                } }
                if (seen == null && m.error == null) item(span = wide) { Column(Modifier.fillMaxWidth().padding(60.dp), horizontalAlignment = Alignment.CenterHorizontally) { CircularProgressIndicator() } }
                if (seen != null && seen.servers.isEmpty()) item(span = wide) { Text("No servers yet. Add them on the web page, under Systems.", Modifier.padding(vertical = 40.dp)) }
                items(seen?.servers.orEmpty(), key = { it.id }) { ServerCard(it) { m.open(it.id) } }
                item(span = wide) { Text("", Modifier.height(20.dp)) }
            }
        }
    }
    if (about) AlertDialog({ about = false }, title = { Text("Account") }, text = {
        Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(m.address)
            Text(if (seen?.admin == true) "Signed in as admin" else "Signed in to look only", color = LocalPalette.current.ink2)
            Text("App ${BuildConfig.VERSION_NAME}, server ${seen?.version ?: "—"}", color = LocalPalette.current.ink2)
            TextButton({ uri.openUri(m.address) }) { Text("Open the web page") }
        }
    }, confirmButton = { TextButton({ about = false }) { Text("Close") } }, dismissButton = { TextButton({ about = false; m.signOut() }) { Text("Sign out", color = LocalPalette.current.bad) } })
}

@Composable
private fun ServerCard(s: Server, open: () -> Unit) {
    val p = LocalPalette.current
    Card(Modifier.clip(RoundedCornerShape(16.dp)).clickable(onClickLabel = "Open ${s.name}", onClick = open)) {
        Row(Modifier.fillMaxWidth(), Arrangement.SpaceBetween, Alignment.CenterVertically) {
            Column(Modifier.weight(1f).padding(end = 10.dp)) {
                Text(s.name, style = MaterialTheme.typography.titleMedium, maxLines = 1)
                s.model?.let { Text(it, color = p.ink3, style = MaterialTheme.typography.bodySmall, maxLines = 1) }
            }
            Pill(s.status)
        }
        Row(Modifier.fillMaxWidth(), Arrangement.spacedBy(12.dp)) {
            Readout("Hottest CPU", deg(s.cpu), Modifier.weight(1f))
            Readout("Fans", pct(s.fanPct), Modifier.weight(1f))
            if (s.floors) Readout(if (s.effective == "floor") "At least" else "Would ask", pct(s.confirmed ?: s.requested), Modifier.weight(1f))
            else Readout("Inlet", deg(s.inlet), Modifier.weight(1f))
        }
        Spark(s.spark, Modifier.fillMaxWidth().height(34.dp))
        (s.error ?: s.reason)?.let { Text(it.replaceFirstChar(Char::uppercase), color = if (s.error != null) p.bad else p.ink2, style = MaterialTheme.typography.bodySmall, maxLines = 2) }
    }
}
