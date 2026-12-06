package com.comicgrader.app.upload

// WO-H P1-5: a slab auto-switch observed during upload used to be reported to
// an in-memory ScanSessionRepository that the WorkManager carrier never had
// (and that would be Idle again after process death anyway). Now the switch
// is persisted into the record's durable manifest by the engine, and a retry
// run adopts the PERSISTED effective plan, updating the remaining slot
// contract from it. This test drives the ACTUAL production carrier path:
// WorkManagerUploadCarrier.enqueueSubmission -> real SubmissionWorker (via
// the production SubmissionWorkerFactory class) -> SubmissionEngine, then a
// fresh engine instance (process-death stand-in) re-running from the
// persisted state.

import android.content.Context
import androidx.test.core.app.ApplicationProvider
import androidx.work.Configuration
import androidx.work.WorkInfo
import androidx.work.WorkManager
import androidx.work.testing.WorkManagerTestInitHelper
import com.comicgrader.app.auth.IdentityProvider
import com.comicgrader.app.jobs.SubmissionRecordStore
import com.comicgrader.app.network.ComicGraderApi
import com.comicgrader.app.network.NetworkModule
import com.comicgrader.app.resilience.PendingSubmissionStore
import com.comicgrader.app.resilience.SubmissionEngine
import com.comicgrader.app.resilience.SubmissionWorker
import com.comicgrader.app.resilience.SubmissionWorkerFactory
import kotlinx.coroutines.runBlocking
import okhttp3.OkHttpClient
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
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
class DurableSlabSwitchCarrierTest {

    @get:Rule
    val tmp = TemporaryFolder()

    private lateinit var server: MockWebServer
    private lateinit var context: Context

    @Before
    fun setUp() {
        server = MockWebServer()
        server.start()
        context = ApplicationProvider.getApplicationContext()
    }

    @After
    fun tearDown() {
        server.shutdown()
    }

    /** Serves upload responses pinning slab_v1 plus the plan catalog. */
    private inner class SwitchingDispatcher : Dispatcher() {
        val gradeCalls = mutableListOf<String>()
        val uploadRequests = mutableListOf<RecordedRequest>()

        override fun dispatch(request: RecordedRequest): MockResponse {
            val path = request.path ?: ""
            return when {
                path.startsWith("/grading-pipeline/upload") -> {
                    uploadRequests.add(request)
                    MockResponse().setBody(
                        """{"view":"front_flat","uploaded":true,"grading_ready":true,
                           "effective_plan":"slab_v1","intake_classification_blocked":false}""",
                    )
                }

                path.startsWith("/grading-pipeline/slot-plans") ->
                    MockResponse().setBody(SLAB_CATALOG)

                path.startsWith("/grading-pipeline/grade") -> {
                    gradeCalls.add(request.getHeader("Idempotency-Key") ?: "")
                    // Pass 1 fails the grade leg so the submission stays
                    // pending (its manifest must survive for the retry);
                    // the retry pass succeeds.
                    if (gradeCalls.size <= 3) {
                        MockResponse().setResponseCode(500)
                    } else {
                        MockResponse().setBody(
                            """{"job_id":"job-switch-1","comic_id":"comic-slab","status":"pending"}""",
                        )
                    }
                }

                else -> MockResponse().setResponseCode(404)
            }
        }
    }

    private fun image(dir: java.io.File, name: String): String =
        dir.resolve(name).apply { writeBytes(byteArrayOf(1, 2, 3)) }.absolutePath

    /** Extracts one multipart form field's value from a recorded request. */
    private fun formField(request: RecordedRequest, name: String): String? {
        val contentType = request.getHeader("Content-Type") ?: return null
        val boundary = Regex("boundary=(.+)").find(contentType)?.groupValues?.get(1) ?: return null
        val raw = request.body.clone().readUtf8()
        return raw.split("--$boundary")
            .firstOrNull { it.contains("name=\"$name\"") }
            ?.substringAfter("\r\n\r\n")
            ?.trimEnd('\r', '\n')
    }

