package com.comicgrader.app.ui.capture

import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import com.comicgrader.app.camera.CameraFeatureSupport
import com.comicgrader.app.camera.StillCaptureResult
import com.comicgrader.app.camera.StillCapturer
import com.comicgrader.app.config.ConfigRepository
import com.comicgrader.app.config.ConfigState
import com.comicgrader.app.detection.Archetype
import com.comicgrader.app.detection.CaptureFrameEvidence
import com.comicgrader.app.detection.FramingEngine
import com.comicgrader.app.detection.FramingSnapshot
import com.comicgrader.app.detection.GuideOverlayGeometry
import com.comicgrader.app.detection.LiveGuideFrame
import com.comicgrader.app.detection.LuminanceDetectionSource
import com.comicgrader.app.detection.QuadTemporalStabilizer
import com.comicgrader.app.session.ScanSessionRepository
import com.comicgrader.app.session.SlotCaptureState
import com.comicgrader.app.session.SlotState
import com.comicgrader.app.session.PreSubmissionScanStore
import com.comicgrader.app.jobs.CaptureFileEvidence
import com.comicgrader.app.jobs.SessionSubmissionSnapshot
import com.comicgrader.app.jobs.sessionSubmissionSnapshot
import com.comicgrader.app.telemetry.AcquisitionEventType
import com.comicgrader.app.telemetry.AcquisitionFacts
import com.comicgrader.app.telemetry.AcquisitionSlot
import com.comicgrader.app.telemetry.AcquisitionTelemetryRecorder
import com.comicgrader.app.telemetry.CorrectionId
import com.comicgrader.app.telemetry.DetectorState
import com.comicgrader.app.telemetry.FrameLatencyBucket
import com.comicgrader.app.telemetry.QualityScoreBucket
import com.comicgrader.app.telemetry.RegistrationBucket
import com.comicgrader.app.telemetry.RetakeReason
import com.comicgrader.app.telemetry.ReviewOutcome
import com.comicgrader.app.telemetry.TimeInSlotBucket
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

// UI state for the capture screen. Derived entirely from the session state
// machine plus the selected tab; no booleans that can disagree with it.
enum class CaptureConfigStatus { Loading, Ready, Error }

data class CaptureUiState(
    val configStatus: CaptureConfigStatus = CaptureConfigStatus.Loading,
    val slots: List<SlotState> = emptyList(),
    val selectedSlotId: String? = null,
    // Real gating since ticket 07a: Ready only while the hold counter has
    // completed N consecutive good frames for the selected slot's archetype.
    val readyForCapture: Boolean = false,
    /** Ready conditions are true but the anti-wobble dwell has not completed. */
    val framingHolding: Boolean = false,
    val sessionActive: Boolean = false,
    /** The single one-at-a-time correction shown by the framing pipeline. */
    val guidanceMessage: String? = null,
    /** Capability floor tripped: reduced guidance, manual shutter only. */
    val capabilityFloorActive: Boolean = false,
    /** Slot id -> absolute path of the captured still on disk (WO-B). */
    val filesBySlot: Map<String, String> = emptyMap(),
    /** True while a takePicture is in flight; the shutter must not re-fire. */
    val captureInFlight: Boolean = false,
    /** True only while a real still-capture backend and writable directory are attached. */
    val captureBackendReady: Boolean = false,
    /** Typed capture failure. Null means no failure is showing. */
    val captureError: CaptureError? = null,
    /**
     * Camera2 feature support detected at bind time (android/CLAUDE.md:
     * feature-detect and degrade). Null until a camera reports.
     */
    val cameraFeatures: CameraFeatureSupport? = null,
    /**
     * WO-G P1-4: false once the analyzer reports it cannot run pixel-level
     * quad detection. Framing guidance is unavailable; the shutter goes
     * manual only (still enabled) and a banner explains why guidance is
     * absent. A designed state, never a silent fallback.
     */
    val detectorAvailable: Boolean = true,
    /**
     * WO-G P1-1 session truth: ids of slots whose capture state is Accepted,
     * taken from the session state machine (never from raw captured-file
     * keys). Empty unless the session tracks accepted slots.
     */
    val acceptedSlotIds: List<String> = emptyList(),
    /** WO-G P1-1: name of the session's effective plan, or null when none. */
    val effectivePlanName: String? = null,
    /** WO-G P1-2: the session state machine reports ReadyToSubmit. */
    val readyToSubmit: Boolean = false,
    // ------------------------------------------------------------------
    // WO-H P1-4: fail-closed plan selection.
    // ------------------------------------------------------------------
    /**
     * The non-deprecated plans the SERVER marked capture-api-enabled, offered
     * for explicit user selection when no entitlement-aware default exists on
     * the wire.
     */
    val selectablePlans: List<com.comicgrader.app.network.SlotPlan> = emptyList(),
    /**
     * True while capture is HELD because no plan governs the session and the
     * server named no default: the user must pick a served plan first.
     */
    val planSelectionRequired: Boolean = false,
    /** Latest detected geometry in rotated ImageAnalysis coordinates. */
    val liveGuideFrame: LiveGuideFrame? = null,
    /** B5 pre-submission identity, minted when the user explicitly starts a plan. */
    val scanRecordName: String? = null,
    /** Evidence could not be checkpointed or restored; the session is read-only. */
    val recoveryBlocked: Boolean = false,
) {
    // Framing is advisory. Once configuration and an active session are
    // available, an open slot always has a usable manual shutter, regardless
    // of detector readiness or alignment. A non-empty slot is closed until
    // review accepts or rejects it, and an in-flight capture cannot re-enter.
    val shutterEnabled: Boolean
        get() {
            if (configStatus != CaptureConfigStatus.Ready) return false
            if (recoveryBlocked) return false
            if (captureInFlight) return false
            if (!captureBackendReady) return false
            if (!sessionActive) return false
            val slot = slots.firstOrNull { it.slot.id == selectedSlotId }
            val slotOpen = slot != null && slot.capture == SlotCaptureState.Empty
            return slotOpen
        }
}

/** Typed capture failures. Never a silent success (WO-B). */
sealed interface CaptureError {
    /** The still itself failed; no file exists and session state is untouched. */
    data class StillFailed(val message: String) : CaptureError

    /** The still landed but the session machine rejected the slot binding. */
    data class SessionRejected(val message: String) : CaptureError

    /** Saved capture evidence is uncertain; retain files and stop editing. */
    data class RecoveryBlocked(val message: String) : CaptureError
}

/**
 * Binds the capture screen to the session state machine, server config, and
 * the framing guidance pipeline. Slot tabs are driven by orderedSlots() of the
 * effective plan, which comes from ConfigRepository's server-driven plans.
 * Nothing about slots or guides is compiled in (mobile/CLAUDE.md).
 */
