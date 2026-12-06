package com.comicgrader.app.auth

import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Test

class AuthHeaderInterceptorTest {

    private class FixedIdentity(private val id: String) : IdentityProvider {
        override fun userId(): String = id
        override val isDevFallback: Boolean = true
    }

    private fun client(id: String): OkHttpClient =
        OkHttpClient.Builder()
            .addInterceptor(AuthHeaderInterceptor(FixedIdentity(id)))
            .build()

    @Test
    fun `interceptor adds X-User-Id header`() {
        val server = MockWebServer()
        server.enqueue(MockResponse().setBody("{}"))
        server.start()
        try {
            client("abc-123").newCall(
                Request.Builder().url(server.url("/ping")).build()
            ).execute().close()

            val recorded = server.takeRequest()
            assertEquals("abc-123", recorded.getHeader("X-User-Id"))
        } finally {
            server.shutdown()
        }
    }

    @Test
    fun `header appears exactly once even when request already carries one`() {
        val server = MockWebServer()
        server.enqueue(MockResponse().setBody("{}"))
        server.start()
        try {
            val request = Request.Builder()
                .url(server.url("/ping"))
                .header("X-User-Id", "stale-value")
                .build()
            client("fresh-value").newCall(request).execute().close()

            val recorded = server.takeRequest()
            assertEquals(listOf("fresh-value"), recorded.headers.values("X-User-Id"))
            assertFalse(recorded.headers.values("X-User-Id").contains("stale-value"))
        } finally {
            server.shutdown()
        }
    }

    @Test
    fun `every request on a shared client gets the same identity`() {
        val server = MockWebServer()
        repeat(2) { server.enqueue(MockResponse().setBody("{}")) }
        server.start()
        try {
            val shared = client("install-uuid")
            repeat(2) {
                shared.newCall(Request.Builder().url(server.url("/ping")).build())
                    .execute().close()
            }
            assertEquals(
                listOf("install-uuid", "install-uuid"),
                listOf(server.takeRequest(), server.takeRequest())
                    .map { it.getHeader("X-User-Id") }
            )
        } finally {
            server.shutdown()
        }
    }

    // WO-E finding 1: the seam must also carry a JWT. A bearer provider
    // overrides authHeaders(); the interceptor applies whatever it yields.

    private class BearerIdentity(private val token: String) : IdentityProvider {
        override fun userId(): String = "subject-claim"
        override val isDevFallback: Boolean = false
        override fun authHeaders(): List<AuthHeader> = listOf(
            AuthHeader(IdentityProvider.AUTHORIZATION_HEADER, "Bearer $token"),
        )
    }

    private class BearerWithSubjectIdentity(private val token: String) : IdentityProvider {
        override fun userId(): String = "subject-claim"
        override val isDevFallback: Boolean = false
        override fun authHeaders(): List<AuthHeader> = listOf(
            AuthHeader(IdentityProvider.USER_ID_HEADER, userId()),
            AuthHeader(IdentityProvider.AUTHORIZATION_HEADER, "Bearer $token"),
        )
    }

    private fun clientWith(provider: IdentityProvider): OkHttpClient =
        OkHttpClient.Builder().addInterceptor(AuthHeaderInterceptor(provider)).build()

    @Test
    fun `interceptor applies a Bearer credential as the Authorization header`() {
        val server = MockWebServer()
        server.enqueue(MockResponse().setBody("{}"))
        server.start()
        try {
            clientWith(BearerIdentity("jwt-token")).newCall(
                Request.Builder().url(server.url("/ping")).build()
            ).execute().close()

            val recorded = server.takeRequest()
            assertEquals(listOf("Bearer jwt-token"), recorded.headers.values("Authorization"))
            // The UserId credential kind is not on the wire for this provider.
            assertEquals(emptyList<String>(), recorded.headers.values("X-User-Id"))
        } finally {
            server.shutdown()
        }
    }

    @Test
    fun `interceptor strips stale Authorization headers exactly like identity ones`() {
        val server = MockWebServer()
        server.enqueue(MockResponse().setBody("{}"))
        server.start()
        try {
            val request = Request.Builder()
                .url(server.url("/ping"))
                .header("Authorization", "Bearer stale")
                .header("X-User-Id", "stale")
                .build()
            clientWith(BearerWithSubjectIdentity("fresh")).newCall(request).execute().close()

            val recorded = server.takeRequest()
            assertEquals(listOf("Bearer fresh"), recorded.headers.values("Authorization"))
            assertEquals(listOf("subject-claim"), recorded.headers.values("X-User-Id"))
        } finally {
            server.shutdown()
        }
    }
}
