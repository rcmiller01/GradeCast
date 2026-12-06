package com.comicgrader.app.auth

/**
 * One authentication header a request must carry. The sealed set keeps the
 * wire shapes explicit: dev-fallback auth is an X-User-Id string; production
 * auth is an Authorization Bearer token.
 */
sealed interface Credential {
    /** Dev-fallback identity: sent as the X-User-Id header. */
    data class UserId(val id: String) : Credential

    /** Production JWT: sent as "Authorization: Bearer <token>". */
    data class BearerToken(val token: String) : Credential
}

/** A header name/value pair derived from a [Credential]. */
data class AuthHeader(val name: String, val value: String)

/**
 * Source of the credentials attached to every API request.
 *
 * Debug uses [DevIdentityProvider]. Beta/release uses
 * [BearerIdentityProvider], which reads the latest Keystore-backed access
 * token for every request.
 */
interface IdentityProvider {
    /**
     * The value for the X-User-Id header. Blocking; resolve before network
     * calls are made in practice. The bearer implementation returns the
     * authenticated subject saved with the token bundle.
     *
     * Kept as the primary seam for the dev-fallback kind; a bearer-capable
     * provider should override [authHeaders] instead.
     */
    fun userId(): String

    /**
     * The exact headers this identity contributes to each request. The
     * default models a [Credential.UserId]; a JWT provider overrides this to
     * yield a [Credential.BearerToken] as "Authorization: Bearer ..." (and
     * may additionally carry its subject as X-User-Id). [AuthHeaderInterceptor]
     * strips any pre-existing values of these names before applying them.
     */
    fun authHeaders(): List<AuthHeader> = listOf(AuthHeader(USER_ID_HEADER, userId()))

    /** True while running without real authentication (dev fallback). */
    val isDevFallback: Boolean

    companion object {
        const val USER_ID_HEADER = "X-User-Id"
        const val AUTHORIZATION_HEADER = "Authorization"
    }
}
