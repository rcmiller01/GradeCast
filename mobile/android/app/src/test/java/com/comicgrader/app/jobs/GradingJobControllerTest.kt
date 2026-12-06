package com.comicgrader.app.jobs

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.toList
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.Json
import okhttp3.OkHttpClient
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Before
import org.junit.Test
import java.io.File
import kotlin.test.assertEquals
import kotlin.test.assertNull
import kotlin.test.assertTrue

// Ticket 08 MockWebServer tests: submit body shape, poll loop behavior,
// terminal-state routing both ways, idempotency key stability across retries
// and process-restart simulation.
class GradingJobControllerTest {

    private lateinit var server: MockWebServer
    private lateinit var recordFile: File
    private lateinit var recordStore: SubmissionRecordStore

    @Before
    fun setUp() {
        server = MockWebServer()
        server.start()
        recordFile = File.createTempFile("submission_records_test", ".preferences_pb")
        recordStore = SubmissionRecordStore.fromFile(recordFile)
    }

    @After
    fun tearDown() {
        server.shutdown()
        recordFile.delete()
    }

    private fun controller(pollIntervalMs: Long = 1) = GradingJobController(
        api = com.comicgrader.app.network.NetworkModule.api(server.url("/").toString(), OkHttpClient()),
        recordStore = recordStore,
        pollIntervalMs = pollIntervalMs,
    )

    private fun jobJson(status: String, message: String? = null, progress: Float = 0f): String =
        """
        {
          "job_id": "job-1",
          "comic_id": "comic-9",
          "status": "$status",
          "progress": $progress,
          ${if (message != null) "\"message\": \"$message\"," else "" }
          "result": null
        }
        """.trimIndent().replace("\n", "").replace("  ", "")

    private fun jobResponse(status: String, message: String? = null, progress: Float = 0f): MockResponse =
        MockResponse().setResponseCode(200)
            .setHeader("Content-Type", "application/json")
            .setBody(jobJson(status, message, progress))

    // ------------------------------------------------------------------
    // Submit body shape matches the contract (form-urlencoded comic_id,
    // durable record ID as Idempotency-Key).
    // ------------------------------------------------------------------
    @Test
    fun submitBodyShapeMatchesContract() = runBlocking {
        server.enqueue(jobResponse("pending"))
        server.enqueue(jobResponse("complete", "Done", 1f))
        controller().submitAndTrack(comicId = "comic-9", recordName = "rec")

        val recorded = server.takeRequest()
        assertEquals("/grading-pipeline/grade", recorded.path)
        assertEquals("POST", recorded.method)
        assertTrue(recorded.getHeader("Content-Type")!!.startsWith("application/x-www-form-urlencoded"))
        val body = recorded.body.readUtf8()
        assertTrue(body.contains("comic_id=comic-9"), "body was: $body")
        assertTrue(recorded.getHeader("Idempotency-Key") != null)
    }

    // ------------------------------------------------------------------
    // Poll loop: non-terminal statuses surface served copy verbatim, then
    // terminal complete routes to Complete carrying the full payload.
    // ------------------------------------------------------------------
    @Test
    fun pollLoopSurfacesServedPhaseLabelsThenCompletes() = runBlocking {
        server.enqueue(jobResponse("pending", "Job submitted — processing will begin shortly"))
        server.enqueue(jobResponse("processing", "Running defect detection stage 2 of 4", 0.5f))
        server.enqueue(jobResponse("complete", "Grading finished", 1f))

        val observed = mutableListOf<JobProgressState>()
        val c = controller(pollIntervalMs = 1)
        val collector = launch { c.state.toList(observed) }
        // Run the controller off the collector's dispatcher so every state
        // emission gets a chance to be observed, not conflated away.
        val terminal = withContext(Dispatchers.IO) { c.submitAndTrack("comic-9", "rec") }
        collector.cancel()

        assertTrue(terminal is JobProgressState.Complete)
        assertEquals("complete", (terminal as JobProgressState.Complete).finalStatus.status)
        // Served phase labels travel verbatim into the polling states. The
        // pending-phase snapshot may be conflated away by StateFlow if the
        // collector subscribes late; the processing snapshot must not be.
        val pollingStates = observed.filterIsInstance<JobProgressState.Polling>()
        assertTrue(
            pollingStates.any { it.phaseLabel == "Running defect detection stage 2 of 4" && it.progress == 0.5f },
            "observed: $observed",
        )
        // Every phase label ever surfaced is byte-identical server copy.
        assertTrue(pollingStates.all { it.phaseLabel in setOf(null, "Job submitted — processing will begin shortly", "Running defect detection stage 2 of 4") })
    }

