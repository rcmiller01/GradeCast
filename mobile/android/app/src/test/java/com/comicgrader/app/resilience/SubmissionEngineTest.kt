package com.comicgrader.app.resilience

import com.comicgrader.app.jobs.SubmissionRecordStore
import com.comicgrader.app.network.ComicGraderApi
import com.comicgrader.app.network.NetworkModule
import com.comicgrader.app.upload.GradeFailureKind
import com.comicgrader.app.upload.UploadSeamResult
import com.comicgrader.app.upload.UploadUseCase
import com.comicgrader.app.upload.PendingUploadFileStore
import kotlinx.coroutines.test.runTest
import okhttp3.OkHttpClient
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.SocketPolicy
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File
import java.io.IOException
import kotlin.test.assertFailsWith

/**
 * SubmissionEngine pins: bounded grade re-submission on ONE idempotency key,
 * retry layering (upload transient goes back to WorkManager, never retried
 * app-side), pending-state transitions, and adversarial gate 1: the presigned
 * PUT leg carries NO X-User-Id header.
 */
class SubmissionEngineTest {

    @get:Rule
    val tmp = TemporaryFolder()

    private lateinit var server: MockWebServer
    private lateinit var api: ComicGraderApi
    private lateinit var recordStore: SubmissionRecordStore
    private lateinit var pendingStore: PendingSubmissionStore

    @Before
    fun setUp() {
        server = MockWebServer()
        server.start()
        api = NetworkModule.retrofit(server.url("/").toString(), OkHttpClient())
            .create(ComicGraderApi::class.java)
        // One DataStore instance per physical file for the whole test class;
        // DataStore forbids two live instances over one path.
        recordStore = SubmissionRecordStore.fromFile(tmp.newFile("records.preferences_pb"))
        pendingStore = PendingSubmissionStore.fromFile(tmp.newFile("pending.preferences_pb"))
    }

    @After
    fun tearDown() {
        server.shutdown()
    }

    private fun engine(upload: UploadUseCase? = null) = SubmissionEngine(
        recordStore = recordStore,
        pendingStore = pendingStore,
        uploadUseCase = upload,
        api = api,
    )

    private suspend fun run(recordName: String): SubmissionEngine.Outcome =
        engine().run(
            recordName = recordName,
            comicId = "comic-1",
            comicTitle = "T",
            issueNumber = "1",
            slotPlan = "slab_v1",
            acceptedSlotIds = emptyList(),
            bytesBySlot = emptyMap(),
        )

    @Test
    fun `transient grade failures resubmit boundedly on one idempotency key`() = runTest {
        repeat(GradeResubmissionPolicy.MAX_AUTO_RESUBMITS - 1) {
            server.enqueue(MockResponse().setResponseCode(503))
        }
        server.enqueue(MockResponse().setBody(jobBody("job-ok")))

        val outcome = run("scan_bounded")

        assertTrue(outcome is SubmissionEngine.Outcome.Submitted)
        assertEquals("job-ok", (outcome as SubmissionEngine.Outcome.Submitted).jobId)
        assertEquals(GradeResubmissionPolicy.MAX_AUTO_RESUBMITS, server.requestCount)

        // Every automatic attempt carried the SAME Idempotency-Key...
        val keys = (0 until server.requestCount).map {
            server.takeRequest().getHeader("Idempotency-Key")
        }
        assertEquals(1, keys.toSet().size)
        // ...which is exactly the durable record ID for that record name.
        assertEquals(keys.first(), recordStore.getOrCreateRecordId("scan_bounded"))
    }

    @Test
    fun `bounded retries exhaust into the not-yet-submitted state`() = runTest {
        repeat(GradeResubmissionPolicy.MAX_AUTO_RESUBMITS + 2) {
            server.enqueue(MockResponse().setResponseCode(500))
        }
        val outcome = run("scan_exhausted")
        assertTrue(outcome is SubmissionEngine.Outcome.NotYetSubmitted)
        // Exactly MAX attempts fired; the extra enqueued failures were never
        // used. No WorkManager retry will follow for this failure mode.
        assertEquals(GradeResubmissionPolicy.MAX_AUTO_RESUBMITS, server.requestCount)
        assertEquals(
            PendingSubmissionState.NotYetSubmitted,
            pendingStore.stateOf("scan_exhausted"),
        )
    }

