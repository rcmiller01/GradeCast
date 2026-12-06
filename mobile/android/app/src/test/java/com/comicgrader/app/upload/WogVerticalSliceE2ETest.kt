package com.comicgrader.app.upload

// WO-G vertical slice (upgraded from WO-A's direct-uploader invocation).
// Drives the REAL app-side flow end to end against the running backend:
//
//   session start (ScanSessionRepository, server-driven plan)
//   -> captures through CaptureViewModel with a FAKE still capturer (real
//      JPEG bytes copied into an app-style cache dir), entering the P1-4
//      detector-unavailable mode so the MANUAL shutter path is what fires
//   -> Accept per slot until the session is ReadyToSubmit
//   -> submit through ScanSubmissionCoordinator built ONLY from session
//      truth (P1-1)
//   -> the enqueue seam runs the production SubmissionEngine directly
//      (WorkManager test-driver equivalent), persisting the job id
//   -> SubmissionJobObserver recovers the persisted job id and hands it to
//      GradingJobController.track()
//   -> poll to terminal complete, route the served result payload through
//      AuditResult.fromJson (grade_report parsing)
//
// SKIPPED unless dev/live_wo_g.json exists (written by
// dev/wo_g_vertical_slice.sh).

import com.comicgrader.app.camera.StillCaptureResult
import com.comicgrader.app.camera.StillCapturer
import com.comicgrader.app.config.ConfigRepository
import com.comicgrader.app.detection.SyntheticQuads
import com.comicgrader.app.jobs.GradingJobController
import com.comicgrader.app.jobs.CaptureSubmissionLinkStore
import com.comicgrader.app.jobs.JobProgressState
import com.comicgrader.app.jobs.ScanSubmissionCoordinator
import com.comicgrader.app.jobs.SubmissionJobObserver
import com.comicgrader.app.jobs.SubmissionRecordStore
import com.comicgrader.app.jobs.sessionSubmissionSnapshot
import com.comicgrader.app.jobs.toCoordinatorRequest
import com.comicgrader.app.network.NetworkModule
import com.comicgrader.app.resilience.GradeResubmissionPolicy
import com.comicgrader.app.resilience.PendingSubmissionStore
import com.comicgrader.app.resilience.ScanRecordIdAllocator
import com.comicgrader.app.resilience.SubmissionEngine
import com.comicgrader.app.session.ScanSessionRepository
import com.comicgrader.app.ui.capture.CaptureViewModel
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.test.UnconfinedTestDispatcher
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.setMain
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import okhttp3.OkHttpClient
import okhttp3.Request
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Test
import java.io.File
import java.util.concurrent.TimeUnit

class WogVerticalSliceE2ETest {

    // CaptureViewModel builds a viewModelScope, which needs a Main
    // dispatcher in JVM tests.
    private val mainDispatcher = kotlinx.coroutines.test.UnconfinedTestDispatcher()

    @org.junit.Before
    fun setUpMain() {
        Dispatchers.setMain(mainDispatcher)
    }

    @org.junit.After
    fun tearDownMain() {
        Dispatchers.resetMain()
    }

    private val markerCandidates = listOf(File("dev/live_wo_g.json"), File("../dev/live_wo_g.json"))
    private val marker: File? get() = markerCandidates.firstOrNull { it.exists() }
    private val json = Json { ignoreUnknownKeys = true }

    private fun cfg(): Map<String, String> =
        json.parseToJsonElement(marker!!.readText()).jsonObject
            .mapValues { it.value.jsonPrimitive.content }

    private val logFile: File
        get() = File(marker!!.parentFile, "build/wog_e2e.log")

    private fun log(line: String) {
        println(line)
        logFile.parentFile?.mkdirs()
        logFile.appendText(line + "\n")
    }

