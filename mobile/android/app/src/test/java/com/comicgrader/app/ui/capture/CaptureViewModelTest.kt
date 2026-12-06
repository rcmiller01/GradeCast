package com.comicgrader.app.ui.capture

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
import com.comicgrader.app.session.SlotCaptureState
import com.comicgrader.app.upload.PresignRequest
import com.comicgrader.app.upload.PresignResponse
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.delay
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.setMain
import java.io.File
import kotlin.test.AfterTest
import kotlin.test.BeforeTest
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertIs
import kotlin.test.assertNull
import kotlin.test.assertTrue

@OptIn(ExperimentalCoroutinesApi::class)
class CaptureViewModelTest {

    private val dispatcher = StandardTestDispatcher()
    private lateinit var captureDir: File

    private class ImmediateStillCapturer : StillCapturer {
        override fun captureToFile(targetFile: File, onResult: (StillCaptureResult) -> Unit) {
            targetFile.parentFile?.mkdirs()
            targetFile.writeBytes(byteArrayOf(1, 2, 3))
            onResult(StillCaptureResult.Success(targetFile))
        }
    }

    @BeforeTest
    fun setUp() {
        Dispatchers.setMain(dispatcher)
        captureDir = kotlin.io.path.createTempDirectory("capture_vm").toFile()
    }

    @AfterTest
    fun tearDown() {
        captureDir.deleteRecursively()
        Dispatchers.resetMain()
    }

    // Fixture plan mirroring raw_premium_v1's shape. Server-driven in prod;
    // a fixture here is the unit-scope stand-in.
    private fun fixturePlan(): SlotPlan = SlotPlan(
        name = "raw_premium_v1",
        version = 1,
        deprecated = false,
        captureApiEnabled = true,
        slots = listOf(
            slot("front_flat", 1),
            slot("front_angled", 2),
            slot("back_flat", 3),
        ),
    )

    private fun slot(id: String, order: Int, archetype: String = "flat") = SlotPlanSlot(
        id = id,
        archetype = archetype,
        order = order,
        requiredForCapture = true,
        requiredForFinalization = true,
        guideTextKey = null,
        guide = SlotGuide(key = id, title = id, body = "guide for $id"),
    )

    private fun configRepo(
        plan: SlotPlan?,
        initialRefresh: Boolean = plan != null,
        beforePlans: suspend () -> Unit = {},
        beforeThresholds: suspend () -> Unit = {},
    ): ConfigRepository {
        val api = object : ComicGraderApi {
            // Work order A: the interface gained the canonical multipart
            // upload endpoint; this fake never uploads.
            override suspend fun uploadPipelineView(
                parts: List<okhttp3.MultipartBody.Part>,
            ): com.comicgrader.app.upload.ViewUploadStatus =
                throw IllegalStateException("not used")

            override suspend fun slotPlans(): SlotPlansResponse {
                beforePlans()
                return plan?.let { SlotPlansResponse(listOf(it)) }
                    ?: throw IllegalStateException("not fetched")
            }

            override suspend fun qualityThresholds(): QualityThresholdsResponse {
                beforeThresholds()
                return QualityThresholdsResponse(
                policyVersion = "test",
                enabled = false,
                dryRun = true,
                severityVerdicts = emptyMap(),
                analysisFailureVerdict = "reject",
                thresholds = emptyMap(),
                viewArchetypes = emptyMap(),
                )
            }

            override suspend fun guideStrings() = GuideStringsCatalog("v1", emptyMap())

            override suspend fun presignUploads(
                @Suppress("UNUSED_PARAMETER") body: PresignRequest,
            ): PresignResponse = throw UnsupportedOperationException()

            override suspend fun submitGrade(
                @Suppress("UNUSED_PARAMETER") comicId: String,
                @Suppress("UNUSED_PARAMETER") idempotencyKey: String,
            ): com.comicgrader.app.jobs.PremiumJobStatus =
                throw UnsupportedOperationException()

            override suspend fun jobStatus(
                @Suppress("UNUSED_PARAMETER") jobId: String,
            ): com.comicgrader.app.jobs.PremiumJobStatus =
                throw UnsupportedOperationException()
        }
        return ConfigRepository(api).also { repo ->
            if (initialRefresh) runBlocking { repo.refresh() }
        }
    }

