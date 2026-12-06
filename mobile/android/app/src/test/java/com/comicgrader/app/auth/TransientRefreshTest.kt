package com.comicgrader.app.auth

import com.comicgrader.app.network.NetworkModule
import okhttp3.Request
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.junit.Assert.assertEquals
import org.junit.Test
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicInteger

class TransientRefreshTest {
    @Test fun eightConcurrentRequestsShareA503AndALaterRequestCanRefresh() {
        val original = StoredAuthTokens("old", "old-refresh", "account", 0)
        val store = InMemoryAuthTokenStore(original)
        val arrivals = CountDownLatch(8)
        val recovered = AtomicBoolean(false)
        val refreshes = AtomicInteger()
        MockWebServer().use { server ->
            server.dispatcher = object : Dispatcher() {
                override fun dispatch(request: RecordedRequest): MockResponse {
                    if (request.path == "/api/auth/refresh") {
                        refreshes.incrementAndGet()
                        if (!recovered.get()) return MockResponse().setResponseCode(503)
                        return MockResponse().setBody(
                            """{"access_token":"new","refresh_token":"new-refresh","expires_in":900}""",
                        )
                    }
                    if (request.getHeader("Authorization") == "Bearer new") return MockResponse().setResponseCode(200)
                    arrivals.countDown()
                    check(arrivals.await(8, TimeUnit.SECONDS))
                    return MockResponse().setResponseCode(401)
                }
            }
            val base = server.url("/").toString()
            fun getBooks(): Int {
                val auth = AuthenticationClient(base, store)
                val http = NetworkModule.okHttp(BearerIdentityProvider(store), TokenRefreshingAuthenticator(store, auth))
                return http.newCall(Request.Builder().url(server.url("/books")).build()).execute().use { it.code }
            }

            val pool = Executors.newFixedThreadPool(8)
            try {
                val calls = List(8) { pool.submit<Int> { getBooks() } }
                assertEquals(List(8) { 401 }, calls.map { it.get(15, TimeUnit.SECONDS) })
                assertEquals(1, refreshes.get())
                assertEquals(original, store.load())

                recovered.set(true)
                assertEquals(200, getBooks())
                assertEquals(2, refreshes.get())
                assertEquals("new-refresh", store.load()?.refreshToken)
            } finally {
                pool.shutdownNow()
            }
        }
    }
}