    @Test
    fun `carrier path persists the switch and retries adopt the persisted contract`() = runBlocking {
        val dispatcher = SwitchingDispatcher()
        server.dispatcher = dispatcher

        val stores = tmp.newFolder("stores")
        val captures = tmp.newFolder("captures")
        // The PRODUCTION manifest store lives under context.filesDir and is
        // shared by the carrier AND the engine (that identity is the whole
        // point of P1-5), so both sides use fromContext here.
        val fileStore = PendingUploadFileStore.fromContext(context)
        val recordStore = SubmissionRecordStore.fromFile(java.io.File(stores, "records.preferences_pb"))
        val pendingStore = PendingSubmissionStore.fromFile(java.io.File(stores, "pending.preferences_pb"))
        val identityClient = NetworkModule.okHttp(object : IdentityProvider {
            override fun userId() = "wo-h-slice"
            override val isDevFallback = true
        })
        val api = NetworkModule.retrofit(server.url("/").toString(), identityClient)
            .create(ComicGraderApi::class.java)

        // PRODUCTION wiring: WorkManagerUploadCarrier.canonical behind the
        // production factory class, enqueued via WorkManager.getInstance.
        WorkManagerTestInitHelper.initializeTestWorkManager(
            context,
            Configuration.Builder()
                .setWorkerFactory(
                    SubmissionWorkerFactory { _ ->
                        SubmissionEngine(
                            recordStore = recordStore,
                            pendingStore = pendingStore,
                            uploadUseCase = GradingPipelineUploadUseCase.create(
                                server.url("/").toString(), identityClient,
                            ),
                            api = api,
                            uploadFileStore = PendingUploadFileStore.fromContext(context),
                        )
                    },
                )
                .build(),
        )
        val driver = WorkManagerTestInitHelper.getTestDriver(context)!!
        val carrier = WorkManagerUploadCarrier.canonical(server.url("/").toString(), identityClient)(context)

        val recordName = carrier.enqueueSubmission(
            comicId = "comic-slab",
            comicTitle = "",
            issueNumber = "",
            slotPlan = "raw_premium_v1",
            acceptedSlotIds = listOf("front_flat"),
            // Carrier persists the manifest BEFORE enqueue (work order A).
            filesBySlot = mapOf("front_flat" to image(captures, "front.jpg")),
        )
        // Returning from enqueue means both the persistent outbox marker and
        // WorkManager's unique-work transaction are visible.
        assertEquals(
            com.comicgrader.app.resilience.PendingSubmissionState.NotYetSubmitted,
            PendingSubmissionStore.fromContext(context).stateOf(recordName),
        )
        assertTrue(
            WorkManager.getInstance(context).getWorkInfosForUniqueWork(
                SubmissionWorker.uniqueWorkName(recordName),
            ).get().isNotEmpty(),
        )

        // Drive the real worker to SUCCEEDED through the test driver. The
        // carrier enqueues UNIQUE work exactly as production does; Robolectric's
        // main looper must be idled so WorkManager's runnables execute.
        val workManager = WorkManager.getInstance(context)
        var state: WorkInfo.State? = null
        var guard = 0
        while (guard++ < 200) {
            org.robolectric.shadows.ShadowLooper.idleMainLooper()
            val infos = workManager.getWorkInfosForUniqueWork(
                SubmissionWorker.uniqueWorkName(recordName),
            ).get()
            if (infos.isNotEmpty()) {
                driver.setAllConstraintsMet(infos.first().id)
                state = infos.first().state
                if (state == WorkInfo.State.SUCCEEDED || state == WorkInfo.State.FAILED) break
            }
            Thread.sleep(25)
        }
        // Pass 1 ends FAILED (grade 500s exhaust the bounded app loop): the
        // record stays pending, which is exactly the process-death-shaped
        // state the durability fix targets.
        assertEquals(WorkInfo.State.FAILED, state)

        // PASS 1 pinned the switch durably into the record manifest, even
        // though the worker's repository-less uploader could not report it.
        val (persistedPlan, blocked, _) = fileStore.loadOutcome(recordName)
        assertEquals("slab_v1", persistedPlan)
        assertTrue(!blocked)
        assertTrue("grade must have been attempted", dispatcher.gradeCalls.isNotEmpty())
        assertEquals("raw_premium_v1", formField(dispatcher.uploadRequests[0], "slot_plan"))

        // PROCESS DEATH stand-in: a FRESH engine instance (same durable
        // stores) retries the record declaring the STALE original plan. It
        // slot contract from it (slab_v1 adds back_flat).
        val freshEngine = SubmissionEngine(
            recordStore = recordStore,
            pendingStore = pendingStore,
            uploadUseCase = GradingPipelineUploadUseCase.create(server.url("/").toString(), identityClient),
            api = api,
            uploadFileStore = PendingUploadFileStore.fromContext(context),
        )
        val outcome = freshEngine.run(
            recordName = recordName,
            comicId = "comic-slab",
            comicTitle = "",
            issueNumber = "",
            slotPlan = "raw_premium_v1", // stale declaration, as after restart
            acceptedSlotIds = listOf("front_flat"), // stale pre-switch contract
            // The retry carries stills for the FULL persisted contract so
            // the remapped set can actually complete.
            filesBySlot = mapOf(
                "front_flat" to image(captures, "front.jpg"),
                "back_flat" to image(captures, "back.jpg"),
            ),
        )
        assertTrue(
            "expected Submitted from the remapped-contract run, got $outcome",
            outcome is SubmissionEngine.Outcome.Submitted,
        )
        val retryUpload = dispatcher.uploadRequests.last()
        assertEquals("slab_v1", formField(retryUpload, "slot_plan"))
        assertEquals("back_flat", formField(retryUpload, "view"))
    }

    companion object {
        private val SLAB_CATALOG = """
            {"plans":[
              {"name":"raw_premium_v1","version":1,"deprecated":false,"slab_switches_to":"slab_v1",
               "slots":[{"id":"front_flat","archetype":"flat","order":1,
                         "required_for_capture":true,"required_for_finalization":true,
                         "guide":{"title":"F","body":"b"}}]},
              {"name":"slab_v1","version":1,"deprecated":false,"slab_switches_to":null,
               "slots":[{"id":"front_flat","archetype":"flat","order":1,
                         "required_for_capture":true,"required_for_finalization":true,
                         "guide":{"title":"F","body":"b"}},
                        {"id":"back_flat","archetype":"flat","order":2,
                         "required_for_capture":true,"required_for_finalization":true,
                         "guide":{"title":"B","body":"b"}}]}]}
        """.trimIndent()
    }
}