    @Test
    fun configErrorRetriesOnceThenOffersServedPlansWithoutStartingAScan() {
        var fail = true
        var calls = 0
        val config = configRepo(fixturePlan(), initialRefresh = false, beforePlans = {
            calls++
            if (fail) throw java.io.IOException("Connection reset")
            delay(100)
        })
        val sessions = ScanSessionRepository()
        val vm = CaptureViewModel(
            sessions,
            config,
            injectedCapturerParam = ImmediateStillCapturer(),
            injectedOutputDir = captureDir,
        )
        dispatcher.scheduler.runCurrent()
        assertEquals(CaptureConfigStatus.Loading, vm.uiState.value.configStatus)
        runBlocking { config.refresh() }
        dispatcher.scheduler.runCurrent()
        assertEquals(CaptureConfigStatus.Error, vm.uiState.value.configStatus)
        assertFalse(vm.uiState.value.shutterEnabled)
        assertFalse(vm.selectPlan(fixturePlan().name))
        fail = false
        vm.retryConfig()
        vm.retryConfig()
        dispatcher.scheduler.runCurrent()
        assertEquals(CaptureConfigStatus.Loading, vm.uiState.value.configStatus)
        dispatcher.scheduler.advanceUntilIdle()
        assertEquals(2, calls, "one failed fetch plus a single retry")
        assertEquals(CaptureConfigStatus.Ready, vm.uiState.value.configStatus)
        assertTrue(vm.uiState.value.planSelectionRequired)
        assertFalse(vm.uiState.value.sessionActive)
        assertTrue(vm.uiState.value.filesBySlot.isEmpty())
        assertIs<com.comicgrader.app.session.ScanSessionState.Idle>(sessions.state.value)
        assertEquals(listOf(fixturePlan().name), vm.uiState.value.selectablePlans.map { it.name })
    }

    @Test
    fun failedThresholdRefreshAndRetryPreserveAcceptedSlotsAndSelection() {
        var fail = false
        val config = configRepo(fixturePlan(), beforeThresholds = {
            if (fail) throw java.io.IOException("Connection reset")
        })
        val sessions = ScanSessionRepository()
        val vm = CaptureViewModel(
            sessions,
            config,
            injectedCapturerParam = ImmediateStillCapturer(),
            injectedOutputDir = captureDir,
        )
        dispatcher.scheduler.advanceUntilIdle()
        assertTrue(vm.selectPlan(fixturePlan().name))
        holdReady(vm)
        assertTrue(vm.captureSelected())
        assertTrue(vm.acceptSelected())
        val before = vm.uiState.value
        fail = true
        runBlocking { config.refresh() }
        dispatcher.scheduler.advanceUntilIdle()
        assertEquals(CaptureConfigStatus.Error, vm.uiState.value.configStatus)
        assertFalse(vm.uiState.value.shutterEnabled)
        assertFalse(vm.captureSelected())
        fail = false
        vm.retryConfig()
        dispatcher.scheduler.advanceUntilIdle()
        val after = vm.uiState.value
        assertEquals(CaptureConfigStatus.Ready, after.configStatus)
        assertEquals(before.slots, after.slots)
        assertEquals(before.selectedSlotId, after.selectedSlotId)
        assertEquals(before.acceptedSlotIds, after.acceptedSlotIds)
        assertEquals(before.filesBySlot, after.filesBySlot)
        assertEquals(before.effectivePlanName, after.effectivePlanName)
        assertFalse(after.planSelectionRequired)
    }

    private fun viewModelWith(plan: SlotPlan = fixturePlan()): CaptureViewModel {
        val vm = CaptureViewModel(
            ScanSessionRepository(),
            configRepo(plan),
            injectedCapturerParam = ImmediateStillCapturer(),
            injectedOutputDir = captureDir,
        )
        dispatcher.scheduler.advanceUntilIdle()
        // WO-H P1-4: capture no longer auto-starts a guessed plan; the test
        // exercises the production selection path explicitly.
        assertTrue(vm.planSelectionRequiredOrFail(plan.name))
        return vm
    }

    /** WO-H P1-4 helper: selects [planName] from the held served plans. */
    private fun CaptureViewModel.planSelectionRequiredOrFail(expectedName: String): Boolean {
        val state = uiState.value
        check(state.planSelectionRequired) { "capture must be held for explicit plan selection" }
        check(state.selectablePlans.any { it.name == expectedName }) {
            "served plan $expectedName must be offered"
        }
        return selectPlan(expectedName)
    }

