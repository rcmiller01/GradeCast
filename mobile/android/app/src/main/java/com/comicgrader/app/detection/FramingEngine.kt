package com.comicgrader.app.detection

// FramingEngine: the per-frame pipeline. One observation in, one snapshot out:
// strategy assessment, one-correction-at-a-time guidance, Ready-hold counting,
// capability floor tracking, and telemetry events (achieved angle, correction
// fired, time-to-Ready). Telemetry transport is a no-op log sink for now.

/** Telemetry required from day one (mobile/CLAUDE.md). Recorded even though the transport only logs. */
sealed class FramingTelemetryEvent {
    abstract val slotId: String

    data class ReadyReached(
        override val slotId: String,
        val achievedAngleDeg: Double?,
        val timeToReadyMs: Long,
    ) : FramingTelemetryEvent()

    data class CorrectionFired(
        override val slotId: String,
        val correctionId: String,
        val archetype: Archetype,
        val taper: Double? = null,
        val rollDeg: Double? = null,
        val targetAligned: Boolean? = null,
        val perspectiveReliable: Boolean? = null,
    ) : FramingTelemetryEvent()

    data class CapabilityFloorTripped(
        override val slotId: String,
        val medianFrameMs: Double,
    ) : FramingTelemetryEvent()

    /**
     * WO-G P1-4: the analyzer cannot produce quad candidates on this device
     * (no pixel detector is available). Recorded once per framing attempt so
     * the manual-only shutter mode is a designed state, never a silent
     * fallback.
     */
    data class DetectorUnavailable(
        override val slotId: String,
    ) : FramingTelemetryEvent()
}

interface TelemetrySink {
    fun record(event: FramingTelemetryEvent)
}

/** No-op transport: logs to stdout until the real upload path lands. */
class LoggingTelemetrySink : TelemetrySink {
    override fun record(event: FramingTelemetryEvent) {
        println("telemetry: $event")
    }
}

/** One frame's input to the pipeline. */
data class FrameObservation(
    val quad: Quad?,
    val frameDurationMs: Double,
    /** Dominant internal vertical edge relative to the quad half-width. */
    val verticalFeatureOffsetRatio: Double? = null,
    /** False when the candidate does not occupy the on-screen target guide. */
    val targetAligned: Boolean = true,
    /**
     * False when the quad came from the component fallback, which can locate
     * a cover but cannot preserve perspective reliably enough for Ready.
     */
    val perspectiveReliable: Boolean = true,
    /** Detailed target evidence when this frame came from a measured PreviewView. */
    val targetRegistration: TargetRegistrationEvidence? = null,
    /** Raw corner displacement since the preceding reliable detector frame. */
    val maximumCornerMotionRatio: Double? = null,
    /** Detector prominence for the selected centerfold gutter. */
    val gutterConfidence: Double? = null,
    /** CameraX monotonic frame timestamp. Hardware-free callers may omit it. */
    val frameTimestampMs: Long? = null,
)

enum class FramingState { NO_SESSION, GUIDING, HOLDING, READY }

/** Output of one pipeline step; consumed by the ViewModel and overlay UI. */
data class FramingSnapshot(
    val state: FramingState,
    /** The single correction currently shown, or null when ready or no book. */
    val correction: Correction?,
    val achievedAngleDeg: Double?,
    val capabilityFloorActive: Boolean,
    /** True exactly on the frame where the Ready hold completed. */
    val readyJustHeld: Boolean,
    /**
     * WO-G P1-4 detector-unavailable mode: no pixel-level quad detector is
     * running and framing guidance is unavailable. The manual shutter remains
     * usable. This is a designed state (banner + telemetry), never a silent
     * fallback.
     */
    val detectorUnavailable: Boolean = false,
    /** Continuous advisory score retained for acquisition telemetry. */
    val captureQualityScore: Double = 0.0,
) {
    companion object {
        val IDLE = FramingSnapshot(FramingState.NO_SESSION, null, null, false, false)
    }
}

/**
 * Pure per-archetype framing pipeline. Strategies register by archetype so
 * ticket 07b (spine, centerfold) slots in without reworking this core.
 */
