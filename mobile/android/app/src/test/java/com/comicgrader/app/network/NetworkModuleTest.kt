package com.comicgrader.app.network

import com.comicgrader.app.auth.IdentityProvider
import okhttp3.OkHttpClient
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Before
import org.junit.Test
import java.util.UUID

/**
 * Verifier follow-up for ticket 05: the identity interceptor must never be
 * silently omitted. okHttp() takes a REQUIRED IdentityProvider (no null
 * default), and retrofit/api require an explicit client, so there is no
 * header-less path through this module by construction.
 */
class NetworkModuleTest {

    private lateinit var server: MockWebServer

    // Fixed dev identity so the asserted header value is deterministic.
    private class FixedIdentity : IdentityProvider {
        override fun userId(): String = "test-user-fixed"
        override val isDevFallback: Boolean = true
    }

    @Before
    fun setUp() {
        server = MockWebServer()
        server.start()
    }

    @After
    fun tearDown() {
        server.shutdown()
    }

    @Test
    fun `api client built from a provider attaches X-User-Id exactly once`() {
        server.enqueue(MockResponse().setBody("""{"plans":[]}"""))

        val api = NetworkModule.api(
            baseUrl = server.url("/").toString(),
            client = NetworkModule.okHttp(FixedIdentity()),
        )
        // Fire one real call through the generated implementation. The GET
        // endpoints return typed models; exercise the raw OkHttp path instead
        // by hitting the server directly through the same client stack via
        // retrofit's underlying executor is overkill, so assert on the
        // interceptor chain directly below and use api() for wiring proof.
        val recorded = runRequestThrough(api)
        assertEquals("/grading-pipeline/slot-plans", recorded.path)
        val values = recorded.headers.values("X-User-Id")
        assertEquals(listOf("test-user-fixed"), values)
    }

    @Test
    fun `upload client allows bounded cold intake processing`() {
        val client = NetworkModule.uploadHttp(FixedIdentity())
        assertEquals(15_000, client.connectTimeoutMillis)
        assertEquals(60_000, client.readTimeoutMillis)
        assertEquals(60_000, client.writeTimeoutMillis)
        assertEquals(90_000, client.callTimeoutMillis)
        assertEquals(1, client.interceptors.count { it is com.comicgrader.app.auth.AuthHeaderInterceptor })
    }

    @Test
    fun `retake quality check uses authenticated capture edge and preserves multipart slot`() {
        server.enqueue(MockResponse().setBody("""{"overall_score":50,"passed":false,"verdict":"warn","allowed":false,"requires_acknowledgment":true,"policy_version":"test-policy"}"""))
        val api = NetworkModule.retrofit(server.url("/").toString(), NetworkModule.uploadHttp(FixedIdentity()))
            .create(CaptureIntakeApi::class.java)
        val result = kotlinx.coroutines.runBlocking {
            api.checkRetakeQuality(listOf(
                okhttp3.MultipartBody.Part.createFormData("view", "back_angled"),
                okhttp3.MultipartBody.Part.createFormData("file", "capture.jpg", okhttp3.RequestBody.create(null, byteArrayOf(1, 2, 3))),
            ))
        }
        val request = server.takeRequest()
        assertEquals("POST", request.method)
        assertEquals("/capture-submissions/quality-check", request.path)
        assertEquals(listOf("test-user-fixed"), request.headers.values("X-User-Id"))
        org.junit.Assert.assertTrue(request.body.readUtf8().contains("back_angled"))
        assertEquals("warn", result.verdict)
        assertEquals(false, result.allowed)
        assertEquals(true, result.requiresAcknowledgment)
    }

    private fun runRequestThrough(api: ComicGraderApi): okhttp3.mockwebserver.RecordedRequest {
        // Suspend call on a blocking bridge is fine in a unit test.
        kotlinx.coroutines.runBlocking {
            kotlinx.coroutines.withTimeout(5_000) { api.slotPlans() }
        }
        return server.takeRequest()
    }
}