    /** Feeds enough good square-on frames to complete the Ready hold. */
    private fun holdReady(vm: CaptureViewModel) {
        val quad = com.comicgrader.app.detection.SyntheticQuads.flat(400.0, 560.0)
        repeat(15) {
            vm.onFrame(quad, 16.0)
            dispatcher.scheduler.runCurrent()
        }
    }

    @Test
    fun tabsAreDrivenByOrderedSlotsOfTheDeclaredPlan() {
        val vm = viewModelWith()
        assertEquals(
            listOf("front_flat", "front_angled", "back_flat"),
            vm.uiState.value.slots.map { it.slot.id },
        )
    }

    @Test
    fun shutterEnabledForOpenSlotBeforeReadyHoldsOnRealFrames() {
        // No config fetched yet: still Idle, shutter disabled.
        val idleVm = CaptureViewModel(ScanSessionRepository(), configRepo(null))
        dispatcher.scheduler.advanceUntilIdle()
        assertFalse(idleVm.uiState.value.shutterEnabled)
        assertTrue(idleVm.uiState.value.slots.isEmpty())

        // Ticket 07a: once Capturing, Ready comes from the framing pipeline.
        val vm = viewModelWith()
        assertTrue(vm.uiState.value.shutterEnabled, "manual capture does not wait for detector readiness")
        holdReady(vm)
        assertTrue(vm.uiState.value.readyForCapture)
        assertTrue(vm.uiState.value.shutterEnabled)
    }

    @Test
    fun captureBindsToTheSelectedSlotOnly() {
        val vm = viewModelWith()
        vm.selectSlot("back_flat")
        holdReady(vm)
        assertTrue(vm.captureSelected())
        val byId = vm.uiState.value.slots.associateBy { it.slot.id }
        assertEquals(SlotCaptureState.Empty, byId.getValue("front_flat").capture)
        assertEquals(SlotCaptureState.Empty, byId.getValue("front_angled").capture)
        assertEquals(SlotCaptureState.Captured, byId.getValue("back_flat").capture)
    }

    @Test
    fun acceptAdvancesToNextSlotAndAcceptedSlotRejectsRetake() {
        val vm = viewModelWith()
        vm.selectSlot("front_flat")
        holdReady(vm)
        assertTrue(vm.captureSelected())
        assertTrue(vm.acceptSelected())
        assertEquals("front_angled", vm.uiState.value.selectedSlotId)
        assertTrue(vm.uiState.value.shutterEnabled)
        // Accepted slots remain closed when selected again.
        vm.selectSlot("front_flat")
        assertFalse(vm.captureSelected())
    }

    @Test
    fun acceptSkipsOptionalSlotsAndStopsAfterTheRequiredSet() {
        val mixedPlan = fixturePlan().copy(
            slots = listOf(
                slot("front_flat", 1),
                slot("centerfold", 2, "centerfold").copy(
                    requiredForCapture = false,
                    requiredForFinalization = false,
                ),
                slot("back_flat", 3),
            ),
        )
        val vm = viewModelWith(mixedPlan)

        vm.selectSlot("front_flat")
        assertTrue(vm.captureSelected())
        assertTrue(vm.acceptSelected())
        assertEquals("back_flat", vm.uiState.value.selectedSlotId)
        assertEquals(
            SlotCaptureState.Empty,
            vm.uiState.value.slots.single { it.slot.id == "centerfold" }.capture,
        )

        assertTrue(vm.captureSelected())
        assertTrue(vm.acceptSelected())
        assertTrue(vm.uiState.value.readyToSubmit)
        // Completing the required set must not silently enter the optional
        // centerfold slot.
        assertEquals("back_flat", vm.uiState.value.selectedSlotId)
        assertEquals(
            SlotCaptureState.Empty,
            vm.uiState.value.slots.single { it.slot.id == "centerfold" }.capture,
        )
    }

    @Test
    fun guideTextFollowsSelectedSlot() {
        val vm = viewModelWith()
        vm.selectSlot("front_angled")
        assertEquals("guide for front_angled", vm.guideForSelected())
    }

    @Test
    fun guidanceMessageShowsOneCorrectionAtATime() {
        val vm = viewModelWith()
        vm.selectSlot("front_flat")
        // No book in frame: the no_book correction is shown.
        repeat(5) {
            vm.onFrame(null, 16.0)
            dispatcher.scheduler.runCurrent()
        }
        assertEquals(
            com.comicgrader.app.detection.FlatStrategy.CORRECTION_NO_BOOK.message,
            vm.uiState.value.guidanceMessage,
        )
        assertFalse(vm.uiState.value.readyForCapture)
    }

