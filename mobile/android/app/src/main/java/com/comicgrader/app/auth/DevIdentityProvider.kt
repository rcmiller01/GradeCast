package com.comicgrader.app.auth

import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import java.util.UUID

/**
 * Stable per-install identity for dev builds, persisted in DataStore.
 *
 * Matches the backend dev-fallback auth chain (see impressable-node
 * app/core/auth.py): JWT claim -> X-User-Id header -> anonymous-dev. With no
 * JWT yet, our X-User-Id is what identifies this install. TODO(auth):
 * replace with a Cognito-backed IdentityProvider when real auth lands;
 * call sites will not change.
 */
class DevIdentityProvider(
    private val repository: IdentityRepository,
) : IdentityProvider {

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

    @Volatile
    private var cached: String? = null

    override val isDevFallback: Boolean = true

    override fun userId(): String {
        cached?.let { return it }
        // First call may be from an OkHttp thread; block once, then cached.
        return runBlocking {
            val id = repository.getOrCreateInstallId()
            cached = id
            id
        }
    }

    /** Warm the cache asynchronously (e.g. app start) so the first request never blocks. */
    fun warmUp() {
        scope.launch { userId() }
    }

    /**
     * WO-H gate fix: dev-fallback requests also carry the backend's
     * documented development tier override (X-User-Tier, see impressable-node
     * app/core/permissions.py precedence rule 2). Without it every debug
     * install resolves to the anonymous Free tier and /grading-pipeline/grade
     * 403s with feature_locked, so no debug build can ever exercise the
     * submission path it ships. Debug-only by construction: this provider is
     * never selected in release builds (see AppIdentity).
     */
    override fun authHeaders(): List<AuthHeader> =
        listOf(
            AuthHeader(IdentityProvider.USER_ID_HEADER, userId()),
            AuthHeader("X-User-Tier", "pro"),
        )

    companion object {
        fun newUuid(): String = UUID.randomUUID().toString()
    }
}
