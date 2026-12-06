package com.comicgrader.app.auth

import java.net.URI
import java.net.URLDecoder
import java.net.URLEncoder
import java.security.MessageDigest
import java.security.SecureRandom
import java.util.Base64

/**
 * The browser hand-off (M5b contract, mobile/wire_contract_v1.md, "Routes the Android app calls"), used for Sign in with Apple on
 * Android: the app makes a random verifier, opens the web app's hand-off page with its challenge, and the page sends
 * the browser back to `<applicationId>://signin?code=<one-time code>`. The app then redeems the code with the
 * verifier, which never leaves the phone until then and is kept only for the attempt in progress.
 */
object ProviderHandoff {
    const val RETURN_HOST = "signin"

    private val base64Url = Base64.getUrlEncoder().withoutPadding()

    /** 32 random bytes, base64url without padding: 43 characters. */
    fun newVerifier(random: SecureRandom = SecureRandom()): String =
        ByteArray(32).also(random::nextBytes).let(base64Url::encodeToString)

    /** base64url(sha256(verifier)) without padding. */
    fun challenge(verifier: String): String =
        base64Url.encodeToString(MessageDigest.getInstance("SHA-256").digest(verifier.toByteArray(Charsets.US_ASCII)))

    /** Which return address the hand-off page sends the browser to: the beta app's, or the app's. */
    fun returnApp(applicationId: String): String = if (applicationId.endsWith(".beta")) "android-beta" else "android"

    fun startUrl(webBaseUrl: String, provider: String, challenge: String, app: String): String =
        webBaseUrl.trimEnd('/') + "/auth/provider-handoff?provider=" + encode(provider) +
            "&challenge=" + encode(challenge) + "&app=" + encode(app)

    /** The one-time code from this app's own return address, or null for anything else. */
    fun returnCode(uri: String?, applicationId: String): String? {
        if (uri == null) return null
        val parsed = runCatching { URI(uri) }.getOrNull() ?: return null
        if (!parsed.scheme.equals(applicationId, ignoreCase = true)) return null
        if (!parsed.host.equals(RETURN_HOST, ignoreCase = true)) return null
        val query = parsed.rawQuery ?: return null
        return query.split('&').firstNotNullOfOrNull { pair ->
            val name = pair.substringBefore('=')
            if (name != "code" || !pair.contains('=')) null
            else runCatching { URLDecoder.decode(pair.substringAfter('='), "UTF-8") }.getOrNull()
        }?.takeIf { it.isNotBlank() }
    }

    private fun encode(value: String): String = URLEncoder.encode(value, "UTF-8")
}
