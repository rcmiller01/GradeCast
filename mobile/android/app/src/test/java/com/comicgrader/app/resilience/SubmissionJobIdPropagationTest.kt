package com.comicgrader.app.resilience

// WO-G P1-3 tests: the worker returns the backend job id through WorkManager
// output data AND persists it alongside the pending-submission record so
// polling survives process death. The observer reads that id and hands it to
// GradingJobController.track().

import android.content.Context
import androidx.test.core.app.ApplicationProvider
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.work.ListenableWorker
import androidx.work.testing.TestListenableWorkerBuilder
import androidx.work.workDataOf
import com.comicgrader.app.jobs.GradingJobController
import com.comicgrader.app.jobs.JobProgressState
import com.comicgrader.app.jobs.SubmissionJobObserver
import com.comicgrader.app.jobs.SubmissionRecordStore
import com.comicgrader.app.network.ComicGraderApi
import com.comicgrader.app.network.NetworkModule
import kotlinx.coroutines.test.runTest
import okhttp3.OkHttpClient
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith

@RunWith(AndroidJUnit4::class)
class SubmissionJobIdPropagationTest {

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
        recordStore = SubmissionRecordStore.fromFile(tmp.newFile("records.preferences_pb"))
        pendingStore = PendingSubmissionStore.fromFile(tmp.newFile("pending.preferences_pb"))
        // Test WorkManager so getInstance() resolves for the observer.
        androidx.work.testing.WorkManagerTestInitHelper.initializeTestWorkManager(context)
    }

    @After
    fun tearDown() {
        server.shutdown()
    }

    private fun engine(upload: com.comicgrader.app.upload.UploadUseCase? = null) = SubmissionEngine(
        recordStore = recordStore,
        pendingStore = pendingStore,
        uploadUseCase = upload,
        api = NetworkModule.retrofit(server.url("/").toString(), OkHttpClient())
            .create(ComicGraderApi::class.java),
    )

    private fun worker(recordName: String): SubmissionWorker =
        TestListenableWorkerBuilder<SubmissionWorker>(context)
            .setRunAttemptCount(0)
            .setInputData(
                workDataOf(
                    SubmissionWorker.KEY_RECORD_NAME to recordName,
                    SubmissionWorker.KEY_COMIC_ID to "comic-1",
                    SubmissionWorker.KEY_SLOTS to arrayOf("front_flat"),
                ),
            )
            .setWorkerFactory(
                object : androidx.work.WorkerFactory() {
                    override fun createWorker(
                        appContext: Context,
                        workerClassName: String,
                        workerParameters: androidx.work.WorkerParameters,
                    ): ListenableWorker =
                        SubmissionWorker(appContext, workerParameters, { engine() }, pendingStore)
                },
            )
            .build()

    @Test
    fun successCarriesJobIdInOutpDataAndPersistsIt() = runTest {
        server.enqueue(
            MockResponse().setBody("""{"job_id":"job-77","comic_id":"c","status":"pending"}"""),
        )
        val result = worker("scan_g1").doWork()
        val success = result as ListenableWorker.Result.Success
        assertEquals("job-77", success.outputData.getString(SubmissionWorker.KEY_JOB_ID))
        // Persisted alongside the pending-submission record for process death.
        assertEquals("job-77", pendingStore.jobIdOf("scan_g1"))
    }

    @Test
    fun failureCarriesNoJobId() = runTest {
        repeat(GradeResubmissionPolicy.MAX_AUTO_RESUBMITS + 1) {
            server.enqueue(MockResponse().setResponseCode(500))
        }
        val result = worker("scan_g2").doWork()
        val failure = result as ListenableWorker.Result.Failure
        assertNull(failure.outputData.getString(SubmissionWorker.KEY_JOB_ID))
        assertNotNull(failure.outputData.getString(SubmissionWorker.KEY_ERROR_DETAIL))
        assertNull(pendingStore.jobIdOf("scan_g2"))
    }

    @Test
    fun observerRoutesPersistedJobIdIntoTrackAndTerminalComplete() = runTest {
        // The worker already ran in some earlier process: only the persisted
        // id remains. The observer recovers it and tracks to terminal.
        pendingStore.recordJobId("scan_g3", "job-88")
        server.enqueue(
            MockResponse().setBody(
                """{"job_id":"job-88","comic_id":"c","status":"complete","progress":1.0,"message":"done",
                   "result":{"grade_report":{"overall_grade":"9.4"}}}""",
            ),
        )
        val controller = GradingJobController(
            api = NetworkModule.retrofit(server.url("/").toString(), OkHttpClient())
                .create(ComicGraderApi::class.java),
            recordStore = recordStore,
            pollIntervalMs = 1,
        )
        val observer = SubmissionJobObserver(
            workManager = androidx.work.WorkManager.getInstance(context),
            jobController = controller,
            jobIdLookup = { pendingStore.jobIdOf(it) },
        )
        val terminal = observer.awaitJobIdAndTrack("scan_g3")
        assertNotNull(terminal)
        val complete = terminal as JobProgressState.Complete
        assertEquals("job-88", complete.finalStatus.jobId)
        // The served result payload travels for Audit parsing.
        assertNotNull(complete.finalStatus.result)
        assertEquals(JobProgressState.Complete(complete.finalStatus), controller.state.value)
    }
}
