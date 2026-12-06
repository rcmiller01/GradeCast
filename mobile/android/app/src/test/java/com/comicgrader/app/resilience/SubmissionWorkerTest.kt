package com.comicgrader.app.resilience

import android.content.Context
import androidx.test.core.app.ApplicationProvider
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.work.ListenableWorker
import androidx.work.testing.TestListenableWorkerBuilder
import androidx.work.workDataOf
import com.comicgrader.app.jobs.SubmissionRecordStore
import com.comicgrader.app.network.ComicGraderApi
import com.comicgrader.app.network.NetworkModule
import com.comicgrader.app.upload.GradeFailureKind
import com.comicgrader.app.upload.UploadSeamResult
import com.comicgrader.app.upload.UploadUseCase
import kotlinx.coroutines.test.runTest
import okhttp3.OkHttpClient
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith

/**
 * WorkManager-layer pins driven with the official work-testing helpers:
 * retry counts bounded, one retry layer per failure mode, and pending-state
 * transitions visible through the worker's results.
 */
@RunWith(AndroidJUnit4::class)
class SubmissionWorkerTest {

    @get:Rule
    val tmp = TemporaryFolder()

    private lateinit var server: MockWebServer
    private lateinit var context: Context
    private lateinit var recordStore: SubmissionRecordStore
    private lateinit var pendingStore: PendingSubmissionStore

    @Before
    fun setUp() {
        server = MockWebServer()
        server.start()
        context = ApplicationProvider.getApplicationContext()
        // One DataStore instance per physical file for the whole test class.
        recordStore = SubmissionRecordStore.fromFile(tmp.newFile("records.preferences_pb"))
        pendingStore = PendingSubmissionStore.fromFile(tmp.newFile("pending.preferences_pb"))
    }

    @After
    fun tearDown() {
        server.shutdown()
    }

    private fun engine(upload: UploadUseCase? = null, files: com.comicgrader.app.upload.PendingUploadFileStore? = null) = SubmissionEngine(
        recordStore = recordStore,
        pendingStore = pendingStore,
        uploadUseCase = upload,
        uploadFileStore = files,
        api = NetworkModule.retrofit(server.url("/").toString(), OkHttpClient())
            .create(ComicGraderApi::class.java),
    )

    private fun worker(recordName: String, attempt: Int, upload: UploadUseCase? = null,
        files: com.comicgrader.app.upload.PendingUploadFileStore? = null):
        SubmissionWorker =
        TestListenableWorkerBuilder<SubmissionWorker>(context)
            .setRunAttemptCount(attempt)
            .setInputData(
                workDataOf(
                    SubmissionWorker.KEY_RECORD_NAME to recordName,
                    SubmissionWorker.KEY_COMIC_ID to "comic-1",
                    SubmissionWorker.KEY_COMIC_TITLE to "T",
                    SubmissionWorker.KEY_ISSUE_NUMBER to "1",
                    SubmissionWorker.KEY_SLOT_PLAN to "five_view_acquisition_v1",
                    SubmissionWorker.KEY_SLOTS to arrayOf("front_flat"),
                ),
            )
            .setWorkerFactory(
                object : androidx.work.WorkerFactory() {
                    override fun createWorker(
                        appContext: Context,
                        workerClassName: String,
                        workerParameters: androidx.work.WorkerParameters,
                    ): ListenableWorker = SubmissionWorker(
                        appContext,
                        workerParameters,
                        // Named so the trailing lambda is never read as the
                        // WO-G pendingStoreOverride constructor parameter.
                        engineFactory = { engine(upload, files) },
                    )
                },
            )
            .build()

    @Test
    fun `success maps to Result success and clears pending`() = runTest {
        server.enqueue(MockResponse().setBody("""{"job_id":"j","comic_id":"c","status":"pending"}"""))
        val result = worker("scan_w1", attempt = 0).doWork()
        // WO-G P1-3: success now carries the job id in output data, so assert
        // on the Success variant rather than data-less equality.
        org.junit.Assert.assertTrue(
            "expected success, got $result",
            result is ListenableWorker.Result.Success,
        )
        assertEquals(PendingSubmissionState.Submitted, pendingStore.stateOf("scan_w1"))
    }

    @Test
    fun `workmanager attempts are hard-capped`() = runTest {
        // At the attempt cap the worker fails BEFORE any network attempt:
        // WorkManager's backoff loop must not be unbounded.
        val result = worker(
            "scan_cap",
            attempt = GradeResubmissionPolicy.MAX_WORKMANAGER_ATTEMPTS,
        ).doWork()
        val failure = result as ListenableWorker.Result.Failure
        assertNotNull(failure.outputData.getString(SubmissionWorker.KEY_ERROR_DETAIL))
        assertEquals(0, server.requestCount)
        assertEquals(com.comicgrader.app.history.ScanOutcome.FAILED,
            com.comicgrader.app.history.HistoryStore.fromContext(context).records()
                .single { it.recordId == "scan_cap" }.outcome)
    }

    @Test
    fun `upload transient trouble retries via workmanager below the cap`() = runTest {
        val flaky = UploadUseCase { _, _, _, _, _ ->
            UploadSeamResult(null, allSucceeded = false, failureKind = GradeFailureKind.Transient)
        }
        val result = worker("scan_rt", attempt = 0, upload = flaky).doWork()
        assertEquals(ListenableWorker.Result.retry(), result)
        // No /grade call fired for this failure mode.
        assertEquals(0, server.requestCount)
        org.junit.Assert.assertTrue(com.comicgrader.app.history.HistoryStore.fromContext(context).records()
            .none { it.recordId == "scan_rt" })
    }