class CaptureViewModel(
    private val sessionRepository: ScanSessionRepository,
    private val configRepository: ConfigRepository,
    private val framingEngine: FramingEngine = FramingEngine(),
    // WO-B: real still capture. Every successful shutter press must save a
    // JPEG before the session can transition to Captured. The screen attaches
    // its CameraX capturer once the use case is bound.
    injectedCapturerParam: StillCapturer? = null,
    // Directory stills are written to (cache/files dir in production, temp
    // dir in tests). Required whenever a capturer is present.
    private val injectedOutputDir: java.io.File? = null,
    /** Null in old/unit callers; production supplies the B5 durable ledger. */
    private val preSubmissionStore: PreSubmissionScanStore? = null,
    /** B6 transition ledger; null keeps older hardware-free tests unchanged. */
    private val acquisitionTelemetry: AcquisitionTelemetryRecorder? = null,
    /** Null in release builds; debug builds log one evidence record per analyzed frame. */
    private val debugFrameEvidenceSink: ((CaptureFrameEvidence) -> Unit)? = null,
    /** Defaults to IO; injectable only so JVM tests can deterministically drive durable checkpoints. */
    private val ledgerIoDispatcher: CoroutineDispatcher = Dispatchers.IO,
    /** Monotonic elapsed time source; injected so slot-transition attribution is testable. */
    private val monotonicClockMillis: () -> Long = { System.nanoTime() / 1_000_000L },
) : ViewModel() {

    private val injectedCapturer: StillCapturer? = injectedCapturerParam

    private var attachedCapturer: StillCapturer? = null
    private var attachedOutputDir: java.io.File? = null
    private var latestRegistrationBucket = RegistrationBucket.UNKNOWN
    private var latestFrameLatencyBucket = FrameLatencyBucket.UNKNOWN
    private var latestCorrectionId: CorrectionId? = null
    private var latestQualityScoreBucket = QualityScoreBucket.UNKNOWN
    private var selectedSlotOpenedAtMs = monotonicClockMillis()

    /** Hardware wiring point: the screen hands in its bound ImageCapture wrapper. */
    fun attachStillCapture(capturer: StillCapturer, outputDir: java.io.File) {
        val usableDirectory = outputDir.isDirectory || outputDir.mkdirs()
        if (usableDirectory) {
            attachedCapturer = capturer
            attachedOutputDir = outputDir
        } else {
            attachedCapturer = null
            attachedOutputDir = null
        }
        _uiState.value = _uiState.value.copy(
            captureBackendReady = captureBackendReady(),
            captureError = if (_uiState.value.recoveryBlocked) {
                _uiState.value.captureError
            } else if (usableDirectory || injectedCapturer != null) {
                null
            } else {
                CaptureError.StillFailed("capture storage unavailable")
            },
        )
    }

    /** Invalidates only the matching CameraX binding, so stale disposal cannot detach a newer one. */
    fun detachStillCapture(capturer: StillCapturer) {
        if (attachedCapturer !== capturer) return
        attachedCapturer = null
        attachedOutputDir = null
        _uiState.value = _uiState.value.copy(captureBackendReady = captureBackendReady())
    }

    private val stillCapturer: StillCapturer?
        get() = injectedCapturer ?: attachedCapturer

    private val outputDir: java.io.File?
        get() = injectedOutputDir ?: attachedOutputDir

    private fun captureBackendReady(): Boolean =
        stillCapturer != null && outputDir?.let { it.isDirectory || it.mkdirs() } == true

    /** System Camera supplies no live detector frames; never reuse old measurements. */
    fun useStockCamera() {
        latestRegistrationBucket = RegistrationBucket.UNKNOWN
        latestFrameLatencyBucket = FrameLatencyBucket.UNKNOWN
        latestCorrectionId = null
        latestQualityScoreBucket = QualityScoreBucket.UNKNOWN
        _uiState.value = _uiState.value.copy(
            detectorAvailable = false, cameraFeatures = null, capabilityFloorActive = false,
            readyForCapture = false, framingHolding = false, liveGuideFrame = null,
        )
    }

    /** Restores an external capture only for its original editable slot. */
    fun holdStockCapture(recordName: String, slotId: String): Boolean {
        val state = _uiState.value
        if (state.configStatus != CaptureConfigStatus.Ready || state.recoveryBlocked ||
            state.scanRecordName != recordName || state.selectedSlotId != slotId ||
            state.slots.firstOrNull { it.slot.id == slotId }?.capture != SlotCaptureState.Empty
        ) return false
        _uiState.value = state.copy(captureInFlight = true)
        return true
    }

    fun finishStockCapture(recordName: String, slotId: String, result: StillCaptureResult): Boolean {
        if (!holdStockCapture(recordName, slotId)) return false
        onStillResult(slotId, result)
        return true
    }

    private val _uiState = MutableStateFlow(
        CaptureUiState(captureBackendReady = captureBackendReady()),
    )
    val uiState: StateFlow<CaptureUiState> = _uiState.asStateFlow()

    private var planStarted = false
    private var restoreChecked = false
    private var restoreInProgress = false
    private var captureEvidenceBySlot: Map<String, CaptureFileEvidence> = emptyMap()
    private var attemptOrdinalsBySlot: Map<String, Int> = emptyMap()
    private val quadStabilizer = QuadTemporalStabilizer()
    // CameraX invokes the analyzer on its own executor.  All mutable capture
    // state belongs to this ViewModel's Main dispatcher; the conflated channel
    // carries only the latest frame across that boundary so analyzer backlog
    // cannot race slot changes or still-capture callbacks.
    private val analyzerEvents = Channel<AnalyzerEvent>(Channel.CONFLATED)

    private sealed interface AnalyzerEvent {
        data class Frame(
            val quad: com.comicgrader.app.detection.Quad?,
            val frameDurationMs: Double,
            val verticalFeatureOffsetRatio: Double?,
            val sourceWidth: Int,
            val sourceHeight: Int,
            val targetWidth: Int,
            val targetHeight: Int,
            val perspectiveReliable: Boolean,
            val candidateSource: LuminanceDetectionSource?,
            val gutterConfidence: Double?,
            val frameTimestampMs: Long?,
        ) : AnalyzerEvent

        data class DetectorUnavailable(val frameDurationMs: Double) : AnalyzerEvent
    }

    init {
        viewModelScope.launch {
            for (event in analyzerEvents) {
                when (event) {
                    is AnalyzerEvent.Frame -> onFrameOwned(event)
                    is AnalyzerEvent.DetectorUnavailable -> onDetectorUnavailableOwned(event.frameDurationMs)
                }
            }
        }
        viewModelScope.launch {
            configRepository.state.collect { config ->
                if (config is ConfigState.Ready &&
                    (!planStarted || _uiState.value.planSelectionRequired)
                ) {
                    startSession(config)
                }
                publish()
            }
        }
        publish()
    }

    /** Retries settings only: never resets a scan, uploads photos, or starts a grade. */
    fun retryConfig() {
        if (configRepository.state.value !is ConfigState.Error) return
        viewModelScope.launch {
            // Recheck on dispatch too: two queued taps must not trigger a
            // second refresh after a very fast first attempt succeeds.
            if (configRepository.state.value is ConfigState.Error) configRepository.refresh()
        }
    }

    private fun startSession(config: ConfigState.Ready) {
        if (!restoreChecked && preSubmissionStore != null) {
            restoreChecked = true
            restoreInProgress = true
            // Restore recomputes SHA-256 for every owned JPEG. It must never
            // run on the ViewModel/Main dispatcher.
            _uiState.value = _uiState.value.copy(
                selectablePlans = emptyList(),
                planSelectionRequired = false,
                sessionActive = false,
            )
            viewModelScope.launch {
                val restored = try {
                    withContext(ledgerIoDispatcher) { requireNotNull(preSubmissionStore).restoreEditable() }
                } catch (error: Exception) {
                    PreSubmissionScanStore.RestoreResult.Blocked(
                        "Capture recovery could not be read. Keep all photos: ${error.message.orEmpty()}",
                    )
                }
                restoreInProgress = false
                when (restored) {
                    is PreSubmissionScanStore.RestoreResult.Restored -> restoreRecord(restored.record)
                    is PreSubmissionScanStore.RestoreResult.Blocked -> blockRecovery(restored.detail)
                    PreSubmissionScanStore.RestoreResult.None -> startSession(config)
                }
            }
            return
        }
        if (restoreInProgress) return
        if (_uiState.value.recoveryBlocked) return
        // WO-H P1-4, FAIL CLOSED: with no session plan and NO server-served
        // entitlement-aware default on the wire (SlotPlansResponse carries
        // none today; TODO(backend) stands), the client does NOT guess. The
        // former "first non-deprecated in response order" provisional rule
        // picked audit_single_v1 purely because the backend serves plans
        // alphabetically. Instead:
        //
        //   1. A session that already owns a plan keeps it (never overridden).
        //   2. Otherwise capture is HELD: planSelectionRequired=true, shutter
        //      disabled, and the served non-deprecated plans are offered via
        //      [selectPlan] as an explicit server-driven user choice.
        val state = sessionRepository.state.value
        if (state !is com.comicgrader.app.session.ScanSessionState.Idle) {
            // A session already governs capture (or is otherwise mid-flight);
            // nothing to choose.
            planStarted = true
            _uiState.value = _uiState.value.copy(
                selectablePlans = emptyList(),
                planSelectionRequired = false,
            )
            return
        }
        val offered = config.slotPlans.plans.filter {
            !it.deprecated && it.captureApiEnabled
        }
        _uiState.value = _uiState.value.copy(
            selectablePlans = offered,
            planSelectionRequired = true,
            sessionActive = false,
        )
        planStarted = true
    }

    private fun restoreRecord(record: PreSubmissionScanStore.Record) {
        val result = sessionRepository.restore(
            record.declaredPlan,
            record.effectivePlan,
            record.slots.associate { it.slotId to it.capture },
        )
        if (result is com.comicgrader.app.session.TransitionResult.Rejected) {
            blockRecovery("Saved capture state could not be restored: ${result.reason}")
            return
        }
        captureEvidenceBySlot = record.slots.mapNotNull { slot ->
            slot.evidence?.let { slot.slotId to it }
        }.toMap()
        attemptOrdinalsBySlot = record.slots.associate { it.slotId to it.attemptOrdinal }
        planStarted = true
        _uiState.value = _uiState.value.copy(
            selectedSlotId = record.selectedSlotId,
            filesBySlot = record.slots.mapNotNull { slot ->
                slot.evidence?.let { slot.slotId to it.canonicalPath }
            }.toMap(),
            scanRecordName = record.recordName,
            recoveryBlocked = false,
        )
        selectedSlotOpenedAtMs = monotonicClockMillis()
        publish()
    }

    /**
     * WO-H P1-4: explicit user choice from the SERVED plans. Starts the
     * capture session under the chosen plan and releases the hold. Returns
     * true when the selection was accepted; durable identity minting finishes
     * asynchronously while captureInFlight holds the UI.
     */
    fun selectPlan(planName: String): Boolean {
        if (_uiState.value.captureInFlight || _uiState.value.recoveryBlocked) return false
        if (configRepository.state.value !is ConfigState.Ready) return false
        val plan = _uiState.value.selectablePlans.firstOrNull { it.name == planName } ?: return false
        val firstSlotId = plan.slots.minByOrNull { it.order }?.id ?: return false
        val store = preSubmissionStore
        if (store != null) {
            // Minting and fsyncing the identity precede capture, but never run
            // on Main. The hold prevents a second plan tap while that durable
            // operation is in flight.
            _uiState.value = _uiState.value.copy(captureInFlight = true)
            viewModelScope.launch {
                try {
                    val ledger = withContext(ledgerIoDispatcher) { store.start(plan, firstSlotId) }
                    completeDurablePlanSelection(plan, firstSlotId, ledger)
                } catch (error: Exception) {
                    blockRecovery("Could not secure a new capture identity. Your saved files were retained: ${error.message.orEmpty()}")
                }
            }
            return true
        }
        val started = sessionRepository.start(plan) is com.comicgrader.app.session.TransitionResult.Transitioned
        if (started) {
            attemptOrdinalsBySlot = plan.slots.associate { it.id to 0 }
            captureEvidenceBySlot = emptyMap()
            selectedSlotOpenedAtMs = monotonicClockMillis()
        }
        _uiState.value = _uiState.value.copy(
            selectablePlans = if (started) emptyList() else _uiState.value.selectablePlans,
            planSelectionRequired = !started,
            selectedSlotId = if (started) firstSlotId else _uiState.value.selectedSlotId,
        )
        publish()
        return started
    }

    private suspend fun completeDurablePlanSelection(
        plan: com.comicgrader.app.network.SlotPlan,
        firstSlotId: String,
        ledger: PreSubmissionScanStore.Record,
    ): Boolean {
        val result = sessionRepository.start(plan)
        val started = result is com.comicgrader.app.session.TransitionResult.Transitioned
        if (!started) {
            // The identity was minted before capture by design, but a race
            // with another session must not leave an invisible editable
            // ledger that blocks every later scan.
            try {
                withContext(ledgerIoDispatcher) { preSubmissionStore?.markAbandoned(ledger.recordName) }
            } catch (error: Exception) {
                blockRecovery("Could not terminalize an unstarted capture identity. Your saved files were retained: ${error.message.orEmpty()}")
                return false
            }
        }
        if (started) {
            attemptOrdinalsBySlot = plan.slots.associate { it.id to 0 }
            captureEvidenceBySlot = emptyMap()
            selectedSlotOpenedAtMs = monotonicClockMillis()
        }
        _uiState.value = _uiState.value.copy(
            selectablePlans = if (started) emptyList() else _uiState.value.selectablePlans,
            planSelectionRequired = !started,
            selectedSlotId = if (started) firstSlotId else _uiState.value.selectedSlotId,
            scanRecordName = if (started) ledger.recordName else _uiState.value.scanRecordName,
            captureInFlight = false,
        )
        if (started) {
            withContext(ledgerIoDispatcher) {
                recordAcquisitionEvent(AcquisitionEventType.SESSION_STARTED)
            }
        }
        publish()
        return started
    }

    /** Feeds one analysis frame into the framing pipeline for guidance and telemetry. */
    fun onFrame(
        quad: com.comicgrader.app.detection.Quad?,
        frameDurationMs: Double,
        verticalFeatureOffsetRatio: Double? = null,
        sourceWidth: Int = 0,
        sourceHeight: Int = 0,
        targetWidth: Int = 0,
        targetHeight: Int = 0,
        perspectiveReliable: Boolean = true,
        candidateSource: LuminanceDetectionSource? = null,
        gutterConfidence: Double? = null,
        frameTimestampMs: Long? = null,
    ) {
        analyzerEvents.trySend(
            AnalyzerEvent.Frame(
                quad,
                frameDurationMs,
                verticalFeatureOffsetRatio,
                sourceWidth,
                sourceHeight,
                targetWidth,
                targetHeight,
                perspectiveReliable,
                candidateSource,
                gutterConfidence,
                frameTimestampMs,
            ),
        )
    }

    private fun onFrameOwned(event: AnalyzerEvent.Frame) {
        val quad = event.quad
        val frameDurationMs = event.frameDurationMs
        val verticalFeatureOffsetRatio = event.verticalFeatureOffsetRatio
        val sourceWidth = event.sourceWidth
        val sourceHeight = event.sourceHeight
        val targetWidth = event.targetWidth
        val targetHeight = event.targetHeight
        val perspectiveReliable = event.perspectiveReliable
        val candidateSource = event.candidateSource
        val gutterConfidence = event.gutterConfidence
        val frameTimestampMs = event.frameTimestampMs
        val selectedArchetype = currentArchetype()
        val stabilizedEvidence = if (
            quad != null &&
            perspectiveReliable &&
            selectedArchetype != Archetype.CENTERFOLD
        ) {
            quadStabilizer.onReliableFrameWithEvidence(quad)
        } else {
            null
        }
        val stabilizedQuad = stabilizedEvidence?.quad ?: quad
        val liveFrame = if (stabilizedQuad != null && sourceWidth > 0 && sourceHeight > 0) {
            LiveGuideFrame(
                sourceWidth = sourceWidth,
                sourceHeight = sourceHeight,
                quad = stabilizedQuad,
                verticalFeatureOffsetRatio = verticalFeatureOffsetRatio,
            )
        } else {
            null
        }
        _uiState.value = _uiState.value.copy(
            liveGuideFrame = liveFrame,
        )
        val targetRegistration = when {
            stabilizedQuad == null -> null
            liveFrame == null -> null
            targetWidth <= 0 || targetHeight <= 0 -> null
            selectedArchetype == null -> null
            else -> GuideOverlayGeometry.targetRegistrationEvidence(
                selectedArchetype,
                liveFrame,
                targetWidth.toDouble(),
                targetHeight.toDouble(),
            )
        }
        val targetAligned = when {
            stabilizedQuad == null -> true
            liveFrame == null -> true // Hardware-free callers have no preview geometry.
            targetWidth <= 0 || targetHeight <= 0 -> false // Real preview not measured: fail closed.
            selectedArchetype == null -> false
            else -> targetRegistration?.aligned == true
        }
        // Keep only coarse, one-shot shutter facts; raw frame geometry never
        // leaves the analyzer or enters the acquisition ledger.
        latestRegistrationBucket = when {
            targetRegistration == null -> RegistrationBucket.UNKNOWN
            targetRegistration.aligned -> RegistrationBucket.ALIGNED
            else -> RegistrationBucket.MISALIGNED
        }
        latestFrameLatencyBucket = frameLatencyBucket(frameDurationMs)
        val snapshot = framingEngine.onFrame(
            com.comicgrader.app.detection.FrameObservation(
                stabilizedQuad,
                frameDurationMs,
                verticalFeatureOffsetRatio,
                targetAligned,
                perspectiveReliable,
                targetRegistration,
                stabilizedEvidence?.maximumCornerMotionRatio,
                gutterConfidence,
                frameTimestampMs,
            ),
        )
        latestQualityScoreBucket = qualityScoreBucket(snapshot.captureQualityScore)
        applyFraming(snapshot)
        debugFrameEvidenceSink?.invoke(
            CaptureFrameEvidence(
                slotId = _uiState.value.selectedSlotId,
                candidateSource = candidateSource,
                targetRegistration = targetRegistration,
                rollDeg = stabilizedQuad?.rollDeg(),
                perspectiveTaper = stabilizedQuad?.perspectiveTaper(),
                achievedAngleDeg = snapshot.achievedAngleDeg,
                maximumCornerMotionRatio = stabilizedEvidence?.maximumCornerMotionRatio,
                gutterOffsetRatio = verticalFeatureOffsetRatio,
                gutterConfidence = gutterConfidence,
                correctionId = snapshot.correction?.id,
                state = snapshot.state,
                captureQualityScore = snapshot.captureQualityScore,
                frameDurationMs = frameDurationMs,
                perspectiveReliable = perspectiveReliable,
            ),
        )
    }

    internal fun currentArchetype(): Archetype? = when (
            _uiState.value.slots.firstOrNull { it.slot.id == _uiState.value.selectedSlotId }
                ?.slot?.archetype?.lowercase()
        ) {
            "flat" -> Archetype.FLAT
            "angled" -> Archetype.ANGLED
            "centerfold" -> Archetype.CENTERFOLD
            else -> null
        }

    private fun applyFraming(snapshot: FramingSnapshot) {
        latestCorrectionId = acquisitionCorrectionId(snapshot.correction?.id)
        _uiState.value = _uiState.value.copy(
            readyForCapture = snapshot.state == com.comicgrader.app.detection.FramingState.READY,
            framingHolding = snapshot.state == com.comicgrader.app.detection.FramingState.HOLDING,
            guidanceMessage = snapshot.correction?.message,
            capabilityFloorActive = snapshot.capabilityFloorActive,
            // WO-G P1-4: once the analyzer reports no detector, stay in that
            // designed mode (guidance banner + manual shutter) until reset.
            detectorAvailable =
                _uiState.value.detectorAvailable && !snapshot.detectorUnavailable,
            liveGuideFrame = if (snapshot.capabilityFloorActive || snapshot.detectorUnavailable) {
                null
            } else {
                _uiState.value.liveGuideFrame
            },
        )
    }

    /**
     * WO-G P1-4: called by the camera analyzer when it cannot run pixel-level
     * quad detection. Enters the explicit detector-unavailable mode (telemetry
     * recorded once per slot by the engine, banner shown, shutter manual only)
     * instead of silently feeding null quads forever.
     */
    fun onDetectorUnavailable(frameDurationMs: Double) {
        analyzerEvents.trySend(AnalyzerEvent.DetectorUnavailable(frameDurationMs))
    }

    private fun onDetectorUnavailableOwned(@Suppress("UNUSED_PARAMETER") frameDurationMs: Double) {
        val snapshot = framingEngine.onDetectorUnavailable()
        applyFraming(snapshot)
    }

    /**
     * WO-H P2: called by the screen when CameraX binding itself throws.
     * Produces the same explicit detector-unavailable state as an analyzer
     * failure, but keeps the shutter closed because no JPEG can be saved.
     */
    fun onCameraBindingFailed(capturer: StillCapturer, message: String) {
        if (attachedCapturer != null && attachedCapturer !== capturer) return
        detachStillCapture(capturer)
        applyFraming(framingEngine.onDetectorUnavailable())
        _uiState.value = _uiState.value.copy(
            captureError = CaptureError.StillFailed("camera unavailable: $message"),
        )
    }

    private fun beginFramingForSelection(restart: Boolean = false) {
        val selected = _uiState.value.slots.firstOrNull { it.slot.id == _uiState.value.selectedSlotId }
        val archetype = archetypeOf(selected)
        if (selected != null && archetype != null) {
            framingEngine.beginSlot(selected.slot.id, archetype, restart)
        }
    }

    private fun archetypeOf(slot: SlotState?): Archetype? =
        when (slot?.slot?.archetype?.lowercase()) {
            "flat" -> Archetype.FLAT
            "angled" -> Archetype.ANGLED
            "centerfold" -> Archetype.CENTERFOLD
            else -> null
        }

    /** Tab selection is locked until an in-flight or captured still is reviewed. */
    fun selectSlot(slotId: String) {
        if (_uiState.value.captureInFlight) return
        if (_uiState.value.recoveryBlocked) return
        if (_uiState.value.slots.any { it.capture == SlotCaptureState.Captured }) return
        if (_uiState.value.slots.none { it.slot.id == slotId }) return
        _uiState.value.selectedSlotId.takeIf { it == slotId } ?: run {
            val store = preSubmissionStore
            if (store != null) {
                // Selection is part of recovery truth. Keep the shutter blocked
                // while the small AtomicFile checkpoint commits off-main.
                _uiState.value = _uiState.value.copy(captureInFlight = true)
                val state = sessionRepository.state.value
                viewModelScope.launch {
                    try {
                        withContext(ledgerIoDispatcher) { checkpoint(state, slotId) }
                        applySelectedSlot(slotId)
                    } catch (error: Exception) {
                        blockRecovery("Could not save capture selection. Your files were retained: ${error.message.orEmpty()}")
                    }
                }
                return
            }
            applySelectedSlot(slotId)
        }
    }

    private fun applySelectedSlot(slotId: String) {
            quadStabilizer.reset()
            _uiState.value = _uiState.value.copy(
                selectedSlotId = slotId,
                readyForCapture = false,
                framingHolding = false,
                liveGuideFrame = null,
                captureInFlight = false,
            )
            beginFramingForSelection()
            selectedSlotOpenedAtMs = monotonicClockMillis()
            publish()
    }

    /**
     * Shutter press. With a [StillCapturer] attached (WO-B) this runs a real
     * takePicture to an app-scoped file, binds the produced path to the
     * selected slot in UI state, and only then marks the slot Captured via
     * session.capture(slotId). Capture failure surfaces as a typed
     * [CaptureError] with session state left clean; retry is just another
     * shutter press. Returns true when a capture was successfully completed
     * or initiated. If CameraX is not attached, the attempt is rejected and
     * the session remains untouched.
     */
    fun captureSelected(): Boolean {
        if (configRepository.state.value !is ConfigState.Ready) return false
        val slotId = _uiState.value.selectedSlotId ?: return false
        if (_uiState.value.captureInFlight) return false
        if (_uiState.value.slots.firstOrNull { it.slot.id == slotId }
                ?.capture != SlotCaptureState.Empty
        ) {
            return false
        }
        if (!_uiState.value.captureBackendReady) return false
        val capturer = stillCapturer ?: return false
        val dir = outputDir ?: return false
        _uiState.value = _uiState.value.copy(captureInFlight = true, captureError = null)
        val target = java.io.File(dir, "slot_${slotId}_${System.currentTimeMillis()}.jpg")
        val recordName = _uiState.value.scanRecordName
        capturer.captureToFile(target) { result ->
            if (recordName == null || (_uiState.value.scanRecordName == recordName && _uiState.value.selectedSlotId == slotId)) {
                onStillResult(slotId, result)
            }
        }
        return true
    }

    private fun onStillResult(slotId: String, result: StillCaptureResult) {
        when (result) {
            is StillCaptureResult.Failure -> {
                // Failure leaves state clean: no file binding, no session
                // transition, shutter usable again for retry.
                _uiState.value = _uiState.value.copy(
                    captureInFlight = false,
                    captureError = CaptureError.StillFailed(result.message),
                )
            }

            is StillCaptureResult.Success -> {
                val store = preSubmissionStore
                if (store != null) {
                    // JPEG hashing is deliberately off-main. The UI stays
                    // captureInFlight until its safe-root evidence and the
                    // Captured checkpoint are durably committed.
                    viewModelScope.launch {
                        try {
                            val evidence = withContext(ledgerIoDispatcher) {
                                store.evidenceForNativeCapture(result.file)
                            }
                            val state = sessionRepository.state.value as? com.comicgrader.app.session.ScanSessionState.Capturing
                                ?: error("capture session is no longer editable")
                            val candidateCaptures = state.slots.mapValues { (id, slot) ->
                                if (id == slotId) SlotCaptureState.Captured else slot.capture
                            }
                            val candidateEvidence = captureEvidenceBySlot + (slotId to evidence)
                            val candidateAttempts = attemptOrdinalsBySlot +
                                (slotId to ((attemptOrdinalsBySlot[slotId] ?: 0) + 1))
                            withContext(ledgerIoDispatcher) {
                                checkpoint(
                                    state = state,
                                    selectedSlotId = slotId,
                                    captures = candidateCaptures,
                                    evidence = candidateEvidence,
                                    attempts = candidateAttempts,
                                )
                            }
                            captureEvidenceBySlot = candidateEvidence
                            attemptOrdinalsBySlot = candidateAttempts
                            if (!result.isSuppliedPhoto) withContext(ledgerIoDispatcher) {
                                recordAcquisitionEvent(
                                    AcquisitionEventType.SHUTTER_COMPLETED,
                                    slotId,
                                    candidateAttempts[slotId],
                                )
                            }
                            bindCapturedStill(slotId, evidence.canonicalPath)
                        } catch (error: Exception) {
                            // The native image stays in app-private storage.
                            // No editable Captured state is published without a
                            // complete evidence record.
                            blockRecovery("Could not secure this captured photo. It was retained: ${error.message.orEmpty()}")
                        }
                    }
                    return
                }
                bindCapturedStill(slotId, result.file.absolutePath)
            }
        }
    }

    private fun bindCapturedStill(slotId: String, path: String) {
                // Bind the file to the slot FIRST, then mark captured. The
                // upload seam (WO-A) consumes file paths; the session machine
                // never sees a slot without its still.
                _uiState.value = _uiState.value.copy(
                    filesBySlot = _uiState.value.filesBySlot +
                        (slotId to path),
                )
                when (val session = sessionRepository.capture(slotId)) {
                    is com.comicgrader.app.session.TransitionResult.Transitioned -> {
                        _uiState.value = _uiState.value.copy(
                            readyForCapture = false,
                            framingHolding = false,
                            liveGuideFrame = null,
                            captureInFlight = false,
                        )
                        publish()
                    }

                    is com.comicgrader.app.session.TransitionResult.Rejected -> {
                        if (preSubmissionStore != null) {
                            // A ledger was already committed. Do not turn an
                            // unexpected state race into an untracked delete.
                            blockRecovery("Saved capture state changed before it could be displayed. The photo was retained.")
                            return
                        }
                        java.io.File(path).delete()
                        _uiState.value = _uiState.value.copy(
                            filesBySlot = _uiState.value.filesBySlot - slotId,
                            captureInFlight = false,
                            captureError = CaptureError.SessionRejected(session.reason),
                        )
                        publish()
                    }
                }
    }

    /**
     * WO-B capability wiring: called by the camera pipeline at bind time with
     * the Camera2 feature-detect result. Surfaces as an informational chip;
     * missing manual exposure or focus lock degrades affordances, never flow.
     */
    fun onCameraFeatures(support: CameraFeatureSupport?) {
        _uiState.value = _uiState.value.copy(cameraFeatures = support)
    }

    /**
     * Discards the selected captured still and re-arms the same slot. The
     * repository transition happens first; only a legal Captured -> Empty
     * transition can unbind and delete the app-scoped JPEG.
     */
    fun rejectSelected(reason: RetakeReason = RetakeReason.OTHER_UNSPECIFIED): Boolean {
        if (_uiState.value.captureInFlight || _uiState.value.recoveryBlocked) return false
        val slotId = _uiState.value.selectedSlotId ?: return false
        val store = preSubmissionStore
        if (store != null) {
            val state = sessionRepository.state.value as? com.comicgrader.app.session.ScanSessionState.Capturing
                ?: return false
            if (state.slots[slotId]?.capture != SlotCaptureState.Captured) return false
            val expected = captureEvidenceBySlot[slotId] ?: run {
                blockRecovery("This captured photo has no durable ownership evidence. It was retained.")
                return false
            }
            _uiState.value = _uiState.value.copy(captureInFlight = true)
            viewModelScope.launch {
                try {
                    withContext(ledgerIoDispatcher) {
                        val file = java.io.File(expected.canonicalPath)
                        val actual = store.evidenceForNativeCapture(file)
                        require(actual == expected) { "capture file changed before retake" }
                        // Phase 1: make user-authorized deletion durable while
                        // the image is still present. Recovery understands this
                        // one explicit missing-file exception and no other.
                        checkpoint(
                            state = state,
                            selectedSlotId = slotId,
                            captures = state.slots.mapValues { it.value.capture },
                            evidence = captureEvidenceBySlot,
                            attempts = attemptOrdinalsBySlot,
                            retakePendingSlots = setOf(slotId),
                        )
                        require(file.delete()) { "could not delete the deliberately rejected capture" }
                        // Phase 2: only after deletion, atomically finalize
                        // Empty. A crash between phases is reconciled by the
                        // durable retakePending intent above.
                        checkpoint(
                            state = state,
                            selectedSlotId = slotId,
                            captures = state.slots.mapValues { (id, value) ->
                                if (id == slotId) SlotCaptureState.Empty else value.capture
                            },
                            evidence = captureEvidenceBySlot - slotId,
                            attempts = attemptOrdinalsBySlot,
                        )
                        recordAcquisitionEvent(
                            AcquisitionEventType.REVIEW_REJECTED,
                            slotId,
                            attemptOrdinalsBySlot[slotId],
                            retakeReason = reason,
                        )
                    }
                    check(sessionRepository.rejectCapture(slotId) is com.comicgrader.app.session.TransitionResult.Transitioned)
                    captureEvidenceBySlot = captureEvidenceBySlot - slotId
                    quadStabilizer.reset()
                    _uiState.value = _uiState.value.copy(
                        filesBySlot = _uiState.value.filesBySlot - slotId,
                        readyForCapture = false,
                        framingHolding = false,
                        guidanceMessage = null,
                        liveGuideFrame = null,
                        captureError = null,
                        captureInFlight = false,
                    )
                    selectedSlotOpenedAtMs = monotonicClockMillis()
                    publish()
                    beginFramingForSelection(restart = true)
                } catch (error: Exception) {
                    // If deletion or checkpoint certainty failed, do not
                    // publish an editable retake state or delete anything else.
                    blockRecovery("Could not safely retake this photo. It was retained when possible: ${error.message.orEmpty()}")
                }
            }
            return true
        }
        return when (sessionRepository.rejectCapture(slotId)) {
            is com.comicgrader.app.session.TransitionResult.Transitioned -> {
                _uiState.value.filesBySlot[slotId]?.let { java.io.File(it).delete() }
                quadStabilizer.reset()
                _uiState.value = _uiState.value.copy(
                    filesBySlot = _uiState.value.filesBySlot - slotId,
                    readyForCapture = false,
                    framingHolding = false,
                    guidanceMessage = null,
                    liveGuideFrame = null,
                    captureError = null,
                )
                publish()
                beginFramingForSelection(restart = true)
                true
            }

            is com.comicgrader.app.session.TransitionResult.Rejected -> false
        }
    }

    /**
     * Accepts the selected captured still, then advances to the next empty
     * finalization-required slot in plan order. Optional slots are never
     * selected implicitly after the required capture set is complete.
     * Returns true when the transition happened.
     */
    fun acceptSelected(outcome: ReviewOutcome = ReviewOutcome.ACCEPTED_UNRATED): Boolean {
        if (_uiState.value.captureInFlight || _uiState.value.recoveryBlocked) return false
        val slotId = _uiState.value.selectedSlotId ?: return false
        val store = preSubmissionStore
        if (store != null) {
            val state = sessionRepository.state.value as? com.comicgrader.app.session.ScanSessionState.Capturing
                ?: return false
            if (state.slots[slotId]?.capture != SlotCaptureState.Captured) return false
            val expected = captureEvidenceBySlot[slotId] ?: run {
                blockRecovery("This captured photo has no durable ownership evidence. It was retained.")
                return false
            }
            val acceptedCaptures = state.slots.mapValues { (id, value) ->
                if (id == slotId) SlotCaptureState.Accepted else value.capture
            }
            val ordered = state.effectivePlan.slots.sortedBy { it.order }
            val currentIndex = ordered.indexOfFirst { it.id == slotId }
            val nextSlotId = (ordered.drop(currentIndex + 1) + ordered.take(currentIndex))
                .firstOrNull { slot ->
                    acceptedCaptures[slot.id] == SlotCaptureState.Empty && slot.requiredForFinalization
                }?.id ?: slotId
            val ready = state.effectivePlan.slots.filter { it.requiredForFinalization }
                .all { acceptedCaptures[it.id] == SlotCaptureState.Accepted }
            _uiState.value = _uiState.value.copy(captureInFlight = true)
            viewModelScope.launch {
                try {
                    withContext(ledgerIoDispatcher) {
                        require(store.evidenceForNativeCapture(java.io.File(expected.canonicalPath)) == expected) {
                            "capture file changed before acceptance"
                        }
                        checkpoint(
                            state = state,
                            selectedSlotId = nextSlotId,
                            captures = acceptedCaptures,
                            evidence = captureEvidenceBySlot,
                            attempts = attemptOrdinalsBySlot,
                            lifecycle = if (ready) PreSubmissionScanStore.Lifecycle.READY else PreSubmissionScanStore.Lifecycle.CAPTURING,
                        )
                        recordAcquisitionEvent(
                            AcquisitionEventType.REVIEW_ACCEPTED,
                            slotId,
                            attemptOrdinalsBySlot[slotId],
                            reviewOutcome = outcome,
                        )
                        if (ready) {
                            recordAcquisitionEvent(AcquisitionEventType.REQUIRED_COMPLETE)
                        }
                    }
                    check(sessionRepository.accept(slotId) is com.comicgrader.app.session.TransitionResult.Transitioned)
                    _uiState.value = _uiState.value.copy(
                        selectedSlotId = nextSlotId,
                        captureInFlight = false,
                        readyForCapture = false,
                        framingHolding = false,
                        liveGuideFrame = null,
                    )
                    selectedSlotOpenedAtMs = monotonicClockMillis()
                    publish()
                } catch (error: Exception) {
                    blockRecovery("Could not accept this photo safely. It was retained: ${error.message.orEmpty()}")
                }
            }
            return true
        }
        return when (val result = sessionRepository.accept(slotId)) {
            is com.comicgrader.app.session.TransitionResult.Transitioned -> {
                publish()
                val slots = _uiState.value.slots
                val currentIndex = slots.indexOfFirst { it.slot.id == slotId }
                val next = if (currentIndex >= 0) {
                    (slots.drop(currentIndex + 1) + slots.take(currentIndex))
                        .firstOrNull {
                            it.capture == SlotCaptureState.Empty &&
                                it.slot.requiredForFinalization
                        }
                } else {
                    slots.firstOrNull {
                        it.capture == SlotCaptureState.Empty &&
                            it.slot.requiredForFinalization
                    }
                }
                next?.let { selectSlot(it.slot.id) }
                true
            }

            is com.comicgrader.app.session.TransitionResult.Rejected -> false
        }
    }

    fun guideForSelected(): String? =
        _uiState.value.selectedSlotId?.let { sessionRepository.guideFor(it)?.body }

    /**
     * Builds a submit request from the same retained owner that restored and
     * validated the session. Activity recreation must not substitute a new,
     * empty ScanSessionRepository or an asynchronously mirrored file map.
     */
    fun submissionSnapshot(): SessionSubmissionSnapshot? {
        val recordName = _uiState.value.scanRecordName ?: return null
        return sessionSubmissionSnapshot(
            state = sessionRepository.state.value,
            comicId = recordName,
            filesBySlot = _uiState.value.filesBySlot,
            recordName = recordName,
        )
    }

    /**
     * Called only after the coordinator has atomically prepared and verified
     * the WorkManager file manifest. From then on this capture record is not
     * editable; the existing submission/link ledgers own it.
     */
    suspend fun markFilesSecuredForSubmission(): Boolean {
        val recordName = _uiState.value.scanRecordName ?: return preSubmissionStore == null
        return try {
            withContext(ledgerIoDispatcher) { preSubmissionStore?.markHandoffPrepared(recordName) }
            true
        } catch (error: Exception) {
            blockRecovery("Upload handoff evidence could not be recorded. Your photos were retained: ${error.message.orEmpty()}")
            false
        }
    }

    fun reset() {
        val recordName = _uiState.value.scanRecordName
        if (preSubmissionStore != null && recordName != null) {
            if (_uiState.value.captureInFlight) return
            _uiState.value = _uiState.value.copy(captureInFlight = true)
            viewModelScope.launch {
                try {
                    withContext(ledgerIoDispatcher) { preSubmissionStore.markAbandoned(recordName) }
                    finishReset()
                } catch (error: Exception) {
                    blockRecovery("Could not preserve this abandoned scan. Your photos were retained: ${error.message.orEmpty()}")
                }
            }
            return
        }
        finishReset()
    }

    private fun finishReset() {
        sessionRepository.reset()
        quadStabilizer.reset()
        planStarted = false
        captureEvidenceBySlot = emptyMap()
        attemptOrdinalsBySlot = emptyMap()
        _uiState.value = CaptureUiState(captureBackendReady = captureBackendReady())
        publish()
    }

    /**
     * Consumes a durably enqueued ReadyToSubmit session and prepares the next
     * book under the same explicitly selected, still-served plan. Captured
     * JPEGs are deliberately not deleted: WorkManager owns their durable
     * manifest until archive receipts permit cleanup.
     *
     * Returns false without changing the UI only when the session is not
     * ready. If the prior plan disappeared, the next capture fails closed at
     * the normal server-plan chooser instead of retaining the submitted book.
     */
    fun consumeSubmittedSessionAndStartNext(): Boolean {
        val current = sessionRepository.state.value
        if (current !is com.comicgrader.app.session.ScanSessionState.ReadyToSubmit) return false
        val planName = current.effectivePlan.name
        if (sessionRepository.submit() !is com.comicgrader.app.session.TransitionResult.Transitioned) {
            return false
        }

        quadStabilizer.reset()
        planStarted = false
        captureEvidenceBySlot = emptyMap()
        attemptOrdinalsBySlot = emptyMap()
        _uiState.value = CaptureUiState(captureBackendReady = captureBackendReady())
        val config = configRepository.state.value as? ConfigState.Ready
        val nextPlan = config?.slotPlans?.plans?.firstOrNull {
            it.name == planName && !it.deprecated && it.captureApiEnabled
        }
        if (nextPlan != null) {
            val firstSlotId = nextPlan.slots.minByOrNull { it.order }?.id
            val ledger = try {
                firstSlotId?.let { preSubmissionStore?.start(nextPlan, it) }
            } catch (error: Exception) {
                blockRecovery("Could not secure the next scan identity. Your submitted photos remain retained: ${error.message.orEmpty()}")
                return false
            }
            planStarted = sessionRepository.start(nextPlan) is
                com.comicgrader.app.session.TransitionResult.Transitioned
            if (planStarted) {
                attemptOrdinalsBySlot = nextPlan.slots.associate { it.id to 0 }
                _uiState.value = _uiState.value.copy(
                    selectedSlotId = firstSlotId,
                    scanRecordName = ledger?.recordName,
                )
            }
        } else if (config != null) {
            startSession(config)
        }
        publish()
        return true
    }

    private fun checkpoint(
        state: com.comicgrader.app.session.ScanSessionState,
        selectedSlotId: String,
        captures: Map<String, SlotCaptureState> = state.slotsOrEmpty.mapValues { it.value.capture },
        evidence: Map<String, CaptureFileEvidence> = captureEvidenceBySlot,
        attempts: Map<String, Int> = attemptOrdinalsBySlot,
        retakePendingSlots: Set<String> = emptySet(),
        lifecycle: PreSubmissionScanStore.Lifecycle = if (state is com.comicgrader.app.session.ScanSessionState.ReadyToSubmit) {
            PreSubmissionScanStore.Lifecycle.READY
        } else {
            PreSubmissionScanStore.Lifecycle.CAPTURING
        },
    ) {
        val store = requireNotNull(preSubmissionStore)
        val recordName = requireNotNull(_uiState.value.scanRecordName) { "missing capture identity" }
        val declared = requireNotNull(state.declaredPlanOrNull) { "capture state has no declared plan" }
        val effective = requireNotNull(state.effectivePlanOrNull) { "capture state has no effective plan" }
        store.checkpoint(
            recordName = recordName,
            declaredPlan = declared,
            effectivePlan = effective,
            selectedSlotId = selectedSlotId,
            slots = effective.slots.map { slot ->
                val capture = requireNotNull(captures[slot.id]) { "missing capture state for ${slot.id}" }
                PreSubmissionScanStore.PersistedSlot(
                    slotId = slot.id,
                    capture = capture,
                    attemptOrdinal = attempts[slot.id] ?: 0,
                    evidence = evidence[slot.id],
                    retakePending = slot.id in retakePendingSlots,
                )
            },
            lifecycle = lifecycle,
        )
    }

    /** Called only from an existing off-main durable transition. */
    private fun recordAcquisitionEvent(
        type: AcquisitionEventType,
        slotId: String? = null,
        attempt: Int? = null,
        reviewOutcome: ReviewOutcome? = null,
        retakeReason: RetakeReason? = null,
    ) {
        val scanId = _uiState.value.scanRecordName ?: return
        val recorder = acquisitionTelemetry ?: return
        recorder.record(
            scanId = scanId,
            eventType = type,
            slot = slotId?.let(::acquisitionSlot),
            attempt = attempt,
            facts = AcquisitionFacts(
                detectorState = when {
                    !_uiState.value.detectorAvailable -> DetectorState.UNAVAILABLE
                    _uiState.value.capabilityFloorActive -> DetectorState.CAPABILITY_FLOOR
                    else -> DetectorState.AVAILABLE
                },
                correctionId = latestCorrectionId,
                registration = latestRegistrationBucket,
                frameLatency = latestFrameLatencyBucket,
                timeInSlot = timeInSlotBucket(
                    (monotonicClockMillis() - selectedSlotOpenedAtMs).coerceAtLeast(0L),
                ),
                qualityScore = latestQualityScoreBucket,
                reviewOutcome = reviewOutcome,
                retakeReason = retakeReason,
            ),
        )
    }

    private fun frameLatencyBucket(milliseconds: Double): FrameLatencyBucket = when {
        milliseconds < 34.0 -> FrameLatencyBucket.LT_34MS
        milliseconds < 67.0 -> FrameLatencyBucket.MS_34_66
        milliseconds < 134.0 -> FrameLatencyBucket.MS_67_133
        else -> FrameLatencyBucket.GE_134MS
    }

    private fun timeInSlotBucket(milliseconds: Long): TimeInSlotBucket = when {
        milliseconds < 10_000L -> TimeInSlotBucket.LT_10S
        milliseconds < 30_000L -> TimeInSlotBucket.S_10_29
        milliseconds < 60_000L -> TimeInSlotBucket.S_30_59
        else -> TimeInSlotBucket.GE_60S
    }

    private fun qualityScoreBucket(score: Double): QualityScoreBucket = when {
        score <= 0.0 -> QualityScoreBucket.UNKNOWN
        score < 0.40 -> QualityScoreBucket.LOW
        score < 0.75 -> QualityScoreBucket.MEDIUM
        else -> QualityScoreBucket.HIGH
    }

    private fun acquisitionSlot(slotId: String): AcquisitionSlot = when (slotId) {
        "front_flat" -> AcquisitionSlot.FRONT_FLAT
        "back_flat" -> AcquisitionSlot.BACK_FLAT
        "front_angled" -> AcquisitionSlot.FRONT_ANGLED
        "back_angled" -> AcquisitionSlot.BACK_ANGLED
        "centerfold" -> AcquisitionSlot.CENTERFOLD
        else -> error("unsupported acquisition slot")
    }

    private fun blockRecovery(detail: String) {
        _uiState.value = _uiState.value.copy(
            recoveryBlocked = true,
            captureInFlight = false,
            sessionActive = false,
            captureError = CaptureError.RecoveryBlocked(detail),
        )
    }

    private fun publish() {
        val current = _uiState.value
        val state = sessionRepository.state.value
        val slots = if (state is com.comicgrader.app.session.ScanSessionState.Capturing ||
            state is com.comicgrader.app.session.ScanSessionState.ReadyToSubmit
        ) {
            sessionRepository.orderedSlots()
        } else {
            emptyList()
        }
        val active = state is com.comicgrader.app.session.ScanSessionState.Capturing
        // WO-G P1-1: session truth for submission. Accepted slot ids and the
        // effective plan name come from the session state machine only.
        val acceptedSlotIds = slots
            .filter { it.capture == SlotCaptureState.Accepted }
            .map { it.slot.id }
        val readyToSubmit = state is com.comicgrader.app.session.ScanSessionState.ReadyToSubmit
        val keepSelection = current.selectedSlotId?.takeIf { id -> slots.any { it.slot.id == id } }
        val pendingReviewSlotId = slots.firstOrNull {
            it.capture == SlotCaptureState.Captured
        }?.slot?.id
        _uiState.value = current.copy(
            configStatus = when (configRepository.state.value) {
                is ConfigState.Loading -> CaptureConfigStatus.Loading
                is ConfigState.Error -> CaptureConfigStatus.Error
                is ConfigState.Ready -> CaptureConfigStatus.Ready
            },
            slots = slots,
            // Keep an out-of-session selection (reset path) so a still bound
            // to a slot can be rejected cleanly instead of vanishing.
            selectedSlotId = when {
                pendingReviewSlotId != null -> pendingReviewSlotId
                slots.isNotEmpty() -> keepSelection ?: slots.firstOrNull()?.slot?.id
                else -> current.selectedSlotId
            },
            // Ready resets whenever the session or selection changes; only the
            // pipeline can set it back through onFrame.
            readyForCapture = if (active) current.readyForCapture else false,
            framingHolding = if (active) current.framingHolding else false,
            liveGuideFrame = if (active) current.liveGuideFrame else null,
            sessionActive = active && !current.recoveryBlocked,
            acceptedSlotIds = acceptedSlotIds,
            effectivePlanName = state.effectivePlanOrNull?.name,
            readyToSubmit = readyToSubmit,
        )
        if (active && _uiState.value.selectedSlotId != null &&
            framingEngine.activeSlotId != _uiState.value.selectedSlotId
        ) {
            beginFramingForSelection()
        }
    }
}

