package com.comicgrader.app.auth

import android.content.Context
import com.comicgrader.app.BuildConfig

/**
 * WO-H P1-7: single production choice of identity source.
 *
 * Debug builds keep the dev-fallback per-install UUID against the local
 * backend. Release builds use only the Keystore-backed bearer-token provider.
 * A missing release login fails closed and never sends X-User-Id.
 */
object AppIdentity {

    fun provider(context: Context): IdentityProvider =
        if (BuildConfig.ALLOW_DEV_AUTH) {
            DevIdentityProvider(IdentityRepository.fromContext(context))
        } else {
            BearerIdentityProvider(tokenStore(context))
        }

    fun tokenStore(context: Context): AuthTokenStore = SecureTokenStore.fromContext(context)

    fun authenticator(context: Context, baseUrl: String): okhttp3.Authenticator {
        if (BuildConfig.ALLOW_DEV_AUTH) return okhttp3.Authenticator.NONE
        val store = tokenStore(context)
        return TokenRefreshingAuthenticator(store, AuthenticationClient(baseUrl, store))
    }
}
