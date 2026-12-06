package com.comicgrader.app.config

import com.comicgrader.app.network.NetworkModule
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.advanceUntilIdle
import com.comicgrader.app.network.ComicGraderApi
import java.lang.reflect.Proxy
import okhttp3.OkHttpClient
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.SocketPolicy
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Assert.assertFalse
import org.junit.Before
import org.junit.Test

@OptIn(ExperimentalCoroutinesApi::class)
class ConfigRepositoryTest {

    private lateinit var server: MockWebServer

    private val slotPlansBody = """
        {"plans":[{"name":"raw_premium_v1","version":1,"deprecated":false,
        "slab_switches_to":"slab_v1","slots":[
        {"id":"front_flat","archetype":"flat","order":1,
         "required_for_capture":true,"required_for_finalization":true,
         "guide_text_key":"guide.front_flat",
         "guide":{"key":"guide.front_flat","title":"t","body":"b"}}]}]}
    """.trimIndent()

    private val thresholdsBody = """
        {"policy_version":"upload_quality_gate_v2","enabled":true,"dry_run":false,
         "severity_verdicts":{"severe":"block"},"analysis_failure_verdict":"block",
         "thresholds":{"blur":{"sharp_laplacian_variance":100.0}},
         "view_archetypes":{"front_flat":"flat"},
         "archetype_overrides":{}}
    """.trimIndent()

    private val guidesBody = """
        {"catalog_version":"guide_catalog_v1",
         "strings":{"guide.front_flat":{"title":"t","body":"b"}}}
    """.trimIndent()

    @Before
    fun setUp() {
        server = MockWebServer()
        server.start()
    }

    @After
    fun tearDown() {
        server.shutdown()
    }

    private fun enqueueAll() {
        server.enqueue(MockResponse().setBody(slotPlansBody))
        server.enqueue(MockResponse().setBody(thresholdsBody))
        server.enqueue(MockResponse().setBody(guidesBody))
    }

    @Test
    fun `base URL override drives requests to the given server`() = runBlocking {
        enqueueAll()
        // The BuildConfig default (10.0.2.2) is overridden with the mock URL:
        // proof that the base URL is configurable end to end.
        val repo = ConfigRepository(NetworkModule.api(server.url("/").toString(), OkHttpClient()))
        repo.refresh()

        assertEquals(ConfigState.Ready::class, repo.state.value::class)
        val ready = repo.state.value as ConfigState.Ready
        assertEquals("raw_premium_v1", ready.slotPlans.plans.single().name)

        val requests = listOf(server.takeRequest(), server.takeRequest(), server.takeRequest())
        assertEquals("/grading-pipeline/slot-plans", requests[0].path)
        assertEquals("/quality/thresholds", requests[1].path)
        assertEquals("/grading-pipeline/guide-strings", requests[2].path)
    }

    @Test
    fun `fetch failure surfaces an error state, never a silent default`() = runBlocking {
        server.enqueue(
            MockResponse().setResponseCode(500).setBody("""{"detail":"boom"}"""),
        )
        val repo = ConfigRepository(NetworkModule.api(server.url("/").toString(), OkHttpClient()))
        repo.refresh()

        val state = repo.state.value
        assertTrue("expected Error but was $state", state is ConfigState.Error)
        assertEquals("grading-pipeline/slot-plans", (state as ConfigState.Error).failedEndpoint)
        // No Ready state ever existed on this repository.
        assertSame(state, repo.state.value)
    }

    @Test
    fun `network timeout surfaces an error state`() = runBlocking {
        server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.NO_RESPONSE))
        val repo = ConfigRepository(NetworkModule.api(server.url("/").toString(), OkHttpClient()))
        repo.refresh()
        assertTrue(repo.state.value is ConfigState.Error)
    }

    // Suspend-only API fixture: unused routes fail loudly, so no test can
    // accidentally submit, upload, or poll a grade while retrying config.
    private fun failingApi(error: () -> Nothing): ComicGraderApi = Proxy.newProxyInstance(
        ComicGraderApi::class.java.classLoader, arrayOf(ComicGraderApi::class.java),
    ) { _, method, _ ->
        check(method.name == "slotPlans") { "unexpected request: ${method.name}" }
        error()
    } as ComicGraderApi

    @Test
    fun `cancellation propagates and releases refresh ownership`() = runTest {
        var calls = 0
        val repo = ConfigRepository(failingApi { calls++; throw CancellationException("owner stopped") })
        repeat(2) {
            var cancelled = false
            try { repo.refresh() } catch (_: CancellationException) { cancelled = true }
            assertTrue(cancelled)
            assertFalse(repo.state.value is ConfigState.Error)
        }
        assertEquals(2, calls)
    }

    @Test
    fun `whole refresh is bounded and does not leave loading forever`() = runTest {
        val never = CompletableDeferred<com.comicgrader.app.network.SlotPlansResponse>()
        val api = object : ComicGraderApi by failingApi({ error("unexpected request") }) {
            override suspend fun slotPlans() = never.await()
        }
        val repo = ConfigRepository(api, refreshTimeoutMillis = 100)
        launch { repo.refresh() }
        runCurrent()
        assertTrue(repo.state.value is ConfigState.Loading)
        advanceUntilIdle()
        assertTrue(repo.state.value is ConfigState.Error)
        assertEquals("grading-pipeline/slot-plans", (repo.state.value as ConfigState.Error).failedEndpoint)
    }

    @Test
    fun `overlapping refresh attempts issue one request and preserve loading`() = runTest {
        var calls = 0
        val gate = CompletableDeferred<Unit>()
        val api = object : ComicGraderApi by failingApi({ error("unexpected request") }) {
            override suspend fun slotPlans(): com.comicgrader.app.network.SlotPlansResponse {
                calls++
                gate.await()
                throw java.io.IOException("offline")
            }
        }
        val repo = ConfigRepository(api)
        launch { repo.refresh() }
        runCurrent()
        repo.refresh()
        assertEquals(1, calls)
        assertTrue(repo.state.value is ConfigState.Loading)
        gate.complete(Unit)
        advanceUntilIdle()
        assertTrue(repo.state.value is ConfigState.Error)
    }

    @Test
    fun `failure at any configuration endpoint never publishes partial ready`() = runBlocking {
        listOf("grading-pipeline/slot-plans", "quality/thresholds", "grading-pipeline/guide-strings")
            .forEachIndexed { index, endpoint ->
                listOf(slotPlansBody, thresholdsBody).take(index).forEach {
                    server.enqueue(MockResponse().setBody(it))
                }
                server.enqueue(MockResponse().setResponseCode(503))
                val repo = ConfigRepository(NetworkModule.api(server.url("/").toString(), OkHttpClient()))
                repo.refresh()
                assertEquals(endpoint, (repo.state.value as ConfigState.Error).failedEndpoint)
            }
    }
}
