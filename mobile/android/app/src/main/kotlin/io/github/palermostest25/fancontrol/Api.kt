package io.github.palermostest25.fancontrol

import org.json.JSONException
import org.json.JSONObject
import java.io.ByteArrayInputStream
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URI
import java.net.URL
import java.net.URLEncoder
import java.security.GeneralSecurityException
import java.security.KeyStore
import java.security.MessageDigest
import java.security.SecureRandom
import java.security.cert.CertificateFactory
import java.security.cert.X509Certificate
import java.util.UUID
import javax.net.ssl.HttpsURLConnection
import javax.net.ssl.SSLContext
import javax.net.ssl.SSLException
import javax.net.ssl.TrustManagerFactory
import javax.net.ssl.X509TrustManager

class ApiException(message: String, val status: Int = 0) : IOException(message)

/** The page answered with a certificate nobody vouches for; [fingerprint] is what its owner can compare. */
class UntrustedException(val fingerprint: String, val authority: ByteArray) : IOException("This certificate is not known yet")

/** "192.168.1.20:8444" and "https://fans.lan/#/x" both become a base address; null when it is none. */
fun baseUrl(typed: String): String? {
    val t = typed.trim().ifEmpty { return null }
    val u = runCatching { URI(if ("://" in t) t else "https://$t") }.getOrNull() ?: return null
    val scheme = u.scheme?.lowercase() ?: return null
    if (scheme != "https" && scheme != "http" || u.host.isNullOrBlank() || u.userInfo != null) return null
    return "$scheme://${u.host}${if (u.port > 0) ":${u.port}" else ""}"
}

fun fingerprint(c: X509Certificate): String =
    MessageDigest.getInstance("SHA-256").digest(c.encoded).joinToString(":") { "%02X".format(it) }

private fun certificate(bytes: ByteArray) = CertificateFactory.getInstance("X.509").generateCertificate(ByteArrayInputStream(bytes)) as X509Certificate

private fun trusting(authority: ByteArray): SSLContext {
    val store = KeyStore.getInstance(KeyStore.getDefaultType()).apply { load(null); setCertificateEntry("fan-control", certificate(authority)) }
    val managers = TrustManagerFactory.getInstance(TrustManagerFactory.getDefaultAlgorithm()).apply { init(store) }.trustManagers
    return SSLContext.getInstance("TLS").apply { init(null, managers, null) }
}

/**
 * One Fan Control. [authority] is the certificate of its own authority, accepted by the owner once: from then on only
 * certificates it signed, for this address, are talked to. Without one the phone's own list decides.
 */
class Api(val base: String, private val authority: ByteArray?, private val session: String?) {
    private val sockets by lazy { authority?.let { trusting(it).socketFactory } }

    private fun open(path: String): HttpURLConnection = (URL(base + path).openConnection() as HttpURLConnection).apply {
        connectTimeout = 8000
        readTimeout = 20000
        instanceFollowRedirects = false
        useCaches = false
        setRequestProperty("Accept", "application/json")
        if (this is HttpsURLConnection) sockets?.let { sslSocketFactory = it }
    }

    private fun call(path: String, body: JSONObject? = null): Pair<JSONObject, String?> {
        val c = open(path)
        try {
            session?.let { c.setRequestProperty("Cookie", "session=$it") }
            if (body != null) {
                c.requestMethod = "POST"
                c.doOutput = true
                c.setRequestProperty("Content-Type", "application/json")
                c.outputStream.use { it.write(body.toString().toByteArray()) }
            }
            val status = c.responseCode
            val text = (if (status < 400) c.inputStream else c.errorStream)?.use { it.readBytes().decodeToString() }.orEmpty()
            val json = try { JSONObject(text) } catch (_: JSONException) { null }
            if (status !in 200..299) throw ApiException(json?.optString("error")?.ifBlank { null } ?: "The server answered HTTP $status", status)
            val cookie = c.headerFields.entries.firstOrNull { it.key.equals("Set-Cookie", true) }?.value
                ?.firstNotNullOfOrNull { Regex("^session=([^;]+)").find(it)?.groupValues?.get(1) }
            return (json ?: throw ApiException("This is not a Fan Control page")) to cookie
        } catch (e: ApiException) {
            throw e
        } catch (e: SSLException) {
            throw if (authority != null) ApiException("The certificate is not the one you accepted. Nothing was sent. If you replaced it yourself, sign out and connect again.") else e
        } finally {
            c.disconnect()
        }
    }