    @Test
    fun analyzerThreadQueuesFrameStateForTheViewModelOwner() {
        val vm = viewModelWith()
        vm.selectSlot("front_flat")

        val analyzer = Thread {
            vm.onFrame(null, 16.0)
        }
        analyzer.start()
        analyzer.join()

        // The CameraX executor may not mutate UI/session state directly.
        assertNull(vm.uiState.value.guidanceMessage)
        dispatcher.scheduler.runCurrent()
        assertEquals(
            com.comicgrader.app.detection.FlatStrategy.CORRECTION_NO_BOOK.message,
            vm.uiState.value.guidanceMessage,
        )
    }

    @Test
    fun capabilityFloorEnablesManualShutterWithoutReady() {
        val vm = viewModelWith()
        vm.selectSlot("front_flat")
        // Simulated throttling: sustained slow frames trip the floor even
        // though every frame carries a perfect quad.
        val quad = com.comicgrader.app.detection.SyntheticQuads.flat(400.0, 560.0)
        repeat(10) {
            vm.onFrame(quad, 120.0)
            dispatcher.scheduler.runCurrent()
        }
        assertTrue(vm.uiState.value.capabilityFloorActive)
        assertFalse(vm.uiState.value.readyForCapture)
        assertTrue(vm.uiState.value.shutterEnabled, "floor means manual shutter only")
    }

    @Test
    fun readyDwellEnablesManualCaptureAndPublishesOverlayFrame() {
        val vm = viewModelWith()
        vm.selectSlot("front_flat")
        val quad = com.comicgrader.app.detection.GuideOverlayGeometry.targetQuad(
            com.comicgrader.app.detection.Archetype.FLAT,
            480.0,
            640.0,
        )

        vm.onFrame(
            quad = quad,
            frameDurationMs = 16.0,
            sourceWidth = 480,
            sourceHeight = 640,
            targetWidth = 480,
            targetHeight = 640,
        )
        dispatcher.scheduler.runCurrent()

        val state = vm.uiState.value
        assertTrue(state.framingHolding)
        assertFalse(state.readyForCapture)
        assertTrue(state.shutterEnabled, "manual shutter enables during the Ready dwell")
        assertEquals(480, state.liveGuideFrame?.sourceWidth)
        assertEquals(640, state.liveGuideFrame?.sourceHeight)
        assertEquals(quad, state.liveGuideFrame?.quad)
    }

    @Test
    fun debugFrameEvidenceCapturesDetectorGeometryAndBlockingCorrection() {
        val evidence = mutableListOf<com.comicgrader.app.detection.CaptureFrameEvidence>()
        val vm = CaptureViewModel(
            ScanSessionRepository(),
            configRepo(fixturePlan()),
            debugFrameEvidenceSink = evidence::add,
        )
        dispatcher.scheduler.advanceUntilIdle()
        assertTrue(vm.planSelectionRequiredOrFail("raw_premium_v1"))
        vm.selectSlot("front_flat")
        val target = com.comicgrader.app.detection.GuideOverlayGeometry.targetQuad(
            com.comicgrader.app.detection.Archetype.FLAT,
            480.0,
            640.0,
        )

        vm.onFrame(
            quad = target,
            frameDurationMs = 17.0,
            sourceWidth = 480,
            sourceHeight = 640,
            targetWidth = 480,
            targetHeight = 640,
            perspectiveReliable = true,
            candidateSource = com.comicgrader.app.detection.LuminanceDetectionSource.GUIDE_EDGES,
            gutterConfidence = 0.75,
        )
        dispatcher.scheduler.runCurrent()

        val frame = evidence.single()
        assertEquals("front_flat", frame.slotId)
        assertEquals(com.comicgrader.app.detection.LuminanceDetectionSource.GUIDE_EDGES, frame.candidateSource)
        assertTrue(frame.targetRegistration?.aligned == true)
        assertEquals(0.0, frame.targetRegistration?.maximumCornerErrorRatio ?: -1.0, 0.001)
        assertEquals(0.0, frame.maximumCornerMotionRatio ?: -1.0, 0.001)
        assertEquals(0.75, frame.gutterConfidence)
        assertNull(frame.correctionId)
        assertTrue(frame.toLogLine().contains("source=GUIDE_EDGES"))
        assertTrue(frame.toLogLine().contains("correction=none"))
    }