    @Test
    fun `terminal rejection stops immediately without retries`() = runTest {
        server.enqueue(MockResponse().setResponseCode(422).setBody("""{"detail":"missing views"}"""))
        val outcome = run("scan_terminal")
        assertTrue(outcome is SubmissionEngine.Outcome.NotYetSubmitted)
        assertEquals(1, server.requestCount)
    }

    @Test
    fun `success clears the persistent pending state`() = runTest {
        server.enqueue(MockResponse().setBody(jobBody()))
        val outcome = run("scan_success")
        assertTrue(outcome is SubmissionEngine.Outcome.Submitted)
        assertEquals(PendingSubmissionState.Submitted, pendingStore.stateOf("scan_success"))
    }

    @Test
    fun `pending marker is written before any network attempt`() = runTest {
        server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AT_START))
        val outcome = run("scan_marker")
        assertTrue(outcome is SubmissionEngine.Outcome.NotYetSubmitted)
        assertEquals(
            PendingSubmissionState.NotYetSubmitted,
            pendingStore.stateOf("scan_marker"),
        )
    }

    @Test
    fun `gate 1 - presigned PUT carries no X-User-Id while presign does`() = runTest {
        val identity = object : com.comicgrader.app.auth.IdentityProvider {
            override fun userId(): String = "user-777"
            override val isDevFallback: Boolean = true
        }
        val identityClient = NetworkModule.okHttp(identity)
        val putClient = NetworkModule.presignPutClient(identity)
        assertEquals(0, putClient.interceptors.size)

        server.enqueue(
            MockResponse().setBody(
                """
                {"job_id":"job-9","presigned_urls":{"front_flat":{
                  "url":"${server.url("/signed-put/front_flat")}","s3_key":"k",
                  "method":"PUT","content_type":"image/jpeg","expires_in":60}},
                 "comic_key":"ck","required_slots":["front_flat"],"slot_plan":"slab_v1"}
                """.trimIndent(),
            ),
        )
        server.enqueue(MockResponse().setResponseCode(200))
        server.enqueue(MockResponse().setBody(jobBody()))

        val useCase = com.comicgrader.app.upload.PresignedUploadUseCase.create(
            baseUrl = server.url("/").toString(),
            identityClient = identityClient,
            putClient = putClient,
        )
        // The grade-submit leg rides the identity-stamped stack too.
        val outcome = SubmissionEngine(
            recordStore = recordStore,
            pendingStore = pendingStore,
            uploadUseCase = useCase,
            api = NetworkModule.retrofit(server.url("/").toString(), identityClient)
                .create(ComicGraderApi::class.java),
        ).run(
            recordName = "scan_gate1",
            comicId = "comic-1",
            comicTitle = "T",
            issueNumber = "1",
            slotPlan = "slab_v1",
            acceptedSlotIds = listOf("front_flat"),
            bytesBySlot = mapOf("front_flat" to byteArrayOf(1, 2, 3)),
        )
        assertTrue("outcome=$outcome", outcome is SubmissionEngine.Outcome.Submitted)

        val presign = server.takeRequest()
        assertEquals("/premium/uploads/presign", presign.path)
        assertEquals("user-777", presign.getHeader("X-User-Id"))

        val put = server.takeRequest()
        assertEquals("PUT", put.method)
        assertNull(put.getHeader("X-User-Id"))

        val submit = server.takeRequest()
        assertEquals("user-777", submit.getHeader("X-User-Id"))
        assertEquals("/grading-pipeline/grade", submit.path)
    }

    @Test
    fun `upload transient failure defers to WorkManager instead of app-side retry`() = runTest {
        val flaky = UploadUseCase { _, _, _, _, _ ->
            UploadSeamResult(
                jobId = null,
                allSucceeded = false,
                failureKind = GradeFailureKind.Transient,
                failureDetail = "upload front_flat IOException",
            )
        }
        val outcome = engine(flaky).run(
            "scan_wm", "comic-1", "T", "1", "slab_v1", listOf("front_flat"), emptyMap(),
        )
        // No /grade call fired at all: WorkManager owns this failure mode.
        assertTrue(outcome is SubmissionEngine.Outcome.UploadRetryWithBackoff)
        assertEquals(
            "upload front_flat IOException",
            (outcome as SubmissionEngine.Outcome.UploadRetryWithBackoff).detail,
        )
        assertEquals(0, server.requestCount)
    }

    @Test
    fun `upload terminal failure gives up to the user immediately`() = runTest {
        val broken = UploadUseCase { _, _, _, _, _ ->
            UploadSeamResult(jobId = null, allSucceeded = false, failureKind = GradeFailureKind.Terminal)
        }
        val outcome = engine(broken).run(
            "scan_term_up", "comic-1", "T", "1", "slab_v1", listOf("front_flat"), emptyMap(),
        )
        assertTrue(outcome is SubmissionEngine.Outcome.NotYetSubmitted)
        assertEquals(0, server.requestCount)
    }

    @Test
    fun `verified capture receipts bypass legacy grade and release local files`() = runTest {
        val image = tmp.newFile("receipt-verified.jpg").apply { writeBytes(byteArrayOf(1, 2, 3)) }
        val fileStore = PendingUploadFileStore.fromDirectory(tmp.newFolder("receipt-manifest"))
        fileStore.save("scan_receipt", mapOf("front_flat" to image.absolutePath))
        val archived = UploadUseCase { _, _, _, _, _ ->
            UploadSeamResult(
                jobId = "capture-job-1",
                allSucceeded = true,
                failureKind = null,
                archiveReceiptsVerified = true,
            )
        }
        val outcome = SubmissionEngine(
            recordStore = recordStore,
            pendingStore = pendingStore,
            uploadUseCase = archived,
            api = api,
            uploadFileStore = fileStore,
        ).run(
            "scan_receipt", "client-sub-1", "", "", "raw_premium_v2",
            listOf("front_flat"), emptyMap(),
        )

        assertTrue(outcome is SubmissionEngine.Outcome.Submitted)
        assertEquals("capture-job-1", (outcome as SubmissionEngine.Outcome.Submitted).jobId)
        assertEquals(0, server.requestCount)
        assertTrue(!image.exists())
        assertTrue(fileStore.load("scan_receipt").isEmpty())
    }

    @Test
    fun `submitted receipt state with job id skips upload and cleans intact evidence`() = runTest {
        val image = tmp.newFile("submitted-intact.jpg").apply { writeBytes(byteArrayOf(1, 2, 3)) }
        val fileStore = PendingUploadFileStore.fromDirectory(tmp.newFolder("submitted-intact-manifest"))
        fileStore.save("scan_submitted_intact", mapOf("front_flat" to image.absolutePath))
        pendingStore.recordJobId("scan_submitted_intact", "capture-job-recovered")
        pendingStore.markSubmitted("scan_submitted_intact")
        var uploadCalls = 0
        val upload = UploadUseCase { _, _, _, _, _ ->
            uploadCalls += 1
            UploadSeamResult.success("unexpected-upload")
        }

        val outcome = SubmissionEngine(
            recordStore = recordStore,
            pendingStore = pendingStore,
            uploadUseCase = upload,
            api = api,
            uploadFileStore = fileStore,
        ).run(
            "scan_submitted_intact", "comic-1", "", "", "raw_premium_v2",
            listOf("front_flat"), emptyMap(),
        )

        assertEquals(
            SubmissionEngine.Outcome.Submitted(
                "capture-job-recovered",
                recordStore.getOrCreateRecordId("scan_submitted_intact"),
            ),
            outcome,
        )
        assertEquals(0, uploadCalls)
        assertEquals(0, server.requestCount)
        assertTrue(!image.exists())
        assertTrue(fileStore.load("scan_submitted_intact").isEmpty())
    }

    @Test
    fun `submitted receipt state with partially missing evidence skips upload and clears manifest`() = runTest {
        val intact = tmp.newFile("submitted-partial-intact.jpg").apply {
            writeBytes(byteArrayOf(4, 5, 6))
        }
        val missing = File(tmp.root, "submitted-partial-missing.jpg")
        val fileStore = PendingUploadFileStore.fromDirectory(tmp.newFolder("submitted-partial-manifest"))
        fileStore.save(
            "scan_submitted_partial",
            mapOf("front_flat" to intact.absolutePath, "back_flat" to missing.absolutePath),
        )
        pendingStore.recordJobId("scan_submitted_partial", "capture-job-partial")
        pendingStore.markSubmitted("scan_submitted_partial")
        var uploadCalls = 0
        val upload = UploadUseCase { _, _, _, _, _ ->
            uploadCalls += 1
            UploadSeamResult.success("unexpected-upload")
        }

        val outcome = SubmissionEngine(
            recordStore = recordStore,
            pendingStore = pendingStore,
            uploadUseCase = upload,
            api = api,
            uploadFileStore = fileStore,
        ).run(
            "scan_submitted_partial", "comic-1", "", "", "raw_premium_v2",
            listOf("front_flat", "back_flat"), emptyMap(),
        )

        assertTrue(outcome is SubmissionEngine.Outcome.Submitted)
        assertEquals("capture-job-partial", (outcome as SubmissionEngine.Outcome.Submitted).jobId)
        assertEquals(0, uploadCalls)
        assertEquals(0, server.requestCount)
        assertTrue(!intact.exists())
        assertTrue(!missing.exists())
        assertTrue(fileStore.load("scan_submitted_partial").isEmpty())
    }

    @Test
    fun `failed receipt cleanup retains manifest and retry still skips upload`() = runTest {
        val obstacle = tmp.newFolder("submitted-cleanup-obstacle")
        File(obstacle, "child.jpg").writeBytes(byteArrayOf(7, 8, 9))
        val fileStore = PendingUploadFileStore.fromDirectory(tmp.newFolder("submitted-cleanup-manifest"))
        fileStore.save("scan_submitted_cleanup", mapOf("front_flat" to obstacle.absolutePath))
        pendingStore.recordJobId("scan_submitted_cleanup", "capture-job-cleanup")
        pendingStore.markSubmitted("scan_submitted_cleanup")
        var uploadCalls = 0
        val upload = UploadUseCase { _, _, _, _, _ ->
            uploadCalls += 1
            UploadSeamResult.success("unexpected-upload")
        }
        val submission = SubmissionEngine(
            recordStore = recordStore,
            pendingStore = pendingStore,
            uploadUseCase = upload,
            api = api,
            uploadFileStore = fileStore,
        )

        assertFailsWith<IOException> {
            submission.run(
                "scan_submitted_cleanup", "comic-1", "", "", "raw_premium_v2",
                listOf("front_flat"), emptyMap(),
            )
        }
        assertEquals(0, uploadCalls)
        assertTrue(fileStore.load("scan_submitted_cleanup").isNotEmpty())

        File(obstacle, "child.jpg").delete()
        assertTrue(obstacle.delete())
        val retry = submission.run(
            "scan_submitted_cleanup", "comic-1", "", "", "raw_premium_v2",
            listOf("front_flat"), emptyMap(),
        )
        assertTrue(retry is SubmissionEngine.Outcome.Submitted)
        assertEquals("capture-job-cleanup", (retry as SubmissionEngine.Outcome.Submitted).jobId)
        assertEquals(0, uploadCalls)
        assertTrue(fileStore.load("scan_submitted_cleanup").isEmpty())
    }

    private fun jobBody(jobId: String = "job-1") =
        """{"job_id":"$jobId","comic_id":"comic-1","status":"pending","progress":0.0}"""
}