    /** Returns when this address is a Fan Control that is trusted; throws [UntrustedException] with what to ask the owner. */
    fun check() {
        try {
            val c = open("/livez")
            val text = try { (if (c.responseCode < 400) c.inputStream else c.errorStream)?.use { it.readBytes().decodeToString() }.orEmpty() } finally { c.disconnect() }
            if (runCatching { JSONObject(text).has("stalled") }.getOrDefault(false).not()) throw ApiException("There is something at this address, but it is not Fan Control")
        } catch (e: SSLException) {
            throw look() ?: ApiException("No secure connection: ${e.message ?: "TLS failed"}. If this page has no https, write http:// in front.")
        }
    }

    /** Fetches the certificate and the authority that signed it. Sends nothing, and what it returns is only a question for the owner. */
    private fun look(): UntrustedException? = try {
        var seen: X509Certificate? = null
        val recorder = @Suppress("CustomX509TrustManager") object : X509TrustManager {
            override fun checkClientTrusted(chain: Array<X509Certificate>, type: String) = throw java.security.cert.CertificateException()
            @Suppress("TrustAllX509TrustManager")
            override fun checkServerTrusted(chain: Array<X509Certificate>, type: String) { seen = chain[0] }
            override fun getAcceptedIssuers() = emptyArray<X509Certificate>()
        }
        val c = open("/ca.crt") as HttpsURLConnection
        c.sslSocketFactory = SSLContext.getInstance("TLS").apply { init(null, arrayOf(recorder), SecureRandom()) }.socketFactory
        val pem = try { if (c.responseCode == 200) c.inputStream.use { it.readBytes() } else null } finally { c.disconnect() }
        val leaf = seen
        if (pem == null || leaf == null) null else {
            val authority = certificate(pem)
            leaf.verify(authority.publicKey)  // the certificate just seen has to be this authority's
            UntrustedException(fingerprint(leaf), authority.encoded)
        }
    } catch (_: IOException) { null } catch (_: GeneralSecurityException) { null }

    /** The session, or null when the server asks for no password. */
    fun signIn(password: String): String? = call("/api/login", JSONObject().put("password", password).put("remember", true)).second

    fun signOut() { runCatching { call("/api/logout", JSONObject()) } }
    fun overview() = Overview.parse(call("/api/overview").first)
    fun floor(id: String) = Floor.parse(call("/api/floor?server=${enc(id)}").first)
    fun history(id: String, seconds: Int) = Point.parse(call("/api/history?server=${enc(id)}&seconds=$seconds").first)
    fun preview(id: String, ask: Ask) = Preview.parse(call("/api/floor/preview?server=${enc(id)}", ask.json()).first)
    fun preview(id: String, f: Floor, p: Profile) = Preview.parse(call("/api/floor/preview?server=${enc(id)}",
        JSONObject().put("config", JSONObject().put("profiles", f.with(p))).put("key", "override").put("profile", p.id).put("minutes", JSONObject.NULL)).first)
    fun save(id: String, f: Floor, p: Profile) = post(id, "config", JSONObject().put("profiles", f.with(p)))
    fun ask(id: String, ask: Ask) = post(id, "ask", ask.json())
    fun cancel(id: String, keys: List<String>) = post(id, "cancel", JSONObject().put("keys", org.json.JSONArray(keys)))
    fun extend(id: String, key: String, minutes: Int) = post(id, "extend", JSONObject().put("key", key).put("minutes", minutes))
    fun mode(id: String, mode: String) = post(id, "mode", JSONObject().put("mode", mode))

    // with an id of its own, so that a repeated tap is done once
    private fun post(id: String, what: String, body: JSONObject) =
        Floor.parse(call("/api/floor/$what?server=${enc(id)}", body.put("id", UUID.randomUUID().toString())).first)

    private fun enc(s: String) = URLEncoder.encode(s, "UTF-8")
}

/** What went wrong, in words for a person. */
fun explain(e: Throwable): String = when (e) {
    is ApiException -> e.message!!
    is java.net.UnknownHostException -> "There is no such address on this network."
    is java.net.SocketTimeoutException, is java.net.ConnectException, is java.net.NoRouteToHostException ->
        "It does not answer. Is the phone on your home network or VPN?"
    is SSLException -> "No secure connection: ${e.message ?: "TLS failed"}"
    is JSONException -> "The answer could not be read. The server may be older than 3.0."
    else -> e.message ?: e.javaClass.simpleName
}

/** The newest released version of the app, or null when GitHub cannot be asked. */
fun latestRelease(): String? = runCatching {
    val c = URL("https://api.github.com/repos/palermostest25/rack-fan-control/releases/latest").openConnection() as HttpURLConnection
    c.connectTimeout = 8000; c.readTimeout = 8000
    c.setRequestProperty("User-Agent", "fan-control-app")
    try { if (c.responseCode == 200) JSONObject(c.inputStream.use { it.readBytes().decodeToString() }).getString("tag_name") else null } finally { c.disconnect() }
}.getOrNull()
