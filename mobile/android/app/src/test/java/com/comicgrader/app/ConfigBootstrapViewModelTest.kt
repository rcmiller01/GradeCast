package com.comicgrader.app

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.setMain
import okhttp3.OkHttpClient
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Before
import org.junit.Test

// WO-C finding 1 regression test: the config bootstrap must trigger exactly
// one ConfigRepository.refresh() per lifecycle start, plus one per manual
// debug-screen refresh. Each refresh issues three HTTP calls (slot plans,
// thresholds, guide strings), so request counts on the MockWebServer are an
// exact proxy for refresh call counts.
@OptIn(ExperimentalCoroutinesApi::class)
class ConfigBootstrapViewModelTest {

    private lateinit var server: MockWebServer
    private val mainDispatcher = StandardTestDispatcher()

    @Before
    fun setUp() {
        Dispatchers.setMain(mainDispatcher)
        server = MockWebServer()
        server.start()
    }

    @After
    fun tearDown() {
        Dispatchers.resetMain()
        server.shutdown()
    }

    // Runs everything queued on viewModelScope's Main dispatcher.
    // HTTP uses real time. Do not jump virtual time to the new 30s deadline
    // before OkHttp can deliver a response.
    private fun runQueued() = mainDispatcher.scheduler.runCurrent()

    // Refresh suspends on real async OkHttp calls whose continuations resume
    // on the test Main dispatcher. Alternate advancing the scheduler with
    // short waits until all sequential fetches have completed.
    private fun settle() {
        repeat(30) {
            runQueued()
            Thread.sleep(100)
        }
        runQueued()
    }

    // Refresh performs real async OkHttp calls; wait for the server to have
    // received the expected number of requests instead of racing them.
    private fun awaitRequests(count: Int) {
        val deadline = System.currentTimeMillis() + 10_000
        while (server.requestCount < count && System.currentTimeMillis() < deadline) {
            Thread.sleep(20)
        }
        assertEquals(count, server.requestCount)
    }

    // One refresh = three sequential endpoint fetches. Bodies must parse
    // cleanly or refresh stops early at the failing endpoint.
    private fun enqueueOneRefresh() {
        server.enqueue(
            MockResponse().setBody(
                """
                {"plans":[{"name":"raw_premium_v1","version":1,"deprecated":false,
                 "slots":[{"id":"front_flat","archetype":"flat","order":1,
                 "required_for_capture":true,"required_for_finalization":true,
                 "guide":{"title":"t","body":"b"}}]}]}
                """.trimIndent(),
            ),
        )
        server.enqueue(
            MockResponse().setBody(
                """
                {"policy_version":"upload_quality_gate_v2","enabled":true,
                 "dry_run":false,"severity_verdicts":{},
                 "analysis_failure_verdict":"block","thresholds":{},
                 "view_archetypes":{},"archetype_overrides":{}}
                """.trimIndent(),
            ),
        )
        server.enqueue(MockResponse().setBody("""{"catalog_version":"v1","strings":{}}"""))
    }

    private fun newRepository() = com.comicgrader.app.config.ConfigRepository(
        com.comicgrader.app.network.NetworkModule.api(
            server.url("/").toString(),
            OkHttpClient(),
        ),
    )

    private fun newViewModel(): ConfigBootstrapViewModel = ConfigBootstrapViewModel(newRepository())

    @Test
    fun `one lifecycle start triggers exactly one refresh`() {
        val viewModel = newViewModel()
        enqueueOneRefresh()

        viewModel.onLifecycleStart()
        settle()

        awaitRequests(3)
    }

    @Test
    fun `each additional lifecycle start triggers exactly one more refresh`() {
        val viewModel = newViewModel()
        enqueueOneRefresh()
        viewModel.onLifecycleStart()
        settle()

        enqueueOneRefresh()
        viewModel.onLifecycleStart()
        settle()

        awaitRequests(6)
    }

    @Test
    fun `manual refresh from the debug screen triggers exactly one refresh`() {
        val viewModel = newViewModel()
        enqueueOneRefresh()
        viewModel.onLifecycleStart()
        settle()

        enqueueOneRefresh()
        viewModel.refreshNow()
        settle()

        awaitRequests(6)
    }

    @Test
    fun `a failed fetch still counts as exactly one refresh attempt`() {
        val viewModel = newViewModel()
        // First fetch of the single refresh fails; refresh stops there.
        server.enqueue(MockResponse().setResponseCode(500))

        viewModel.onLifecycleStart()
        settle()

        awaitRequests(1)
    }
}