    @Test
    fun misalignmentDoesNotBlockManualCapture() {
        val vm = viewModelWith()
        vm.selectSlot("front_flat")
        val laptopInCorner = com.comicgrader.app.detection.SyntheticQuads.flat(
            widthPx = 600.0,
            heightPx = 900.0,
            cx = 900.0,
            cy = 1850.0,
        )

        repeat(6) {
            vm.onFrame(
                quad = laptopInCorner,
                frameDurationMs = 16.0,
                sourceWidth = 1080,
                sourceHeight = 2400,
                targetWidth = 1080,
                targetHeight = 2400,
            )
            dispatcher.scheduler.runCurrent()
        }

        val state = vm.uiState.value
        assertFalse(state.framingHolding)
        assertFalse(state.readyForCapture)
        assertTrue(state.shutterEnabled)
        assertEquals("Line up the cover edges with the guide.", state.guidanceMessage)
        assertTrue(state.filesBySlot.isEmpty())
        assertTrue(vm.captureSelected(), "manual shutter remains available while misaligned")
        assertEquals(
            SlotCaptureState.Captured,
            vm.uiState.value.slots.single { it.slot.id == "front_flat" }.capture,
        )
    }

    @Test
    fun readyHoldNeverTriggersCaptureWithoutManualShutterPress() {
        val vm = viewModelWith()
        vm.selectSlot("front_flat")
        holdReady(vm)
        val byId = vm.uiState.value.slots.associateBy { it.slot.id }
        assertEquals(SlotCaptureState.Empty, byId.getValue("front_flat").capture)
    }

    @Test
    fun componentFallbackKeepsManualCaptureAvailable() {
        val vm = CaptureViewModel(
            ScanSessionRepository(),
            configRepo(fixturePlan()),
            injectedCapturerParam = ImmediateStillCapturer(),
            injectedOutputDir = captureDir,
        )
        dispatcher.scheduler.advanceUntilIdle()
        assertTrue(vm.planSelectionRequiredOrFail("raw_premium_v1"))
        vm.selectSlot("front_flat")
        val rectangle = com.comicgrader.app.detection.SyntheticQuads.flat(400.0, 560.0)

        repeat(30) {
            vm.onFrame(
                quad = rectangle,
                frameDurationMs = 16.0,
                perspectiveReliable = false,
            )
            dispatcher.scheduler.runCurrent()
        }

        val state = vm.uiState.value
        assertFalse(state.readyForCapture)
        assertEquals("Hold steady until all four cover edges are visible.", state.guidanceMessage)
        assertTrue(state.shutterEnabled)
        assertEquals(SlotCaptureState.Empty, state.slots.single { it.slot.id == "front_flat" }.capture)
    }

    @Test
    fun centerfoldUsesServedArchetypeAndRequiresCenteredGutter() {
        val plan = fixturePlan().copy(
            name = "centerfold_test_v1",
            slots = listOf(slot("centerfold", 1, archetype = "centerfold")),
        )
        val vm = viewModelWith(plan)
        val openBook = com.comicgrader.app.detection.SyntheticQuads.flat(560.0, 400.0)

        repeat(5) {
            vm.onFrame(openBook, 16.0, verticalFeatureOffsetRatio = 0.40)
            dispatcher.scheduler.runCurrent()
        }
        assertFalse(vm.uiState.value.readyForCapture)
        assertEquals(
            com.comicgrader.app.detection.CenterfoldStrategy.CORRECTION_MOVE_UP.message,
            vm.uiState.value.guidanceMessage,
        )

        repeat(15) {
            vm.onFrame(openBook, 16.0, verticalFeatureOffsetRatio = 0.02)
            dispatcher.scheduler.runCurrent()
        }
        assertTrue(vm.uiState.value.readyForCapture)
        assertTrue(vm.uiState.value.shutterEnabled)
    }

    // ------------------------------------------------------------------
    // WO-E finding 3: server-driven plan selection
    // ------------------------------------------------------------------

