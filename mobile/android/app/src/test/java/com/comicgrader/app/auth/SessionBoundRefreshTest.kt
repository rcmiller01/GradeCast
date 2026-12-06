package com.comicgrader.app.auth

import com.comicgrader.app.network.NetworkModule
import kotlinx.coroutines.test.runTest
import okhttp3.Request
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class SessionBoundRefreshTest {
    private val original = StoredAuthTokens("old", "old-refresh", "account-a", 0)
    private val replacement = StoredAuthTokens("new", "new-refresh", "account-b", 900)
    private val store = InMemoryAuthTokenStore(original)

    @Test fun delayed401AfterAccountSwitch() = delayed401(replacement)
    @Test fun delayed401AfterNewLoginToSameAccount() = delayed401(replacement.copy(subject = original.subject))

    private fun delayed401(next: StoredAuthTokens) {
        MockWebServer().use { server ->
            server.dispatcher = object : Dispatcher() {
                override fun dispatch(request: RecordedRequest): MockResponse {
                    if (request.getHeader("Authorization") == "Bearer old") store.save(next)
                    return MockResponse().setResponseCode(401)
                }
            }
            val auth = AuthenticationClient(server.url("/").toString(), store)
            val http = NetworkModule.okHttp(BearerIdentityProvider(store), TokenRefreshingAuthenticator(store, auth))
            http.newCall(Request.Builder().url(server.url("/fixture")).build()).execute().use {
                assertEquals(401, it.code)
            }
            assertEquals("The original request must stop at its first 401", 1, server.requestCount)
            assertEquals(next, store.load())
        }
    }

    @Test fun delayed401CanRetryAfterRotationWithinItsSession() {
        MockWebServer().use { server ->
            val auth = AuthenticationClient(server.url("/").toString(), store)
            server.dispatcher = object : Dispatcher() {
                override fun dispatch(request: RecordedRequest): MockResponse {
                    if (request.path == "/api/auth/refresh") {
                        return MockResponse().setBody(
                            """{"access_token":"rotated","refresh_token":"rotated-refresh","expires_in":900}""",
                        )
                    }
                    if (request.getHeader("Authorization") == "Bearer old") {
                        auth.refreshBlocking()
                        return MockResponse().setResponseCode(401)
                    }
                    assertEquals("Bearer rotated", request.getHeader("Authorization"))
                    return MockResponse().setResponseCode(200)
                }
            }
            val http = NetworkModule.okHttp(BearerIdentityProvider(store), TokenRefreshingAuthenticator(store, auth))
            http.newCall(Request.Builder().url(server.url("/fixture")).build()).execute().use {
                assertEquals(200, it.code)
            }
            assertEquals(3, server.requestCount)
        }
    }

    @Test fun accountClientCannotStartARefreshForTheNextSession() = runTest {
        MockWebServer().use { server ->
            val base = server.url("/").toString()
            val auth = AuthenticationClient(base, store)
            val account = AccountClient(base, store, refresh = { started ->
                store.save(replacement)
                auth.refreshBlocking(started)
            })
            server.enqueue(MockResponse().setResponseCode(401))
            account.hasPassword()
            assertEquals(0, server.requestCount)
            assertEquals(replacement, store.load())
        }
    }

    @Test fun staleSuccessCannotReplaceNewLogin() = lateRefresh(200, replacement)
    @Test fun stale401CannotClearNewLogin() = lateRefresh(401, replacement)
    @Test fun staleSuccessCannotRestoreSignedOutSession() = lateRefresh(200, null)

    private fun lateRefresh(status: Int, next: StoredAuthTokens?) {
        MockWebServer().use { server ->
            server.dispatcher = object : Dispatcher() {
                override fun dispatch(request: RecordedRequest): MockResponse {
                    if (next == null) store.clear() else store.save(next)
                    return MockResponse().setResponseCode(status).setBody(
                        """{"access_token":"rotated","refresh_token":"rotated-refresh","expires_in":900}""",
                    )
                }
            }
            val result = AuthenticationClient(server.url("/").toString(), store).refreshBlocking()
            assertEquals(next, store.load())
            assertNull(result)
        }
    }
}