    // ------------------------------------------------------------------
    // Terminal routing both ways.
    // ------------------------------------------------------------------
    @Test
    fun failedStatusRoutesToTypedFailure() = runBlocking {
        server.enqueue(jobResponse("pending"))
        server.enqueue(MockResponse().setResponseCode(200)
            .setHeader("Content-Type", "application/json")
            .setBody("""{"job_id":"job-1","comic_id":"comic-9","status":"failed","progress":0.2,"message":"VLM judge lane unavailable","result":null}"""))

        val terminal = controller().submitAndTrack("comic-9", "rec")
        assertTrue(terminal is JobProgressState.Failed)
        val error = (terminal as JobProgressState.Failed).error
        assertTrue(error is GradingJobError.JobFailed)
        assertEquals("VLM judge lane unavailable", (error as GradingJobError.JobFailed).servedMessage)
    }

    @Test
    fun readinessGate422RoutesToSubmitRejected() = runBlocking {
        server.enqueue(MockResponse().setResponseCode(422)
            .setHeader("Content-Type", "application/json")
            .setBody("""{"detail":{"message":"Missing required views","missing":["back_flat"],"uploaded":["front_flat"]}}"""))

        val terminal = controller().submitAndTrack("comic-9", "rec")
        assertTrue(terminal is JobProgressState.Failed)
        val error = (terminal as JobProgressState.Failed).error
        assertTrue(error is GradingJobError.SubmitRejected)
        assertEquals(422, (error as GradingJobError.SubmitRejected).code)
    }

    @Test
    fun poll404RoutesToJobNotFound() = runBlocking {
        server.enqueue(jobResponse("pending"))
        server.enqueue(MockResponse().setResponseCode(404).setBody("""{"detail":"Job not found"}"""))

        val terminal = controller().track("missing-job")
        assertTrue(terminal is JobProgressState.Failed)
        assertTrue((terminal as JobProgressState.Failed).error is GradingJobError.JobNotFound)
    }

    // ------------------------------------------------------------------
    // Idempotency key stability across retries.
    // ------------------------------------------------------------------
    @Test
    fun idempotencyKeyStableAcrossRetries() = runBlocking {
        // Two submissions of the same logical record (the retry path ticket 11
        // will automate). Every POST must carry an identical Idempotency-Key.
        server.enqueue(jobResponse("pending"))
        server.enqueue(jobResponse("complete", "done", 1f))

        val c = controller()
        c.submitAndTrack("comic-9", "rec")
        c.submitAndTrack("comic-9", "rec")

        val postBodies = mutableListOf<String>()
        val keys = mutableListOf<String?>()
        repeat(2) {
            val req = server.takeRequest()
            if (req.method == "POST") {
                keys.add(req.getHeader("Idempotency-Key"))
                postBodies.add(req.body.readUtf8())
            }
        }
        assertEquals(1, keys.distinct().size)
        assertEquals(recordStore.getOrCreateRecordId("rec"), keys.first())
        assertTrue(postBodies.all { it.contains("comic_id=comic-9") })
    }

    @Test
    fun idempotencyKeyStableAcrossProcessRestartSimulation() = runBlocking {
        val keyBefore = recordStore.getOrCreateRecordId("rec")

        // Simulate process death: a brand-new store over a byte-identical copy
        // of the persisted file (DataStore forbids two live instances on one
        // path; a fresh process would see exactly this file content).
        val restartedFile = File.createTempFile("submission_records_restarted", ".preferences_pb")
        recordFile.copyTo(restartedFile, overwrite = true)
        val restartedStore = SubmissionRecordStore.fromFile(restartedFile)
        server.enqueue(jobResponse("pending"))
        server.enqueue(jobResponse("complete", "done", 1f))
        GradingJobController(
            api = com.comicgrader.app.network.NetworkModule.api(server.url("/").toString(), OkHttpClient()),
            recordStore = restartedStore,
            pollIntervalMs = 1,
        ).submitAndTrack("comic-9", "rec")

        val submittedKey = server.takeRequest().getHeader("Idempotency-Key")
        assertEquals(keyBefore, submittedKey)
        assertEquals(keyBefore, restartedStore.getOrCreateRecordId("rec"))
        restartedFile.delete()
        Unit
    }

    // ------------------------------------------------------------------
    // Wire model parses the served payload shape exactly.
    // ------------------------------------------------------------------
    @Test
    fun premiumJobStatusParses() {
        val parsed = Json { ignoreUnknownKeys = true }
            .decodeFromString(PremiumJobStatus.serializer(), jobJson("processing", "stage 1", 0.25f))
        assertEquals("job-1", parsed.jobId)
        assertEquals("comic-9", parsed.comicId)
        assertEquals("processing", parsed.status)
        assertEquals(0.25f, parsed.progress)
        assertEquals("stage 1", parsed.message)
        assertNull(parsed.result)
    }
}
