package com.comicgrader.app.ui.capture

import com.comicgrader.app.camera.CameraFeatureSupport
import com.comicgrader.app.camera.StillCaptureResult
import com.comicgrader.app.camera.StillCapturer
import com.comicgrader.app.config.ConfigRepository
import com.comicgrader.app.network.ComicGraderApi
import com.comicgrader.app.network.GuideStringsCatalog
import com.comicgrader.app.network.QualityThresholdsResponse
import com.comicgrader.app.network.SlotGuide
import com.comicgrader.app.network.SlotPlan
import com.comicgrader.app.network.SlotPlanSlot
import com.comicgrader.app.network.SlotPlansResponse
import com.comicgrader.app.session.ScanSessionRepository
import com.comicgrader.app.session.PreSubmissionScanStore
import com.comicgrader.app.session.SlotCaptureState
import com.comicgrader.app.telemetry.AcquisitionEventStore
import com.comicgrader.app.telemetry.AcquisitionEventType
import com.comicgrader.app.telemetry.AcquisitionTelemetryRecorder
import com.comicgrader.app.telemetry.TimeInSlotBucket
import com.comicgrader.app.upload.PresignRequest
import com.comicgrader.app.upload.PresignResponse
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.setMain
import java.io.File
import kotlin.test.AfterTest
import kotlin.test.BeforeTest
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertNotNull
import kotlin.test.assertNull
import kotlin.test.assertTrue

// WO-B: the shutter must run a real takePicture, bind the produced file path
// to the selected slot, and only then mark the slot Captured. The hardware is
// faked behind StillCapturer so the ordering and failure paths are provable
// without a camera. Hardware takePicture behavior itself stays out of unit
// scope (no emulator camera here).
@OptIn(ExperimentalCoroutinesApi::class)
class CaptureStillBindingTest {

    private val dispatcher = StandardTestDispatcher()

    @BeforeTest
    fun setUp() {
        Dispatchers.setMain(dispatcher)
    }

    @AfterTest
    fun tearDown() {
        Dispatchers.resetMain()
    }

    private fun fixturePlan(): SlotPlan = SlotPlan(
        name = "raw_premium_v1",
        version = 1,
        deprecated = false,
        captureApiEnabled = true,
        slots = listOf(
            SlotPlanSlot(
                id = "front_flat",
                archetype = "flat",
                order = 1,
                requiredForCapture = true,
                requiredForFinalization = true,
                guideTextKey = null,
                guide = SlotGuide(key = "front_flat", title = "front_flat", body = "guide"),
            ),
            SlotPlanSlot(
                id = "back_flat",
                archetype = "flat",
                order = 2,
                requiredForCapture = true,
                requiredForFinalization = true,
                guideTextKey = null,
                guide = SlotGuide(key = "back_flat", title = "back_flat", body = "guide"),
            ),
        ),
    )

    private fun configRepo(): ConfigRepository {
        val api = object : ComicGraderApi {
            override suspend fun uploadPipelineView(
                parts: List<okhttp3.MultipartBody.Part>,
            ): com.comicgrader.app.upload.ViewUploadStatus =
                throw IllegalStateException("not used")

            override suspend fun slotPlans() = SlotPlansResponse(listOf(fixturePlan()))

            override suspend fun qualityThresholds() = QualityThresholdsResponse(
                policyVersion = "test",
                enabled = false,
                dryRun = true,
                severityVerdicts = emptyMap(),
                analysisFailureVerdict = "reject",
                thresholds = emptyMap(),
                viewArchetypes = emptyMap(),
            )

            override suspend fun guideStrings() = GuideStringsCatalog("v1", emptyMap())

            override suspend fun presignUploads(body: PresignRequest): PresignResponse =
                throw UnsupportedOperationException()

            override suspend fun submitGrade(
                comicId: String,
                idempotencyKey: String,
            ): com.comicgrader.app.jobs.PremiumJobStatus = throw UnsupportedOperationException()

            override suspend fun jobStatus(jobId: String): com.comicgrader.app.jobs.PremiumJobStatus =
                throw UnsupportedOperationException()
        }
        return ConfigRepository(api).also { repo -> runBlocking { repo.refresh() } }
    }

    /**
     * Fake still capturer: records the target file and hands the test the
     * pending callback so outcomes are delivered explicitly.
     */
    private class FakeStillCapturer : StillCapturer {
        var lastTargetFile: File? = null
            private set
        var captureCount: Int = 0
            private set
        private var pending: ((StillCaptureResult) -> Unit)? = null