    @Test
    fun `upload transient trouble stops retrying at the cap`() = runTest {
        val flaky = UploadUseCase { _, _, _, _, _ ->
            UploadSeamResult(
                null,
                allSucceeded = false,
                failureKind = GradeFailureKind.Transient,
                failureDetail = "upload front_flat SocketTimeoutException",
            )
        }
        val result = worker(
            "scan_rtcap",
            attempt = GradeResubmissionPolicy.MAX_WORKMANAGER_ATTEMPTS - 1,
            upload = flaky,
        ).doWork()
        val failure = result as ListenableWorker.Result.Failure
        assertEquals(
            "upload front_flat SocketTimeoutException",
            failure.outputData.getString(SubmissionWorker.KEY_ERROR_DETAIL),
        )
    }

    @Test
    fun `terminal upload exhaustion is visible in live and reopened History under the same identity`() = runTest {
        val record = "scan_history_exhausted"
        val history = com.comicgrader.app.history.HistoryStore.fromContext(context)
        val identity = recordStore.getOrCreateRecordId(record)
        val photo = tmp.root.resolve("accepted-original.jpg").apply { writeText("original accepted image") }
        val original = photo.readBytes()
        val files = com.comicgrader.app.upload.PendingUploadFileStore.fromDirectory(tmp.root.resolve("upload-files"))
        files.save(record, mapOf("front_flat" to photo.path))
        val flaky = object : UploadUseCase {
            override suspend fun upload(acceptedSlotIds: List<String>, bytesBySlot: Map<String, ByteArray>,
                comicTitle: String, issueNumber: String, slotPlan: String?): UploadSeamResult = error("must use retained files")
            override suspend fun uploadFiles(acceptedSlotIds: List<String>, filesBySlot: Map<String, String>,
                comicId: String, comicTitle: String, issueNumber: String, slotPlan: String?): UploadSeamResult {
                assertEquals(listOf("front_flat"), acceptedSlotIds)
                assertEquals(mapOf("front_flat" to photo.path), filesBySlot)
                return UploadSeamResult(null, allSucceeded = false,
                    failureKind = GradeFailureKind.Transient, failureDetail = "UnknownHostException")
            }
        }
        val result = worker(record, GradeResubmissionPolicy.MAX_WORKMANAGER_ATTEMPTS - 1, flaky, files).doWork()
        org.junit.Assert.assertTrue(result is ListenableWorker.Result.Failure)
        assertEquals(PendingSubmissionState.NotYetSubmitted, pendingStore.stateOf(record))
        assertEquals(identity, recordStore.getOrCreateRecordId(record))
        kotlin.test.assertContentEquals(original, photo.readBytes())
        assertEquals(mapOf("front_flat" to photo.path), files.load(record))
        assertEquals(com.comicgrader.app.history.ScanOutcome.FAILED,
            history.records().singleOrNull { it.recordId == record }?.outcome)
        worker(record, GradeResubmissionPolicy.MAX_WORKMANAGER_ATTEMPTS - 1, flaky, files).doWork()
        assertEquals(1, history.records().count { it.recordId == record })
        assertEquals("five_view_acquisition_v1", history.records().single { it.recordId == record }.planName)
        val reopened = com.comicgrader.app.history.HistoryStore.fromFile(
            java.io.File(context.filesDir, "history/history.json"))
        assertEquals(com.comicgrader.app.history.ScanOutcome.FAILED,
            reopened.records().single { it.recordId == record }.outcome)
    }

    @Test
    fun `grade exhaustion maps to failure not retry so layers never stack`() = runTest {
        repeat(GradeResubmissionPolicy.MAX_AUTO_RESUBMITS + 1) {
            server.enqueue(MockResponse().setResponseCode(500))
        }
        val result = worker("scan_stack", attempt = 0).doWork()
        // Bounded app-level loop exhausted: Result.failure(), NOT Result.retry().
        // WorkManager backoff must never be stacked on the application loop.
        val failure = result as ListenableWorker.Result.Failure
        assertNotNull(failure.outputData.getString(SubmissionWorker.KEY_ERROR_DETAIL))
        assertEquals(GradeResubmissionPolicy.MAX_AUTO_RESUBMITS, server.requestCount)
        assertEquals(
            PendingSubmissionState.NotYetSubmitted,
            pendingStore.stateOf("scan_stack"),
        )
    }

    @Test
    fun `missing input supplies a reviewable failure without network requests`() = runTest {
        val result = worker(" ", attempt = 0).doWork() as ListenableWorker.Result.Failure
        org.junit.Assert.assertTrue(result.outputData.getString(SubmissionWorker.KEY_ERROR_DETAIL)!!.contains("record ID"))
        assertEquals(0, server.requestCount)
    }

    @Test
    fun `long terminal error cannot exceed WorkManager output limit`() = runTest {
        val rejected = UploadUseCase { _, _, _, _, _ ->
            UploadSeamResult(null, allSucceeded = false, failureKind = GradeFailureKind.Terminal,
                failureDetail = "x".repeat(20_000))
        }
        val result = worker("scan-long", attempt = 0, upload = rejected).doWork() as ListenableWorker.Result.Failure
        assertEquals(2_000, result.outputData.getString(SubmissionWorker.KEY_ERROR_DETAIL)!!.length)
    }

    @Test
    fun `worker cancellation is not converted into an upload retry`() = runTest {
        val cancelled = UploadUseCase { _, _, _, _, _ -> throw kotlinx.coroutines.CancellationException("stopped") }
        kotlin.test.assertFailsWith<kotlinx.coroutines.CancellationException> {
            worker("scan-cancelled", attempt = 0, upload = cancelled).doWork()
        }
    }
}
