package io.github.palermostest25.fancontrol

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Surface
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import androidx.lifecycle.viewmodel.compose.viewModel

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        enableEdgeToEdge()
        super.onCreate(savedInstanceState)
        setContent {
            FanControlTheme {
                val m: AppModel = viewModel()
                val owner = LocalLifecycleOwner.current
                val snack = remember { SnackbarHostState() }
                LaunchedEffect(owner, m.signedIn) { if (m.signedIn) owner.lifecycle.repeatOnLifecycle(Lifecycle.State.STARTED) { m.poll() } }
                LaunchedEffect(Unit) { m.lookForUpdate() }
                LaunchedEffect(m.message) { m.message?.let { m.message = null; snack.showSnackbar(it) } }
                Surface(Modifier.fillMaxSize()) {
                    when {
                        !m.signedIn -> SignInScreen(m)
                        m.openId != null -> { BackHandler { m.leave() }; ServerScreen(m, snack) }
                        else -> OverviewScreen(m, snack)
                    }
                }
            }
        }
    }
}
