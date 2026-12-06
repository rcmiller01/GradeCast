package com.comicgrader.app.jobs

// WO-H P1-6: a transient poll failure (IOException, read timeout, 5xx) used
// to return Failed on first sight; the WO-G live slice only survived because
// IT owned an external retry loop. Now track() retries transient trouble with
// backoff inside an explicit Reconnecting state and is terminal only after
// bound exhaustion or a definitive 4xx. These tests drive the same observer
// call path MainActivity uses: SubmissionJobObserver.awaitJobIdAndTrack ->
// GradingJobController.track.

import com.comicgrader.app.jobs.SubmissionRecordStore
import com.comicgrader.app.network.ComicGraderApi
import com.comicgrader.app.network.NetworkModule
import kotlinx.coroutines.runBlocking
import okhttp3.OkHttpClient
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.SocketPolicy
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

class GradingJobPollRetryTest {

    @get:Rule
    val tmp = TemporaryFolder()

    private lateinit var server: MockWebServer
    private lateinit var recordStore: SubmissionRecordStore

    @Before
    fun setUp() {
        server = MockWebServer()
        server.start()
        recordStore = SubmissionRecordStore.fromFile(tmp.newFile("records.preferences_pb"))
    }

    @After
    fun tearDown() {
        server.shutdown()
    }

    private fun completeBody(jobId: String = "job-r1") =
        """{"job_id":"$jobId","comic_id":"c","status":"complete","progress":1.0,"message":null,"result":null}"""

    private fun api(): ComicGraderApi =
        NetworkModule.retrofit(server.url("/").toString(), OkHttpClient())
            .create(ComicGraderApi::class.java)

    /** No-op sleeper: backoff sequencing is exercised without real delays. */
    private fun controller(
        retryLimit: Int = 3,
        onSleep: (GradingJobController?) -> Unit = {},
    ): GradingJobController = GradingJobController(
        api = api(),
        recordStore = recordStore,
        pollIntervalMs = 0,
        pollRetryLimit = retryLimit,
        retryBackoffMs = 1,
        maxRetryBackoffMs = 2,
        sleeper = { onSleep(null) },
    )

    private fun observer(controller: GradingJobController): SubmissionJobObserver =
        SubmissionJobObserver(
            workManager = null,
            jobController = controller,
            jobIdLookup = { "job-r1" },
            pollDelayMs = 0,
        )

    @Test
    fun `transient IOException then success completes tracking`() = runBlocking {
        // Read-timeout-shaped hang, hard disconnect, then completion.
        server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.NO_RESPONSE))
        server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AT_START))
        server.enqueue(MockResponse().setBody(completeBody()))

        val terminal = observer(controller()).awaitJobIdAndTrack("record-1")
        assertTrue("expected Complete after transient blips, got $terminal", terminal is JobProgressState.Complete)
        assertEquals("job-r1", (terminal as JobProgressState.Complete).finalStatus.jobId)
        assertEquals(3, server.requestCount)
    }

    @Test
    fun `5xx responses are retried then succeed`() = runBlocking {
        server.enqueue(MockResponse().setResponseCode(503))
        server.enqueue(MockResponse().setResponseCode(502))
        server.enqueue(MockResponse().setBody(completeBody()))
        val terminal = observer(controller()).awaitJobIdAndTrack("record-2")
        assertTrue("expected Complete after 5xx blips, got $terminal", terminal is JobProgressState.Complete)
    }

    @Test
    fun `reconnecting state is surfaced while retrying`() {
        var observedDuringRetry: JobProgressState? = null
        lateinit var c: GradingJobController
        c = GradingJobController(
            api = api(),
            recordStore = recordStore,
            pollIntervalMs = 0,
            pollRetryLimit = 3,
            retryBackoffMs = 1,
            maxRetryBackoffMs = 2,
            sleeper = {
                // First backoff tick happens INSIDE track() after the
                // Reconnecting state is published.
                if (observedDuringRetry == null) {
                    observedDuringRetry = c.state.value
                }
            },
        )
        server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AT_START))
        server.enqueue(MockResponse().setBody(completeBody()))
        val terminal = runBlocking { observer(c).awaitJobIdAndTrack("record-3") }
        assertTrue(terminal is JobProgressState.Complete)
        val reconnecting = observedDuringRetry as? JobProgressState.Reconnecting
        assertTrue(
            "Reconnecting must be surfaced during retries, saw $observedDuringRetry",
            reconnecting != null && reconnecting.jobId == "job-r1" && reconnecting.attempt == 1,
        )
    }

    @Test
    fun `bound exhaustion terminates as Failed`() = runBlocking {
        repeat(4) { server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AT_START)) }
        val terminal = observer(controller(retryLimit = 3)).awaitJobIdAndTrack("record-4")
        assertTrue("expected Failed after bound exhaustion, got $terminal", terminal is JobProgressState.Failed)
        val error = (terminal as JobProgressState.Failed).error
        assertTrue(error is GradingJobError.NetworkFailure)
        // Initial attempt + exactly pollRetryLimit retries.
        assertEquals(4, server.requestCount)
    }

    @Test
    fun `404 stays terminal and is never retried`() = runBlocking {
        server.enqueue(MockResponse().setResponseCode(404).setBody("""{"detail":"no job"}"""))
        val terminal = observer(controller(retryLimit = 5)).awaitJobIdAndTrack("record-5")
        assertTrue(terminal is JobProgressState.Failed)
        assertTrue((terminal as JobProgressState.Failed).error is GradingJobError.JobNotFound)
        assertEquals(1, server.requestCount)
    }

    @Test
    fun `handoff can await acceptance without polling grade completion`() = runBlocking {
        val jobId = observer(controller()).awaitJobId("record-handoff")
        assertEquals("job-r1", jobId)
        assertEquals(0, server.requestCount)
    }
}
