package com.comicgrader.app.resilience

// WO-H P1-1: the production defect was that NO WorkerFactory was registered,
// so WorkManager's DEFAULT factory tried to reflectively build SubmissionWorker
// through a zero-arg constructor and threw NoSuchMethodException: queued
// submissions never ran. These tests pin the REAL enqueue path:
// WorkManager.getInstance(context) exactly as production enqueues, resolved
// through the SAME factory class ComicGraderApp registers, driving doWork()
// against a MockWebServer backend.

import android.content.Context
import androidx.test.core.app.ApplicationProvider
import androidx.work.Configuration
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.WorkInfo
import androidx.work.WorkManager
import androidx.work.workDataOf
import androidx.work.testing.WorkManagerTestInitHelper
import com.comicgrader.app.jobs.SubmissionRecordStore
import com.comicgrader.app.network.ComicGraderApi
import com.comicgrader.app.network.NetworkModule
import com.comicgrader.app.upload.GradeFailureKind
import com.comicgrader.app.upload.UploadSeamResult
import com.comicgrader.app.upload.UploadUseCase
import kotlinx.coroutines.runBlocking
import okhttp3.OkHttpClient
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

@RunWith(RobolectricTestRunner::class)
class SubmissionWorkerFactoryTest {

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
    }

    @After
    fun tearDown() {
        server.shutdown()
    }

    /** The engine the factory will hand the worker, wired to MockWebServer. */
    private fun engine(): SubmissionEngine {
        val api = NetworkModule.retrofit(server.url("/").toString(), OkHttpClient())
            .create(ComicGraderApi::class.java)
        return SubmissionEngine(
            recordStore = recordStore,
            pendingStore = pendingStore,
            uploadUseCase = UploadUseCase { _, _, _, _, _ ->
                UploadSeamResult(null, allSucceeded = true, failureKind = null)
            },
            api = api,
        )
    }

    private fun initializeRealFactoryWorkManager() {
        // The SAME factory class ComicGraderApp.workManagerConfiguration uses;
        // only the engine's network target is pointed at the test server.
        val configuration = Configuration.Builder()
            .setWorkerFactory(SubmissionWorkerFactory { engine() })
            .build()
        WorkManagerTestInitHelper.initializeTestWorkManager(context, configuration)
    }

    private fun enqueueLikeProduction(recordName: String) {
        // Exactly what WorkManagerUploadCarrier.enqueueSubmission does.
        WorkManager.getInstance(context).enqueueUniqueWork(
            SubmissionWorker.uniqueWorkName(recordName),
            androidx.work.ExistingWorkPolicy.KEEP,
            OneTimeWorkRequestBuilder<SubmissionWorker>()
                .setInputData(
                    workDataOf(
                        SubmissionWorker.KEY_RECORD_NAME to recordName,
                        SubmissionWorker.KEY_COMIC_ID to "comic-factory",
                        SubmissionWorker.KEY_COMIC_TITLE to "T",
                        SubmissionWorker.KEY_ISSUE_NUMBER to "1",
                    ),
                )
                .build(),
        )
    }

    @Test
    fun `factory resolves the worker without NoSuchMethodException`() = runBlocking {
        // TestListenableWorkerBuilder routes construction through the given
        // WorkerFactory exactly as production WorkManager does. Before WO-H
        // this resolution fell back to the DEFAULT factory, which demanded a
        // zero-arg constructor that does not exist.
        val worker = androidx.work.testing.TestListenableWorkerBuilder<SubmissionWorker>(context)
            .setWorkerFactory(SubmissionWorkerFactory { engine() })
            .build()
        assertTrue("expected a SubmissionWorker instance", worker is SubmissionWorker)
    }

    @Test
    fun `real enqueue path runs the worker through the registered factory`() = runBlocking {
        initializeRealFactoryWorkManager()
        server.enqueue(MockResponse().setBody("""{"job_id":"job-w1","comic_id":"c","status":"pending"}"""))

        enqueueLikeProduction("scan_factory_1")
        val driver = WorkManagerTestInitHelper.getTestDriver(context)
        driver?.setAllConstraintsMet(WorkManager.getInstance(context).getWorkInfosForUniqueWork(
            SubmissionWorker.uniqueWorkName("scan_factory_1"),
        ).get().first().id)

        // Wait for SUCCEEDED (the worker ran doWork end to end). Robolectric's
        // main looper carries WorkManager's runnables, so idle it each pass.
        val deadline = System.currentTimeMillis() + 15_000
        var state: WorkInfo.State? = null
        while (System.currentTimeMillis() < deadline) {
            org.robolectric.shadows.ShadowLooper.idleMainLooper()
            state = WorkManager.getInstance(context).getWorkInfosForUniqueWork(
                SubmissionWorker.uniqueWorkName("scan_factory_1"),
            ).get().firstOrNull()?.state
            if (state == WorkInfo.State.SUCCEEDED || state == WorkInfo.State.FAILED) break
            Thread.sleep(50)
        }
        assertEquals(WorkInfo.State.SUCCEEDED, state)

        // The engine actually reached POST /grade and cleared pending state.
        assertEquals("/grading-pipeline/grade", server.takeRequest().path)
        assertEquals(PendingSubmissionState.Submitted, pendingStore.stateOf("scan_factory_1"))
    }
}