        override fun captureToFile(targetFile: File, onResult: (StillCaptureResult) -> Unit) {
            captureCount += 1
            lastTargetFile = targetFile
            pending = onResult
        }

        fun deliver(result: StillCaptureResult) {
            val callback = pending
            pending = null
            callback?.invoke(result)
        }
    }

    private fun tempDir(): File = createTempDir(prefix = "wo_b_stills")

    @Test
    fun stockReturnAfterProcessRecreationBindsOnlyTheOriginalSlotOnce() {
        val captures = tempDir()
        val ledger = tempDir()
        fun vm() = CaptureViewModel(
            ScanSessionRepository(), configRepo(), injectedCapturerParam = FakeStillCapturer(),
            injectedOutputDir = captures, preSubmissionStore = PreSubmissionScanStore.fromDirectory(captures, ledger),
            ledgerIoDispatcher = dispatcher,
        )
        val first = vm()
        advanceDurableUntil { first.uiState.value.planSelectionRequired }
        assertTrue(first.selectPlan("raw_premium_v1"))
        advanceDurableUntil { first.uiState.value.scanRecordName != null }
        val scan = assertNotNull(first.uiState.value.scanRecordName)
        assertTrue(first.captureSelected())
        val file = File(captures, "slot_front_flat_external.jpg").apply { writeBytes(byteArrayOf(1, 2, 3)) }
        val restored = vm()
        advanceDurableUntil { restored.uiState.value.scanRecordName != null }
        restored.useStockCamera()
        assertFalse(restored.uiState.value.detectorAvailable)
        assertFalse(restored.finishStockCapture("another_scan", "front_flat", StillCaptureResult.Success(file)))
        assertFalse(restored.finishStockCapture(scan, "back_flat", StillCaptureResult.Success(file)))
        assertTrue(restored.finishStockCapture(scan, "front_flat", StillCaptureResult.Success(file)))
        advanceDurableUntil { restored.uiState.value.filesBySlot["front_flat"] == file.canonicalPath }
        assertFalse(restored.finishStockCapture(scan, "front_flat", StillCaptureResult.Success(file)))
        assertEquals(SlotCaptureState.Captured, restored.uiState.value.slots.first().capture)
        assertTrue(restored.acceptSelected(com.comicgrader.app.telemetry.ReviewOutcome.ACCEPTED_COMPLETE))
        advanceDurableUntil { restored.uiState.value.selectedSlotId == "back_flat" }
        assertFalse(restored.finishStockCapture(scan, "front_flat", StillCaptureResult.Success(file)))
        assertEquals(file.canonicalPath, restored.uiState.value.filesBySlot["front_flat"])
        captures.deleteRecursively(); ledger.deleteRecursively()
    }

    @Test
    fun suppliedPhotoBindsThroughDurableSlotReviewWithoutClaimingAShutterEvent() {
        val captures = tempDir()
        val ledger = tempDir()
        val eventStore = AcquisitionEventStore.fromFile(File(ledger, "acquisition.json"))
        val store = PreSubmissionScanStore.fromDirectory(captures, ledger)
        val vm = CaptureViewModel(
            ScanSessionRepository(), configRepo(), injectedOutputDir = captures,
            preSubmissionStore = store, acquisitionTelemetry = AcquisitionTelemetryRecorder(store, eventStore),
            ledgerIoDispatcher = dispatcher,
        )
        advanceDurableUntil { vm.uiState.value.planSelectionRequired }
        assertTrue(vm.selectPlan("raw_premium_v1"))
        advanceDurableUntil { vm.uiState.value.scanRecordName != null }
        val scan = assertNotNull(vm.uiState.value.scanRecordName)
        assertFalse(vm.uiState.value.captureBackendReady, "An imported photo does not require a camera")
        val file = File(captures, "slot_selected_front.jpg").apply { writeBytes(byteArrayOf(1, 2, 3)) }
        assertTrue(vm.finishStockCapture(scan, "front_flat", StillCaptureResult.Success(file, isSuppliedPhoto = true)))
        advanceDurableUntil { vm.uiState.value.filesBySlot["front_flat"] == file.canonicalPath }
        assertTrue(eventStore.pending(scan).none { it.eventType == AcquisitionEventType.SHUTTER_COMPLETED })
        assertTrue(vm.acceptSelected(com.comicgrader.app.telemetry.ReviewOutcome.ACCEPTED_COMPLETE))
        advanceDurableUntil { vm.uiState.value.selectedSlotId == "back_flat" }
        assertEquals(SlotCaptureState.Accepted, vm.uiState.value.slots.first().capture)
        assertTrue(file.exists())
        captures.deleteRecursively(); ledger.deleteRecursively()
    }

