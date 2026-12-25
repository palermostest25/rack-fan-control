package io.github.palermostest25.fancontrol

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.autofill.ContentType
import androidx.compose.ui.semantics.contentType
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp

@Composable
fun SignInScreen(m: AppModel) {
    val p = LocalPalette.current
    var address by rememberSaveable { mutableStateOf(m.address) }
    var password by remember { mutableStateOf("") }
    var plain by remember { mutableStateOf(false) }
    fun go() { if (baseUrl(address)?.startsWith("http:") == true) plain = true else m.connect(address, password) }

    Column(Modifier.fillMaxSize().safeDrawingPadding().imePadding().verticalScroll(rememberScrollState()).padding(24.dp),
        Arrangement.Center, Alignment.CenterHorizontally) {
        Column(Modifier.widthIn(max = 440.dp), Arrangement.spacedBy(16.dp)) {
            Text("Fan Control", style = MaterialTheme.typography.headlineMedium)
            Text("The address and password of your Fan Control page. The central page shows every machine.", color = p.ink2, style = MaterialTheme.typography.bodyLarge)
            OutlinedTextField(address, { address = it }, Modifier.fillMaxWidth(), label = { Text("Address") }, placeholder = { Text("192.168.1.20:8444") }, singleLine = true,
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri, imeAction = ImeAction.Next, autoCorrectEnabled = false))
            OutlinedTextField(password, { password = it }, Modifier.fillMaxWidth().semantics { contentType = ContentType.Password }, label = { Text("Password") }, singleLine = true,
                visualTransformation = PasswordVisualTransformation(), keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password, imeAction = ImeAction.Go),
                keyboardActions = KeyboardActions(onGo = { go() }))
            m.signInError?.let { Notice(it) }
            Button({ go() }, Modifier.fillMaxWidth().height(52.dp), enabled = !m.busy && address.isNotBlank()) { Text(if (m.busy) "Connecting…" else "Sign in") }
        }
    }

    m.question?.let { q ->
        AlertDialog(m::decline, title = { Text("Is this your Fan Control?") }, text = {
            Column(Modifier.verticalScroll(rememberScrollState()), Arrangement.spacedBy(10.dp)) {
                Text("${q.base} made its own certificate, as Fan Control does. Your password has not been sent yet. The same fingerprint is on its web page, under Systems:")
                Text(q.fingerprint, fontFamily = FontFamily.Monospace, style = MaterialTheme.typography.bodySmall)
                Text("Trust it once, and from then on the app only talks to this installation.")
            }
        }, confirmButton = { TextButton(m::accept) { Text("Trust and sign in") } }, dismissButton = { TextButton(m::decline) { Text("Cancel") } })
    }
    if (plain) AlertDialog({ plain = false }, title = { Text("Not encrypted") },
        text = { Text("Over http, anyone on the network can read the password. Use it at home only, or set TLS=auto on the server.") },
        confirmButton = { TextButton({ plain = false; m.connect(address, password) }) { Text("Continue") } }, dismissButton = { TextButton({ plain = false }) { Text("Cancel") } })
}
