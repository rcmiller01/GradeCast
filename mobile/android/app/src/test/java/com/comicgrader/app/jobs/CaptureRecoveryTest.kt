package com.comicgrader.app.jobs

import com.comicgrader.app.network.CaptureRecoveryApi
import com.comicgrader.app.network.NetworkModule
import kotlinx.coroutines.runBlocking
import okhttp3.OkHttpClient
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertTrue

class CaptureRecoveryTest {
    @Test
    fun explicitRetrySendsExactHashAndPolicyToCaptureRoute() = runBlocking {
        val server = MockWebServer()
        server.start()
        try {
            server.enqueue(MockResponse().setBody("""{"submission_id":"s","state":"queued","job_id":"child","manifest_sha256":"hash"}"""))
            val failure = CaptureFailure("input_quality", "Back angled: shadow", canAcknowledge = true,
                issues = listOf(CaptureQualityIssue("back_angled", "a".repeat(64), CaptureQualityDecision("warn", "policy-v2"))))
            val api = NetworkModule.retrofit(server.url("/").toString(), OkHttpClient()).create(CaptureRecoveryApi::class.java)
            assertEquals("child", api.retryJob("parent", failure.retryRequest()).jobId)
            val request = server.takeRequest()
            assertEquals("/capture-submissions/jobs/parent/retry", request.path)
            val body = request.body.readUtf8()
            assertTrue(body.contains("a".repeat(64)))
            assertTrue(body.contains("policy-v2"))
            assertTrue(body.contains("acknowledged_warnings"))
        } finally { server.shutdown() }
    }

    @Test
    fun cannotConstructWarningOverrideForHardBlock() {
        val failure = CaptureFailure("input_quality", "Retake", canAcknowledge = true,
            issues = listOf(CaptureQualityIssue("back_angled", "a".repeat(64), CaptureQualityDecision("block", "v2"))))
        assertFailsWith<IllegalArgumentException> { failure.retryRequest() }
    }
}