/** Current capture guidance IDs mapped into the finite B6 protocol. */
internal fun acquisitionCorrectionId(id: String?): CorrectionId? = when (id) {
    null -> null
    "no_book" -> CorrectionId.NO_BOOK
    "square_on" -> CorrectionId.SQUARE_ON
    "roll_cw" -> CorrectionId.ROLL_CW
    "roll_ccw" -> CorrectionId.ROLL_CCW
    "tilt_book" -> CorrectionId.TILT_BOOK
    "more_angle" -> CorrectionId.MORE_ANGLE
    "less_angle" -> CorrectionId.LESS_ANGLE
    "needs_calibration" -> CorrectionId.NEEDS_CALIBRATION
    "centerfold_square_on" -> CorrectionId.CENTERFOLD_SQUARE_ON
    "show_gutter" -> CorrectionId.SHOW_GUTTER
    "gutter_high" -> CorrectionId.GUTTER_HIGH
    "gutter_low" -> CorrectionId.GUTTER_LOW
    "outside_target" -> CorrectionId.OUTSIDE_TARGET
    "edge_lock" -> CorrectionId.EDGE_LOCK
    "hold_steady" -> CorrectionId.HOLD_STEADY
    "floor" -> CorrectionId.FLOOR
    "detector_unavailable" -> CorrectionId.DETECTOR_UNAVAILABLE
    else -> CorrectionId.UNKNOWN
}