class FramingEngine(
    private val telemetrySink: TelemetrySink = LoggingTelemetrySink(),
    private val clockMs: () -> Long = System::currentTimeMillis,
    private val acquisitionGate: CaptureAcquisitionGate = CaptureAcquisitionGate(),
    private val floorMonitor: CapabilityFloorMonitor = CapabilityFloorMonitor(),
) {
    private val strategies = mutableMapOf<Archetype, ArchetypeStrategy>()

    init {
        register(FlatStrategy())
        register(AngledStrategy())
        register(CenterfoldStrategy())
    }

    fun register(strategy: ArchetypeStrategy) {
        strategies[strategy.archetype] = strategy
    }

    var activeSlotId: String? = null
        private set
    var activeArchetype: Archetype? = null
        private set

    // Flat-shot calibration for angled attitude estimation.
    private var calibratedFullWidthPx: Double? = null

    private var framingEnteredAtMs: Long = 0L
    private var lastCorrectionId: String? = null
    private var floorAnnounced = false
    private var detectorAnnounced = false
    private var lastUntimedFrameTimestampMs: Long? = null

    /**
     * Declares which slot the camera is pointed at. Entering a new slot starts
     * a fresh framing attempt (hold reset, timer restart).
     */
    fun beginSlot(slotId: String, archetype: Archetype, restart: Boolean = false) {
        if (!restart && slotId == activeSlotId) return
        activeSlotId = slotId
        activeArchetype = archetype
        acquisitionGate.reset()
        lastUntimedFrameTimestampMs = null
        floorMonitor.reset()
        floorAnnounced = false
        detectorAnnounced = false
        framingEnteredAtMs = clockMs()
        lastCorrectionId = null
    }

    /** Called after a flat slot reaches Ready so angled shots can be measured. */
    fun calibrateFromFlat(fullWidthPx: Double) {
        if (fullWidthPx > 0) calibratedFullWidthPx = fullWidthPx
    }

    fun calibrationWidthPx(): Double? = calibratedFullWidthPx

    /**
     * WO-G P1-4 option (b): the analyzer has no pixel-level quad detector, so
     * framing guidance is explicitly unavailable. Enters the designed
     * detector-unavailable mode: telemetry records [FramingTelemetryEvent.DetectorUnavailable]
     * once per slot, guidance is replaced by an explanatory message, and the
     * snapshot flags manual-only shutter mode. The luminance detector normally
     * supplies observations; this fallback remains for malformed Y planes,
     * analyzer failures, or devices that cannot sustain the detector.
     */
    fun onDetectorUnavailable(): FramingSnapshot {
        if (!detectorAnnounced) {
            detectorAnnounced = true
            telemetrySink.record(FramingTelemetryEvent.DetectorUnavailable(activeSlotId ?: ""))
        }
        if (activeSlotId == null || activeArchetype == null) {
            return FramingSnapshot.IDLE.copy(detectorUnavailable = true)
        }
        return FramingSnapshot(
            FramingState.GUIDING,
            Correction(DETECTOR_CORRECTION_ID, DETECTOR_MESSAGE),
            null,
            capabilityFloorActive = false,
            readyJustHeld = false,
            detectorUnavailable = true,
        )
    }

    fun onFrame(observation: FrameObservation): FramingSnapshot {
        val floorActive = floorMonitor.onFrameDuration(observation.frameDurationMs)
        if (floorActive && !floorAnnounced) {
            floorAnnounced = true
            telemetrySink.record(
                FramingTelemetryEvent.CapabilityFloorTripped(
                    activeSlotId ?: "",
                    observation.frameDurationMs,
                ),
            )
        }
        if (activeSlotId == null || activeArchetype == null) return FramingSnapshot.IDLE

        // Below the capability floor: reduced guidance, manual shutter only.
        // The hold never completes automatically under degraded mode.
        if (floorActive) {
            acquisitionGate.reset()
            return FramingSnapshot(
                FramingState.GUIDING,
                Correction("floor", FLOOR_MESSAGE),
                null,
                capabilityFloorActive = true,
                readyJustHeld = false,
            )
        }

        val strategy = strategies.getValue(activeArchetype!!)
        val strategyAssessment = strategy.assess(observation, calibratedFullWidthPx)
        // Geometry corrections come first: telling the user to align a visibly
        // rotated/trapezoidal outline with a rectangular frame is impossible.
        // Once the pose itself is valid, frame registration becomes the final
        // gate before the Ready dwell.
        val rawAssessment = if (
            strategyAssessment.readyNow &&
            observation.quad != null &&
            !observation.targetAligned
        ) {
            strategyAssessment.copy(
                correction = TARGET_ALIGNMENT_CORRECTION,
                readyNow = false,
            )
        } else {
            strategyAssessment
        }
        // The connected-component fallback is useful for drawing a candidate
        // and coarse corrections, but it collapses trapezoids to extrema and
        // can make an angled cover appear rectangular. It must never unlock a
        // flat/angled still. Centerfold deliberately retains its component
        // detector because its structural gutter feature is a separate gate.
        val assessment = if (
            rawAssessment.readyNow &&
            strategy.archetype != Archetype.CENTERFOLD &&
            !observation.perspectiveReliable
        ) {
            rawAssessment.copy(correction = RELIABLE_EDGE_CORRECTION, readyNow = false)
        } else {
            rawAssessment
        }

        val qualityScore = CaptureQualityScorer.score(strategy.archetype, observation, assessment)
        val timestampMs = observation.frameTimestampMs ?: run {
            val next = lastUntimedFrameTimestampMs?.plus(UNTIMED_FRAME_INTERVAL_MS) ?: clockMs()
            lastUntimedFrameTimestampMs = next
            next
        }
        val acquisition = acquisitionGate.onFrame(
            score = qualityScore,
            motionRatio = observation.maximumCornerMotionRatio,
            entryEligible = assessment.readyNow,
            retentionEligible = CaptureQualityScorer.retentionEligible(
                strategy.archetype,
                observation,
                strategyAssessment,
            ),
            timestampMs = timestampMs,
        )
        val effectiveCorrection = when {
            acquisition.acquired -> null
            acquisition.holding -> null
            assessment.correction != null -> assessment.correction
            else -> STABILITY_CORRECTION
        }

        effectiveCorrection?.let { correction ->
            if (correction.id != lastCorrectionId) {
                lastCorrectionId = correction.id
                telemetrySink.record(
                    FramingTelemetryEvent.CorrectionFired(
                        slotId = activeSlotId!!,
                        correctionId = correction.id,
                        archetype = strategy.archetype,
                        taper = observation.quad?.perspectiveTaper(),
                        rollDeg = observation.quad?.rollDeg(),
                        targetAligned = observation.targetAligned,
                        perspectiveReliable = observation.perspectiveReliable,
                    ),
                )
            }
        } ?: run { lastCorrectionId = null }

        val justHeld = acquisition.readyJustAcquired
        if (justHeld) {
            if (strategy.archetype == Archetype.FLAT && assessment.classification is QuadClassification.Flat) {
                calibrateFromFlat(observation.quad?.meanWidth() ?: 0.0)
            }
            telemetrySink.record(
                FramingTelemetryEvent.ReadyReached(
                    activeSlotId!!,
                    assessment.achievedAngleDeg,
                    clockMs() - framingEnteredAtMs,
                ),
            )
        }
        val state = when {
            acquisition.acquired -> FramingState.READY
            acquisition.holding -> FramingState.HOLDING
            else -> FramingState.GUIDING
        }
        return FramingSnapshot(
            state,
            effectiveCorrection,
            assessment.achievedAngleDeg,
            false,
            justHeld,
            captureQualityScore = qualityScore,
        )
    }

    companion object {
        const val FLOOR_MESSAGE =
            "Guidance is running slowly on this device. Line up the comic as best you can and use the shutter manually."
        const val DETECTOR_CORRECTION_ID = "detector_unavailable"
        const val DETECTOR_MESSAGE =
            "Framing guidance is unavailable on this device. Line up the comic in view and press Capture; each photo is checked after you take it."
        val TARGET_ALIGNMENT_CORRECTION =
            Correction("outside_target", "Line up the cover edges with the guide.")
        val RELIABLE_EDGE_CORRECTION =
            Correction("edge_lock", "Hold steady until all four cover edges are visible.")
        val STABILITY_CORRECTION =
            Correction("hold_steady", "Hold steady while the cover locks into place.")
        private const val UNTIMED_FRAME_INTERVAL_MS = 50L
    }
}
