package com.comicgrader.app.auth

import kotlinx.coroutines.test.runTest
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Before
import org.junit.Test

class AuthenticationClientTest {
    private lateinit var server: MockWebServer
    private lateinit var store: InMemoryAuthTokenStore

    @Before
    fun setUp() {
        server = MockWebServer()
        server.start()
        store = InMemoryAuthTokenStore()
    }

    @After
    fun tearDown() {
        server.shutdown()
    }

    @Test
    fun `login stores subject and both tokens`() = runTest {
        server.enqueue(
            MockResponse().setBody(
                """{"access_token":"a1","refresh_token":"r1","expires_in":900,"user":{"sub":"u1","email":"primary@example.test"}}""",
            ),
        )
        val stored = AuthenticationClient(server.url("/").toString(), store)
            .login("primary@example.test", "password", "install-1")

        assertEquals("u1", stored.subject)
        assertEquals("a1", store.load()?.accessToken)
        assertEquals("r1", store.load()?.refreshToken)
        assertEquals("/api/auth/login", server.takeRequest().path)
    }

    @Test
    fun `refresh rotates access and refresh credentials together`() {
        store.save(StoredAuthTokens("old-a", "old-r", "u1", 1L))
        server.enqueue(
            MockResponse().setBody(
                """{"access_token":"new-a","refresh_token":"new-r","expires_in":900}""",
            ),
        )

        val refreshed = AuthenticationClient(server.url("/").toString(), store).refreshBlocking()

        assertEquals("new-a", refreshed?.accessToken)
        assertEquals("new-r", store.load()?.refreshToken)
        assertEquals("/api/auth/refresh", server.takeRequest().path)
    }

    @Test
    fun `unauthorized refresh clears the local session`() {
        store.save(StoredAuthTokens("old-a", "old-r", "u1", 1L))
        server.enqueue(MockResponse().setResponseCode(401))

        assertNull(AuthenticationClient(server.url("/").toString(), store).refreshBlocking())
        assertNull(store.load())
    }

    // 15 Nov: the Pixel was signed out twice ("reuse_detected"). The app holds several AuthenticationClients (the
    // network layer's, the account screens', sign-out's) and each locked only itself, so two refreshed at once with the
    // same token: the server rotated it for the first and, seeing it again from the second, signed the device out.
    @Test
    fun `two clients refreshing at once send one refresh and both get the new tokens`() {
        store.save(StoredAuthTokens("old-a", "old-r", "u1", 1L))
        server.enqueue(MockResponse().setBody("""{"access_token":"new-a","refresh_token":"new-r","expires_in":900}"""))
        server.enqueue(MockResponse().setResponseCode(401))      // what the server says to a second use of old-r
        val base = server.url("/").toString()
        val first = AuthenticationClient(base, store)
        val second = AuthenticationClient(base, store)
        val start = java.util.concurrent.CountDownLatch(1)
        val results = java.util.concurrent.ConcurrentLinkedQueue<String?>()
        val threads = listOf(first, second).map { client ->
            Thread { start.await(); results.add(client.refreshBlocking()?.accessToken) }.also { it.start() }
        }
        start.countDown()
        threads.forEach { it.join(5_000) }

        assertEquals(listOf("new-a", "new-a"), results.toList())
        assertEquals(1, server.requestCount)
        assertEquals("new-r", store.load()?.refreshToken)
    }
}