    @Test
    fun planSelectionFailsClosedAndRequiresExplicitServerPlanChoice() {
        // WO-H P1-4: no entitlement-aware default exists on the wire, so the
        // client MUST NOT guess. Even when the backend serves plans
        // alphabetically (audit_single_v1 first), nothing starts until the
        // user picks a served plan explicitly.
        val apiPlans = listOf(
            fixturePlan().copy(name = "audit_single_v1", captureApiEnabled = false),
            fixturePlan().copy(name = "old_v1", deprecated = true),
            fixturePlan().copy(name = "raw_premium_v2"),
            fixturePlan().copy(name = "five_view_acquisition_v1"),
        )
        val fakeApi = object : ComicGraderApi {
            override suspend fun uploadPipelineView(parts: List<okhttp3.MultipartBody.Part>) =
                throw UnsupportedOperationException()
            override suspend fun slotPlans() = SlotPlansResponse(apiPlans)
            override suspend fun qualityThresholds() = QualityThresholdsResponse(
                "t", false, true, emptyMap(), "reject", emptyMap(), emptyMap())
            override suspend fun guideStrings() = GuideStringsCatalog("v1", emptyMap())
            override suspend fun presignUploads(body: PresignRequest) = throw UnsupportedOperationException()
            override suspend fun submitGrade(comicId: String, idempotencyKey: String) = throw UnsupportedOperationException()
            override suspend fun jobStatus(jobId: String) = throw UnsupportedOperationException()
        }
        val multiConfig = ConfigRepository(fakeApi)
        kotlinx.coroutines.runBlocking { multiConfig.refresh() }
        val repo = ScanSessionRepository()
        val multiVm = CaptureViewModel(repo, multiConfig)
        dispatcher.scheduler.advanceUntilIdle()

        // FAIL CLOSED: capture held, no session, deprecated plans not offered,
        // alphabetically-first audit_single_v1 NOT auto-picked.
        assertFalse(multiVm.uiState.value.sessionActive)
        assertTrue(multiVm.uiState.value.planSelectionRequired)
        assertEquals(
            listOf("raw_premium_v2", "five_view_acquisition_v1"),
            multiVm.uiState.value.selectablePlans.map { it.name },
        )
        assertNull(repo.state.value.declaredPlanOrNull)
        assertFalse(multiVm.uiState.value.shutterEnabled)

        // Explicit server-driven choice releases the hold.
        assertTrue(multiVm.selectPlan("five_view_acquisition_v1"))
        dispatcher.scheduler.advanceUntilIdle()
        assertTrue(multiVm.uiState.value.sessionActive)
        assertFalse(multiVm.uiState.value.planSelectionRequired)
        assertEquals("five_view_acquisition_v1", repo.state.value.declaredPlanOrNull?.name)

        // An unknown name is refused and keeps the hold semantics honest.
        val repo2 = ScanSessionRepository()
        val vm2 = CaptureViewModel(repo2, multiConfig)
        dispatcher.scheduler.advanceUntilIdle()
        assertFalse(vm2.selectPlan("not_served"))
        assertTrue(vm2.uiState.value.planSelectionRequired)
    }

    @Test
    fun planSelectionPrefersTheSessionPlanOverConfigCatalogOrder() {
        val repo = ScanSessionRepository()
        assertIs<com.comicgrader.app.session.TransitionResult.Transitioned>(
            repo.start(fixturePlan().copy(name = "session_declared_v1")),
        )
        val vm = CaptureViewModel(repo, configRepo(fixturePlan()))
        dispatcher.scheduler.advanceUntilIdle()
        assertEquals("session_declared_v1", repo.state.value.declaredPlanOrNull?.name)
    }

    @Test
    fun submittedSessionIsConsumedAndSameServedPlanStartsFresh() {
        val vm = viewModelWith()
        fixturePlan().slots.forEach { slot ->
            vm.selectSlot(slot.id)
            holdReady(vm)
            assertTrue(vm.captureSelected())
            assertTrue(vm.acceptSelected())
        }
        assertTrue(vm.uiState.value.readyToSubmit)

        assertTrue(vm.consumeSubmittedSessionAndStartNext())

        val next = vm.uiState.value
        assertTrue(next.sessionActive)
        assertEquals("raw_premium_v1", next.effectivePlanName)
        assertTrue(next.filesBySlot.isEmpty())
        assertTrue(next.acceptedSlotIds.isEmpty())
        assertFalse(next.readyToSubmit)
        assertEquals(
            fixturePlan().slots.map { it.id },
            next.slots.map { it.slot.id },
        )
        assertTrue(next.slots.all { it.capture == SlotCaptureState.Empty })
    }

    @Test
    fun unreadySessionCannotBeConsumedAsSubmitted() {
        val vm = viewModelWith()
        assertFalse(vm.consumeSubmittedSessionAndStartNext())
        assertTrue(vm.uiState.value.sessionActive)
        assertEquals("raw_premium_v1", vm.uiState.value.effectivePlanName)
    }
}