    @Test
    fun cancelledStockReturnRearmsTheSlotWithoutBindingAnImage() {
        val captures = tempDir(); val ledger = tempDir()
        val vm = CaptureViewModel(ScanSessionRepository(), configRepo(),
            injectedCapturerParam = FakeStillCapturer(), injectedOutputDir = captures,
            preSubmissionStore = PreSubmissionScanStore.fromDirectory(captures, ledger), ledgerIoDispatcher = dispatcher)
        advanceDurableUntil { vm.uiState.value.planSelectionRequired }
        vm.selectPlan("raw_premium_v1")
        advanceDurableUntil { vm.uiState.value.scanRecordName != null }
        val scan = assertNotNull(vm.uiState.value.scanRecordName)
        assertTrue(vm.holdStockCapture(scan, "front_flat"))
        assertFalse(vm.uiState.value.shutterEnabled)
        assertTrue(vm.finishStockCapture(scan, "front_flat", StillCaptureResult.Failure("cancelled")))
        assertTrue(vm.uiState.value.shutterEnabled); assertTrue(vm.uiState.value.filesBySlot.isEmpty())
        captures.deleteRecursively(); ledger.deleteRecursively()
    }

    /**
     * Durable capture deliberately hashes on Dispatchers.IO. Give its tiny
     * synthetic-file job a chance to return to the controlled Main scheduler
     * without putting production behavior behind a test-only dispatcher.
     */
    private fun advanceDurableUntil(predicate: () -> Boolean) {
        repeat(200) {
            dispatcher.scheduler.advanceUntilIdle()
            if (predicate()) return
            Thread.yield()
        }
        dispatcher.scheduler.advanceUntilIdle()
        assertTrue(predicate(), "durable capture work did not return from IO")
    }

    /** Ready hold complete so the shutter is enabled. */
    private fun holdReady(vm: CaptureViewModel) {
        val quad = com.comicgrader.app.detection.SyntheticQuads.flat(400.0, 560.0)
        repeat(15) {
            vm.onFrame(quad, 16.0)
            dispatcher.scheduler.runCurrent()
        }
    }

    @Test
    fun successBindsFileToSlotThenMarksSessionCaptured() {
        val capturer = FakeStillCapturer()
        val dir = tempDir()
        val vm = CaptureViewModel(
            ScanSessionRepository(),
            configRepo(),
            injectedCapturerParam = capturer,
            injectedOutputDir = dir,
        )
        dispatcher.scheduler.advanceUntilIdle()
        assertTrue(vm.selectPlan("raw_premium_v1"))
        vm.selectSlot("front_flat")
        holdReady(vm)

        assertTrue(vm.captureSelected())
        // While the still is in flight nothing is bound and nothing captured.
        assertTrue(vm.uiState.value.captureInFlight)
        assertTrue(vm.uiState.value.filesBySlot.isEmpty())
        assertEquals(
            SlotCaptureState.Empty,
            vm.uiState.value.slots.single { it.slot.id == "front_flat" }.capture,
        )

        val target = assertNotNull(capturer.lastTargetFile)
        // Simulate the camera writing the JPEG.
        target.writeBytes(byteArrayOf(1, 2, 3))
        capturer.deliver(StillCaptureResult.Success(target))

        // File bound to the slot, session marked Captured, no error.
        val path = assertNotNull(vm.uiState.value.filesBySlot["front_flat"])
        assertEquals(target.absolutePath, path)
        assertTrue(target.exists())
        assertEquals(
            SlotCaptureState.Captured,
            vm.uiState.value.slots.single { it.slot.id == "front_flat" }.capture,
        )
        assertFalse(vm.uiState.value.captureInFlight)
        assertNull(vm.uiState.value.captureError)
        dir.deleteRecursively()
    }