    /** Fake capturer: writes a real JPEG (fixture bytes) to the target file. */
    private fun fakeCapturer(sourceJpeg: File) = object : StillCapturer {
        override fun captureToFile(target: File, onResult: (StillCaptureResult) -> Unit) {
            onResult(
                runCatching {
                    target.outputStream().use { out -> sourceJpeg.inputStream().copyTo(out) }
                    StillCaptureResult.Success(target)
                }.getOrElse { StillCaptureResult.Failure(it.message ?: "copy failed") },
            )
        }
    }

    @Test
    fun sessionCaptureAcceptSubmitTracksToAuditResult() = runBlocking {
        assumeTrue("live WO-G slice disabled (no dev/live_wo_g.json)", marker != null)
        val c = cfg()
        val baseUrl = c.getValue("base_url")
        val comicId = c.getValue("comic_id")
        val userId = c["user_id"] ?: "wo-g-slice-user"

        assumeTrue(
            "backend unreachable at $baseUrl; skipping live slice",
            runCatching {
                OkHttpClient().newCall(
                    Request.Builder().url(baseUrl + "grading-pipeline/slot-plans").build(),
                ).execute().use { it.isSuccessful }
            }.getOrDefault(false),
        )

        val http = OkHttpClient.Builder()
            .connectTimeout(15, TimeUnit.SECONDS)
            .readTimeout(60, TimeUnit.SECONDS)
            .writeTimeout(60, TimeUnit.SECONDS)
            .retryOnConnectionFailure(false)
            .addInterceptor { chain ->
                chain.proceed(
                    chain.request().newBuilder()
                        .addHeader("X-User-Id", userId)
                        .addHeader("X-User-Tier", "pro")
                        .build(),
                )
            }
            .build()

        logFile.delete()
        log("== WO-G live vertical slice: $comicId against $baseUrl ==")

        val api = NetworkModule.retrofit(baseUrl, http).create(com.comicgrader.app.network.ComicGraderApi::class.java)

        // 1. Server-driven session start, FAIL CLOSED (WO-H P1-4): no plan is
        //    guessed from response order. The CaptureViewModel holds capture
        //    until an explicit choice from the SERVED plans is made through
        //    selectPlan(), the same production decision path as on device.
        val sessionRepository = ScanSessionRepository()
        val configRepository = ConfigRepository(api)
        runBlocking { configRepository.refresh() }
        val outputDir = File(marker!!.parentFile, "build/wog_captures").apply { mkdirs() }
        val viewModel = CaptureViewModel(
            sessionRepository,
            configRepository,
            injectedCapturerParam = fakeCapturer(File(c.getValue("front"))),
            injectedOutputDir = outputDir,
        )
        // Let the config collector publish the fail-closed hold.
        kotlinx.coroutines.delay(100)
        check(viewModel.uiState.value.planSelectionRequired) {
            "server plans served but capture was NOT held for explicit selection"
        }
        val plans = viewModel.uiState.value.selectablePlans
        val plan = plans.firstOrNull { it.name == "slab_v1" } ?: plans.first()
        assertTrue(viewModel.selectPlan(plan.name))
        log("SESSION START (explicit user choice) plan=${plan.name} slots=${plan.slots.map { it.id }}")

        // 2. Captures through the SAME CaptureViewModel (the session it
        //    started via selectPlan). Detector-unavailable mode first: the
        //    manual-only shutter must be enabled.
        val requiredSlots = plan.slots.filter { it.requiredForFinalization }.map { it.id }
        for (slotId in requiredSlots) {
            viewModel.selectSlot(slotId)
            viewModel.onDetectorUnavailable(16.0)
            assertTrue(
                "manual shutter must be enabled without a detector",
                viewModel.uiState.value.shutterEnabled,
            )
            assertTrue(viewModel.captureSelected())
            assertTrue(viewModel.acceptSelected())
        }
        val uiState = viewModel.uiState.value
        assertTrue("session must be ReadyToSubmit after accepting required slots", uiState.readyToSubmit)
        assertEquals(requiredSlots.sorted(), uiState.acceptedSlotIds.sorted())
        assertEquals(plan.name, uiState.effectivePlanName)
        log("CAPTURED+ACCEPTED ${uiState.acceptedSlotIds} plan=${uiState.effectivePlanName}")

        // 3. Submit through the coordinator from SESSION TRUTH only (P1-1),
        //    with the enqueue seam running the production engine (the
        //    WorkManager test driver's role here).
        val tmpStores = File(marker!!.parentFile, "build/wog_stores").apply { mkdirs() }
        val recordStore = SubmissionRecordStore.fromFile(File(tmpStores, "records.preferences_pb"))
        val pendingStore = PendingSubmissionStore.fromFile(File(tmpStores, "pending.preferences_pb"))
        val uploadUseCase = GradingPipelineUploadUseCase.create(baseUrl, http)
        val engine = SubmissionEngine(
            recordStore = recordStore,
            pendingStore = pendingStore,
            uploadUseCase = uploadUseCase,
            api = api,
        )
        val coordinator = ScanSubmissionCoordinator(
            recordStore,
            PendingUploadFileStore.fromDirectory(tmpStores),
            CaptureSubmissionLinkStore.fromDirectory(tmpStores),
        ) {
            recordName, request ->
            val outcome = engine.run(
                recordName = recordName,
                comicId = request.comicId,
                comicTitle = "WO-G Slice",
                issueNumber = "1",
                slotPlan = request.slotPlan,
                acceptedSlotIds = request.acceptedSlotIds,
                filesBySlot = request.filesBySlot,
            )
            assertTrue("engine must submit, got $outcome", outcome is SubmissionEngine.Outcome.Submitted)
        }
        val snapshot = sessionSubmissionSnapshot(
            state = sessionRepository.state.value,
            comicId = comicId,
            filesBySlot = uiState.filesBySlot,
        )
        assertNotNull(snapshot)
        val recordName = coordinator.submitScan(snapshot!!.toCoordinatorRequest()).recordName
        log("SUBMITTED record=$recordName plan=${snapshot.slotPlan}")
        val persistedJobId = pendingStore.jobIdOf(recordName)
        assertNotNull("job id must be persisted alongside the pending record", persistedJobId)
        log("JOB ID (persisted) = $persistedJobId")

        // 4. Observer routes the job id into track(); poll to terminal.
        // Transient poll failures (read timeouts while the single-worker
        // backend is busy) are tolerated by re-tracking the same job id; the
        // job keeps processing server-side.
        val jobController = GradingJobController(api, recordStore, pollIntervalMs = 2_000)
        val observer = SubmissionJobObserver(
            workManager = null,
            jobController = jobController,
            jobIdLookup = { pendingStore.jobIdOf(it) },
        )
        var terminal: JobProgressState? = null
        var attempt = 0
        while (attempt < 40) {
            val outcome = observer.awaitJobIdAndTrack(recordName, maxPolls = Int.MAX_VALUE / 2)
            if (outcome is JobProgressState.Complete) {
                terminal = outcome
                break
            }
            val transient =
                ((outcome as? JobProgressState.Failed)?.error
                    ) is com.comicgrader.app.jobs.GradingJobError.NetworkFailure
            if (outcome == null || transient) {
                attempt++
                log("poll attempt $attempt hit transient failure ($outcome); re-tracking")
                kotlinx.coroutines.delay(5_000)
                continue
            }
            terminal = outcome
            break
        }
        assertTrue("job must complete, got $terminal", terminal is JobProgressState.Complete)
        val complete = terminal as JobProgressState.Complete
        assertEquals(persistedJobId, complete.finalStatus.jobId)

        // 5. Terminal routing: the served payload parses into Audit models.
        val audit = com.comicgrader.app.ui.results.AuditResult.fromJson(complete.finalStatus.result)
        assertNotNull("grade_report must parse into AuditResult", audit)
        log("AUDIT grade=${audit?.gradeStr} netDeduction=${audit?.servedTotalDeduction} views=${audit?.viewsAnalyzed}")
        log("RESULT: COMPLETE jobId=${complete.finalStatus.jobId}")
    }
}
