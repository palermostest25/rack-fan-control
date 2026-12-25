package io.github.palermostest25.fancontrol

import android.app.Application
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

class Question(val base: String, val fingerprint: String, val authority: ByteArray, val password: String)

class AppModel(app: Application) : AndroidViewModel(app) {
    private val store = Store(app)

    var address by mutableStateOf(store.base ?: ""); private set
    var signedIn by mutableStateOf(store.base != null && store.session != null); private set
    var question by mutableStateOf<Question?>(null); private set
    var busy by mutableStateOf(false); private set
    var signInError by mutableStateOf<String?>(null); private set

    var overview by mutableStateOf<Overview?>(null); private set
    var error by mutableStateOf<String?>(null); private set
    var openId by mutableStateOf<String?>(null); private set
    var floor by mutableStateOf<Floor?>(null); private set
    var floorAt by mutableStateOf(0L); private set
    var history by mutableStateOf<List<Point>>(emptyList()); private set
    var hours by mutableStateOf(6); private set
    var preview by mutableStateOf<Preview?>(null); private set
    var message by mutableStateOf<String?>(null)
    var update by mutableStateOf<String?>(null); private set

    private var api: Api = Api(store.base ?: "", store.authority, store.session)
    private var previewing: Job? = null
    private var accepted: Pair<String, ByteArray>? = null  // trusted, but not signed in yet

    // ---- signing in

    fun connect(typed: String, password: String) {
        val base = baseUrl(typed) ?: run { signInError = "Write the address of your Fan Control, like 192.168.1.20:8444"; return }
        address = typed.trim()
        val known = accepted?.takeIf { it.first == base }?.second ?: store.authority.takeIf { store.base == base }
        attempt(base, known, password)
    }

    fun accept() {
        val q = question ?: return
        question = null
        accepted = q.base to q.authority
        attempt(q.base, q.authority, q.password)
    }

    fun decline() { question = null }

    private fun attempt(base: String, authority: ByteArray?, password: String) {
        if (busy) return
        busy = true
        signInError = null
        viewModelScope.launch {
            try {
                val session = withContext(Dispatchers.IO) {
                    val a = Api(base, authority, null)
                    a.check()
                    a.signIn(password)
                }
                store.base = base
                store.authority = authority
                store.session = session ?: ""  // "" for a page without a password
                address = base
                api = Api(base, authority, session)
                overview = null; error = null; signedIn = true
            } catch (e: UntrustedException) {
                question = Question(base, e.fingerprint, e.authority, password)
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                signInError = explain(e)
            } finally {
                busy = false
            }
        }
    }

    fun signOut() {
        val old = api
        viewModelScope.launch(Dispatchers.IO) { old.signOut() }
        store.forget()
        accepted = null
        leave()
        signedIn = false; overview = null; error = null; signInError = null
    }

    private fun failed(e: Exception): String {
        if (e is ApiException && e.status == 401) {  // the session ended, or the password was changed
            store.session = null
            signedIn = false
            signInError = "Sign in again: the session has ended."
        }
        return explain(e)
    }

    // ---- reading

    /** Runs while the app is on screen. */
    suspend fun poll() {
        while (true) {
            refresh()
            delay(if (openId != null) 5000 else 10000)
        }
    }

    suspend fun refresh() {
        if (!signedIn) return
        val a = api
        val id = openId
        try {
            overview = withContext(Dispatchers.IO) { a.overview() }
            error = null
            if (id != null && server(id)?.floors == true) take(id, withContext(Dispatchers.IO) { a.floor(id) })
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            if (a === api) error = failed(e)
        }
    }

    fun server(id: String?) = overview?.servers?.find { it.id == id }

    private fun take(id: String, f: Floor) {
        if (openId != id) return
        floor = f
        floorAt = System.currentTimeMillis()
    }

    fun open(id: String) {
        leave()
        openId = id
        viewModelScope.launch { refresh() }
        showHours(hours)
    }

    fun leave() { draft = null; openId = null; floor = null; history = emptyList(); preview = null }

    fun showHours(h: Int) {
        val id = openId ?: return
        hours = h
        viewModelScope.launch {
            try {
                val points = withContext(Dispatchers.IO) { api.history(id, h * 3600) }
                if (openId == id && hours == h) history = points
            } catch (e: CancellationException) { throw e } catch (e: Exception) { failed(e) }
        }
    }

    // ---- asking

    fun previewAsk(ask: Ask) {
        val id = openId ?: return
        previewing?.cancel()
        previewing = viewModelScope.launch {
            delay(250)
            preview = try { withContext(Dispatchers.IO) { api.preview(id, ask) } } catch (e: CancellationException) { throw e } catch (_: Exception) { null }
        }
    }

    private fun change(done: (Floor) -> String, run: Api.(String) -> Floor) {
        val id = openId ?: return
        if (busy) return
        busy = true
        viewModelScope.launch {
            try {
                val f = withContext(Dispatchers.IO) { api.run(id) }
                take(id, f)
                message = done(f)
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                message = failed(e)
            } finally {
                busy = false
            }
        }
    }

    /** The profile being edited, and what it would ask for now. */
    var draft by mutableStateOf<Profile?>(null); private set
    var draftSays by mutableStateOf<String?>(null); private set
    private var checking: Job? = null

    fun edit(p: Profile?) {
        draft = p
        draftSays = null
        checking?.cancel()
        val id = openId ?: return
        val f = floor ?: return
        if (p == null) return
        checking = viewModelScope.launch {
            delay(300)
            draftSays = try { "${p.name}: now at least ${pct(withContext(Dispatchers.IO) { api.preview(id, f, p) }.floor)}" }
                catch (e: CancellationException) { throw e } catch (e: Exception) { explain(e) }
        }
    }

    fun save() {
        val p = draft ?: return
        val f = floor ?: return
        change({ edit(null); "Saved" }) { save(it, f, p) }
    }

    fun ask(ask: Ask) = change({ if (it.mode == "control") "Applied" else "Saved. Nothing is sent to the fans in this mode" }) { ask(it, ask) }
    fun cancel(keys: List<String>) = change({ "Back to the profile" }) { cancel(it, keys) }
    fun extend(key: String) = change({ "Extended by 30 minutes" }) { extend(it, key, 30) }
    fun setMode(mode: String) = change({ f ->
        when { mode == "monitor" && f.leftRaised != null -> "Raised minimums were left in place: ${f.leftRaised}"
            mode == "control" -> "Control is on"; mode == "dry_run" -> "Dry run"; else -> "Monitoring only" }
    }) { mode(it, mode) }

    // ---- a newer app

    fun lookForUpdate() {
        val now = System.currentTimeMillis()
        viewModelScope.launch {
            if (now - store.checkedAt > 24 * 3600_000L) withContext(Dispatchers.IO) { latestRelease() }?.let { store.latest = it; store.checkedAt = now }
            update = store.latest?.takeIf { newer(it, BuildConfig.VERSION_NAME) && BuildConfig.VERSION_NAME != "0.0.0" }
        }
    }
}