    @Test
    fun durableLedgerRestoresCapturedReviewWithExactIdentityPathAndChangedEvidenceBlocks() {
        val captures = tempDir()
        val ledger = tempDir()
        val store = PreSubmissionScanStore.fromDirectory(captures, ledger)
        val capturer = FakeStillCapturer()
        val first = CaptureViewModel(
            ScanSessionRepository(),
            configRepo(),
            injectedCapturerParam = capturer,
            injectedOutputDir = captures,
            preSubmissionStore = store,
            ledgerIoDispatcher = dispatcher,
        )
        advanceDurableUntil { first.uiState.value.planSelectionRequired }
        assertTrue(first.selectPlan("raw_premium_v1"))
        advanceDurableUntil { first.uiState.value.scanRecordName != null || first.uiState.value.recoveryBlocked }
        val scanId = assertNotNull(first.uiState.value.scanRecordName)
        assertTrue(first.captureSelected())
        val file = assertNotNull(capturer.lastTargetFile)
        file.writeBytes(byteArrayOf(0xff.toByte(), 0xd8.toByte(), 3, 4, 5))
        capturer.deliver(StillCaptureResult.Success(file))
        advanceDurableUntil {
            first.uiState.value.slots.single { it.slot.id == "front_flat" }.capture == SlotCaptureState.Captured
        }
        assertEquals(file.canonicalPath, first.uiState.value.filesBySlot["front_flat"])

        // A fresh repository/ViewModel simulates activity recreation or a
        // process restart. The stored review is the exact owned file, not a
        // new capture or a configuration-selected replacement plan.
        val recreated = CaptureViewModel(
            ScanSessionRepository(),
            configRepo(),
            injectedCapturerParam = FakeStillCapturer(),
            injectedOutputDir = captures,
            preSubmissionStore = PreSubmissionScanStore.fromDirectory(captures, ledger),
            ledgerIoDispatcher = dispatcher,
        )
        advanceDurableUntil { recreated.uiState.value.scanRecordName != null || recreated.uiState.value.recoveryBlocked }
        assertEquals(scanId, recreated.uiState.value.scanRecordName)
        assertEquals(file.canonicalPath, recreated.uiState.value.filesBySlot["front_flat"])
        assertEquals("front_flat", recreated.uiState.value.selectedSlotId)
        assertEquals(
            SlotCaptureState.Captured,
            recreated.uiState.value.slots.single { it.slot.id == "front_flat" }.capture,
        )

        // Changed evidence is an explicit recovery stop and must leave the
        // native original in place for saved-submission recovery.
        file.writeBytes(byteArrayOf(0xff.toByte(), 0xd8.toByte(), 9, 9, 9, 9))
        val blocked = CaptureViewModel(
            ScanSessionRepository(),
            configRepo(),
            injectedCapturerParam = FakeStillCapturer(),
            injectedOutputDir = captures,
            preSubmissionStore = PreSubmissionScanStore.fromDirectory(captures, ledger),
            ledgerIoDispatcher = dispatcher,
        )
        advanceDurableUntil { blocked.uiState.value.recoveryBlocked }
        assertTrue(blocked.uiState.value.captureError is CaptureError.RecoveryBlocked)
        val recoveryError = blocked.uiState.value.captureError
        val camera = FakeStillCapturer()
        blocked.attachStillCapture(camera, captures)
        assertEquals(recoveryError, blocked.uiState.value.captureError,
            "camera binding must not hide the reason recovery is blocked")
        assertTrue(blocked.uiState.value.recoveryBlocked)
        assertFalse(blocked.uiState.value.shutterEnabled)
        blocked.detachStillCapture(camera)
        blocked.attachStillCapture(camera, captures)
        assertEquals(recoveryError, blocked.uiState.value.captureError)
        assertTrue(file.isFile, "recovery never deletes changed evidence")
        captures.deleteRecursively()
        ledger.deleteRecursively()
    }

    @Test
    fun rejectedSessionStartTerminalizesThePreMintedLedger() {
        val captures = tempDir()
        val ledger = tempDir()
        val store = PreSubmissionScanStore.fromDirectory(captures, ledger)
        val repository = ScanSessionRepository()
        val vm = CaptureViewModel(
            repository,
            configRepo(),
            injectedCapturerParam = FakeStillCapturer(),
            injectedOutputDir = captures,
            preSubmissionStore = store,
            ledgerIoDispatcher = dispatcher,
        )
        advanceDurableUntil { vm.uiState.value.planSelectionRequired }
        // Simulate the narrow race between plan presentation and user tap.
        assertTrue(repository.start(fixturePlan()) is com.comicgrader.app.session.TransitionResult.Transitioned)
        assertTrue(vm.selectPlan("raw_premium_v1"))
        advanceDurableUntil { !vm.uiState.value.captureInFlight }
        assertTrue(vm.uiState.value.planSelectionRequired)
        assertEquals(PreSubmissionScanStore.RestoreResult.None, store.restoreEditable())
        assertNotNull(store.start(fixturePlan(), "front_flat"))
        captures.deleteRecursively()
        ledger.deleteRecursively()
    }

