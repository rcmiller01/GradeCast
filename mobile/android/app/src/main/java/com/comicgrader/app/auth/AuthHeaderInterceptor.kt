package com.comicgrader.app.auth

import okhttp3.Interceptor
import okhttp3.Response

/**
 * Applies whatever headers the [IdentityProvider] yields (WO-E: the seam now
 * carries both Credential.UserId via X-User-Id and Credential.BearerToken via
 * "Authorization: Bearer"). Each yielded header name is stripped from the
 * request first so there is never more than one value on the wire, which
 * would make the backend identity ambiguous.
 */
class AuthHeaderInterceptor(private val identityProvider: IdentityProvider) : Interceptor {

    override fun intercept(chain: Interceptor.Chain): Response {
        val snapshot = (identityProvider as? BearerIdentityProvider)?.snapshot()
        val headers = snapshot?.bearerHeaders() ?: identityProvider.authHeaders()
        var builder = chain.request().newBuilder()
        if (snapshot != null) builder.tag(RefreshAttempt::class.java, snapshot.attempt)
        // Strip before adding: a caller-set value must never survive next to
        // the provider's own, and no name may appear twice.
        headers.forEach { builder = builder.removeHeader(it.name) }
        headers.forEach { builder = builder.header(it.name, it.value) }
        return chain.proceed(builder.build())
    }

    companion object {
        const val HEADER = IdentityProvider.USER_ID_HEADER
    }
}
