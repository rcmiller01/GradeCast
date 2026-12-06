package com.comicgrader.app.auth

/**
 * No sign-in is stored. An IOException on purpose: inside an asynchronous OkHttp call (every suspend Retrofit
 * call) anything else is rethrown on OkHttp's own thread and ends the app (found on Robert's Pixel, 13 Nov).
 * As an IOException the call simply fails, as for a lost connection, and every caller already handles that.
 */
class AuthenticationRequiredException : java.io.IOException("Authentication is required")

/** Reads the latest access token for every request, including after rotation. */
class BearerIdentityProvider(private val store: AuthTokenStore) : IdentityProvider {
    override fun userId(): String = store.load()?.subject ?: throw AuthenticationRequiredException()

    override fun authHeaders(): List<AuthHeader> = snapshot().bearerHeaders()

    internal fun snapshot(): SessionSnapshot = store.snapshot() ?: throw AuthenticationRequiredException()

    override val isDevFallback: Boolean = false
}

internal fun SessionSnapshot.bearerHeaders(): List<AuthHeader> =
    listOf(AuthHeader(IdentityProvider.AUTHORIZATION_HEADER, "Bearer ${tokens.accessToken}"))