    @Test
    fun viewModelOwnedSubmissionSnapshotUsesRetainedSessionIdentityAndExactPaths() {
        val captures = tempDir()
        val ledger = tempDir()
        val eventStore = AcquisitionEventStore.fromFile(File(ledger, "acquisition.json"))
        val preSubmissionStore = PreSubmissionScanStore.fromDirectory(captures, ledger)
        val telemetry = AcquisitionTelemetryRecorder(preSubmissionStore, eventStore)
        var elapsedMs = 0L
        val capturer = FakeStillCapturer()
        val vm = CaptureViewModel(
            ScanSessionRepository(),
            configRepo(),
            injectedCapturerParam = capturer,
            injectedOutputDir = captures,
            preSubmissionStore = preSubmissionStore,
            acquisitionTelemetry = telemetry,
            ledgerIoDispatcher = dispatcher,
            monotonicClockMillis = { elapsedMs },
        )
        advanceDurableUntil { vm.uiState.value.planSelectionRequired }
        assertTrue(vm.selectPlan("raw_premium_v1"))
        advanceDurableUntil { vm.uiState.value.scanRecordName != null || vm.uiState.value.recoveryBlocked }
        val scanId = assertNotNull(vm.uiState.value.scanRecordName)

        elapsedMs = 65_000L
        assertTrue(vm.captureSelected())
        val front = assertNotNull(capturer.lastTargetFile).apply { writeBytes(byteArrayOf(0xff.toByte(), 0xd8.toByte(), 1)) }
        capturer.deliver(StillCaptureResult.Success(front))
        advanceDurableUntil { vm.uiState.value.slots.first { it.slot.id == "front_flat" }.capture == SlotCaptureState.Captured }
        assertTrue(vm.acceptSelected())
        assertFalse(vm.acceptSelected(), "accept is single-flight while its durable checkpoint is pending")
        advanceDurableUntil { vm.uiState.value.slots.first { it.slot.id == "front_flat" }.capture == SlotCaptureState.Accepted }

        assertEquals("back_flat", vm.uiState.value.selectedSlotId)
        elapsedMs = 70_000L
        assertTrue(vm.captureSelected())
        val back = assertNotNull(capturer.lastTargetFile).apply { writeBytes(byteArrayOf(0xff.toByte(), 0xd8.toByte(), 2)) }
        capturer.deliver(StillCaptureResult.Success(back))
        advanceDurableUntil { vm.uiState.value.slots.first { it.slot.id == "back_flat" }.capture == SlotCaptureState.Captured }
        assertTrue(vm.acceptSelected())
        advanceDurableUntil { vm.uiState.value.readyToSubmit }

        val snapshot = assertNotNull(vm.submissionSnapshot())
        assertEquals(scanId, snapshot.recordName)
        assertEquals(scanId, snapshot.comicId)
        assertEquals(setOf("front_flat", "back_flat"), snapshot.acceptedSlotIds.toSet())
        assertEquals(front.canonicalPath, snapshot.filesBySlot["front_flat"])
        assertEquals(back.canonicalPath, snapshot.filesBySlot["back_flat"])
        val shutterEvents = eventStore.pending(scanId)
            .filter { it.eventType == AcquisitionEventType.SHUTTER_COMPLETED }
        assertEquals(TimeInSlotBucket.GE_60S, shutterEvents.first { it.slot?.name == "FRONT_FLAT" }.facts.timeInSlot)
        assertEquals(TimeInSlotBucket.LT_10S, shutterEvents.first { it.slot?.name == "BACK_FLAT" }.facts.timeInSlot)
        captures.deleteRecursively()
        ledger.deleteRecursively()
    }

    @Test
    fun durableRejectIsSingleFlightWhileItsDeletionReceiptIsPending() {
        val captures = tempDir()
        val ledger = tempDir()
        val eventStore = AcquisitionEventStore.fromFile(File(ledger, "acquisition.json"))
        val preSubmissionStore = PreSubmissionScanStore.fromDirectory(captures, ledger)
        val telemetry = AcquisitionTelemetryRecorder(preSubmissionStore, eventStore)
        var elapsedMs = 0L
        val capturer = FakeStillCapturer()
        val vm = CaptureViewModel(
            ScanSessionRepository(), configRepo(),
            injectedCapturerParam = capturer,
            injectedOutputDir = captures,
            preSubmissionStore = preSubmissionStore,
            acquisitionTelemetry = telemetry,
            ledgerIoDispatcher = dispatcher,
            monotonicClockMillis = { elapsedMs },
        )
        advanceDurableUntil { vm.uiState.value.planSelectionRequired }
        assertTrue(vm.selectPlan("raw_premium_v1"))
        advanceDurableUntil { vm.uiState.value.scanRecordName != null }
        val scanId = assertNotNull(vm.uiState.value.scanRecordName)
        elapsedMs = 65_000L
        assertTrue(vm.captureSelected())
        val file = assertNotNull(capturer.lastTargetFile).apply { writeBytes(byteArrayOf(0xff.toByte(), 0xd8.toByte(), 7)) }
        capturer.deliver(StillCaptureResult.Success(file))
        advanceDurableUntil { vm.uiState.value.slots.first { it.slot.id == "front_flat" }.capture == SlotCaptureState.Captured }

        assertTrue(vm.rejectSelected())
        assertFalse(vm.rejectSelected(), "reject is single-flight while delete/final checkpoint is pending")
        advanceDurableUntil { vm.uiState.value.slots.first { it.slot.id == "front_flat" }.capture == SlotCaptureState.Empty }
        assertFalse(file.exists())
        elapsedMs = 70_000L
        assertTrue(vm.captureSelected())
        val retry = assertNotNull(capturer.lastTargetFile).apply {
            writeBytes(byteArrayOf(0xff.toByte(), 0xd8.toByte(), 8))
        }
        capturer.deliver(StillCaptureResult.Success(retry))
        advanceDurableUntil { vm.uiState.value.slots.first { it.slot.id == "front_flat" }.capture == SlotCaptureState.Captured }
        val shutterEvents = eventStore.pending(scanId)
            .filter { it.eventType == AcquisitionEventType.SHUTTER_COMPLETED }
        assertEquals(TimeInSlotBucket.GE_60S, shutterEvents.first().facts.timeInSlot)
        assertEquals(TimeInSlotBucket.LT_10S, shutterEvents.last().facts.timeInSlot)
        captures.deleteRecursively()
        ledger.deleteRecursively()
    }

    @Test
    fun stillFailureLeavesStateCleanAndShowsTypedError() {
        val capturer = FakeStillCapturer()
        val dir = tempDir()
        val vm = CaptureViewModel(
            ScanSessionRepository(),
            configRepo(),
            injectedCapturerParam = capturer,
            injectedOutputDir = dir,
        )
        dispatcher.scheduler.advanceUntilIdle()
        assertTrue(vm.selectPlan("raw_premium_v1"))
        vm.selectSlot("front_flat")
        holdReady(vm)

        assertTrue(vm.captureSelected())
        capturer.deliver(StillCaptureResult.Failure("sensor busy"))

        val state = vm.uiState.value
        assertTrue(state.captureError is CaptureError.StillFailed)
        assertEquals("sensor busy", (state.captureError as CaptureError.StillFailed).message)
        assertTrue(state.filesBySlot.isEmpty())
        assertEquals(
            SlotCaptureState.Empty,
            state.slots.single { it.slot.id == "front_flat" }.capture,
        )
        // Retry: shutter usable again and a new press re-arms the capturer.
        assertFalse(state.captureInFlight)
        assertTrue(state.shutterEnabled)
        assertTrue(vm.captureSelected())
        assertNotNull(capturer.lastTargetFile)
        dir.deleteRecursively()
    }

    @Test
    fun sessionRejectionAfterSuccessfulStillRollsBackTheFileBinding() {
        val capturer = FakeStillCapturer()
        val dir = tempDir()
        val vm = CaptureViewModel(
            ScanSessionRepository(),
            configRepo(),
            injectedCapturerParam = capturer,
            injectedOutputDir = dir,
        )
        dispatcher.scheduler.advanceUntilIdle()
        assertTrue(vm.selectPlan("raw_premium_v1"))
        vm.selectSlot("front_flat")
        holdReady(vm)
        assertTrue(vm.captureSelected())
        val target = assertNotNull(capturer.lastTargetFile)
        target.writeBytes(byteArrayOf(9))
        // The session can disappear while CameraX is still writing. The
        // successful callback must then roll back the now-unbindable file.
        vm.reset()
        dispatcher.scheduler.advanceUntilIdle()
        capturer.deliver(StillCaptureResult.Success(target))

        val state = vm.uiState.value
        assertTrue(state.captureError is CaptureError.SessionRejected)
        assertTrue(state.filesBySlot.isEmpty(), "binding rolled back")
        assertFalse(target.exists(), "orphan still deleted")
        assertFalse(state.captureInFlight)
        dir.deleteRecursively()
    }

    @Test
    fun capabilityDetectionFlowsIntoUiState() {
        val vm = CaptureViewModel(ScanSessionRepository(), configRepo())
        dispatcher.scheduler.advanceUntilIdle()
        assertNull(vm.uiState.value.cameraFeatures)

        vm.onCameraFeatures(
            CameraFeatureSupport(manualExposureAvailable = false, focusLockAvailable = true),
        )
        val support = assertNotNull(vm.uiState.value.cameraFeatures)
        assertFalse(support.manualExposureAvailable)
        assertTrue(support.focusLockAvailable)

        vm.onCameraFeatures(null)
        assertNull(vm.uiState.value.cameraFeatures)
    }

    @Test
    fun shutterIsLockedWhileACaptureIsInFlight() {
        val capturer = FakeStillCapturer()
        val vm = CaptureViewModel(
            ScanSessionRepository(),
            configRepo(),
            injectedCapturerParam = capturer,
            injectedOutputDir = tempDir(),
        )
        dispatcher.scheduler.advanceUntilIdle()
        assertTrue(vm.selectPlan("raw_premium_v1"))
        vm.selectSlot("front_flat")
        holdReady(vm)

        assertTrue(vm.captureSelected())
        assertFalse(vm.uiState.value.shutterEnabled, "no re-entry mid-capture")
        assertFalse(vm.captureSelected(), "second press ignored")
        capturer.deliver(StillCaptureResult.Success(capturer.lastTargetFile!!))
        dispatcher.scheduler.advanceUntilIdle()
        // A completed capture enters review; a second still cannot replace it
        // until the user explicitly rejects the captured file.
        assertFalse(vm.uiState.value.shutterEnabled, "review blocks replacement capture")
    }

    @Test
    fun readyHoldDoesNotInvokeCapturerWithoutManualPress() {
        val capturer = FakeStillCapturer()
        val vm = CaptureViewModel(
            ScanSessionRepository(),
            configRepo(),
            injectedCapturerParam = capturer,
            injectedOutputDir = tempDir(),
        )
        dispatcher.scheduler.advanceUntilIdle()
        assertTrue(vm.selectPlan("raw_premium_v1"))
        vm.selectSlot("front_flat")

        holdReady(vm)
        assertEquals(0, capturer.captureCount)
        assertEquals(
            SlotCaptureState.Empty,
            vm.uiState.value.slots.single { it.slot.id == "front_flat" }.capture,
        )
    }

    @Test
    fun rejectDeletesBoundStillAndRearmsManualCaptureForSameSlot() {
        val capturer = FakeStillCapturer()
        val dir = tempDir()
        val vm = CaptureViewModel(
            ScanSessionRepository(),
            configRepo(),
            injectedCapturerParam = capturer,
            injectedOutputDir = dir,
        )
        dispatcher.scheduler.advanceUntilIdle()
        assertTrue(vm.selectPlan("raw_premium_v1"))
        vm.selectSlot("front_flat")

        assertTrue(vm.captureSelected())
        val first = assertNotNull(capturer.lastTargetFile)
        first.writeBytes(byteArrayOf(1, 2, 3))
        capturer.deliver(StillCaptureResult.Success(first))
        assertTrue(first.exists())

        assertTrue(vm.rejectSelected())
        assertFalse(first.exists(), "rejected JPEG is deleted")
        assertTrue(vm.uiState.value.filesBySlot.isEmpty())
        assertEquals("front_flat", vm.uiState.value.selectedSlotId)
        assertEquals(
            SlotCaptureState.Empty,
            vm.uiState.value.slots.single { it.slot.id == "front_flat" }.capture,
        )

        assertTrue(vm.captureSelected())
        assertEquals(2, capturer.captureCount, "same slot can be captured again after rejection")
        dir.deleteRecursively()
    }

    @Test
    fun rejectDeletesOnlyPendingStillAndPreservesAcceptedNeighbor() {
        val capturer = FakeStillCapturer()
        val dir = tempDir()
        val vm = CaptureViewModel(
            ScanSessionRepository(),
            configRepo(),
            injectedCapturerParam = capturer,
            injectedOutputDir = dir,
        )
        dispatcher.scheduler.advanceUntilIdle()
        assertTrue(vm.selectPlan("raw_premium_v1"))

        vm.selectSlot("front_flat")
        assertTrue(vm.captureSelected())
        val acceptedFile = assertNotNull(capturer.lastTargetFile)
        acceptedFile.writeBytes(byteArrayOf(1, 2, 3))
        capturer.deliver(StillCaptureResult.Success(acceptedFile))
        assertTrue(vm.acceptSelected())
        assertEquals(SlotCaptureState.Accepted, vm.uiState.value.slots.first { it.slot.id == "front_flat" }.capture)

        assertEquals("back_flat", vm.uiState.value.selectedSlotId)
        assertTrue(vm.captureSelected())
        val rejectedFile = assertNotNull(capturer.lastTargetFile)
        rejectedFile.writeBytes(byteArrayOf(4, 5, 6))
        capturer.deliver(StillCaptureResult.Success(rejectedFile))
        assertTrue(vm.rejectSelected())

        val state = vm.uiState.value
        assertFalse(rejectedFile.exists(), "rejected JPEG is deleted")
        assertEquals(acceptedFile.absolutePath, state.filesBySlot["front_flat"])
        assertTrue(acceptedFile.exists(), "accepted neighbor remains on disk")
        assertEquals(SlotCaptureState.Accepted, state.slots.first { it.slot.id == "front_flat" }.capture)
        assertEquals(SlotCaptureState.Empty, state.slots.first { it.slot.id == "back_flat" }.capture)
        assertFalse(state.filesBySlot.containsKey("back_flat"), "rejected binding is removed")
        assertEquals("back_flat", state.selectedSlotId)
        dir.deleteRecursively()
    }

    @Test
    fun captureWithoutAttachedBackendLeavesSessionAndFilesUntouched() {
        val vm = CaptureViewModel(ScanSessionRepository(), configRepo())
        dispatcher.scheduler.advanceUntilIdle()
        assertTrue(vm.selectPlan("raw_premium_v1"))
        vm.selectSlot("front_flat")
        holdReady(vm)
        assertFalse(vm.uiState.value.captureBackendReady)
        assertFalse(vm.uiState.value.shutterEnabled)
        assertFalse(vm.captureSelected())
        assertEquals(
            SlotCaptureState.Empty,
            vm.uiState.value.slots.single { it.slot.id == "front_flat" }.capture,
        )
        assertTrue(vm.uiState.value.filesBySlot.isEmpty())
    }

    @Test
    fun detachClosesShutterUntilANewBackendIsAttached() {
        val first = FakeStillCapturer()
        val second = FakeStillCapturer()
        val dir = tempDir()
        val vm = CaptureViewModel(ScanSessionRepository(), configRepo())
        dispatcher.scheduler.advanceUntilIdle()
        assertTrue(vm.selectPlan("raw_premium_v1"))

        vm.attachStillCapture(first, dir)
        assertTrue(vm.uiState.value.shutterEnabled)
        vm.detachStillCapture(first)
        assertFalse(vm.uiState.value.captureBackendReady)
        assertFalse(vm.uiState.value.shutterEnabled)
        assertFalse(vm.captureSelected())

        vm.attachStillCapture(second, dir)
        vm.detachStillCapture(first)
        assertTrue(vm.uiState.value.captureBackendReady)
        assertTrue(vm.uiState.value.shutterEnabled)
        dir.deleteRecursively()
    }

    @Test
    fun slotSelectionIsLockedDuringCaptureAndPendingReview() {
        val capturer = FakeStillCapturer()
        val dir = tempDir()
        val vm = CaptureViewModel(
            ScanSessionRepository(),
            configRepo(),
            injectedCapturerParam = capturer,
            injectedOutputDir = dir,
        )
        dispatcher.scheduler.advanceUntilIdle()
        assertTrue(vm.selectPlan("raw_premium_v1"))
        vm.selectSlot("front_flat")

        assertTrue(vm.captureSelected())
        vm.selectSlot("back_flat")
        assertEquals("front_flat", vm.uiState.value.selectedSlotId)

        val target = assertNotNull(capturer.lastTargetFile)
        target.writeBytes(byteArrayOf(1, 2, 3))
        capturer.deliver(StillCaptureResult.Success(target))
        vm.selectSlot("back_flat")
        assertEquals("front_flat", vm.uiState.value.selectedSlotId)
        assertEquals(
            SlotCaptureState.Captured,
            vm.uiState.value.slots.single { it.slot.id == "front_flat" }.capture,
        )
        dir.deleteRecursively()
    }
}
