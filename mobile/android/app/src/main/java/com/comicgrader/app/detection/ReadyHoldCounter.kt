package com.comicgrader.app.detection

import kotlin.math.abs

data class CaptureAcquisitionState(
    val holding: Boolean,
    val acquired: Boolean,
    val readyJustAcquired: Boolean,
)

/**
 * Document-scanner acquisition gate.
 *
 * A frame must clear the strict entry score and motion limit for a time-based
 * dwell. Once acquired, relaxed exit thresholds tolerate small hand drift
 * without allowing a different object or a materially bad pose to remain Ready.
 */
class CaptureAcquisitionGate(
    private val requiredDwellMs: Long = 700L,
    private val enterScore: Double = 0.64,
    private val exitScore: Double = 0.50,
    private val maximumEnterMotionRatio: Double = 0.050,
    private val maximumExitMotionRatio: Double = 0.100,
) {
    private var holdStartedAtMs: Long? = null
    private var acquired = false

    init {
        require(requiredDwellMs > 0L)
        require(enterScore in 0.0..1.0 && exitScore in 0.0..enterScore)
        require(maximumEnterMotionRatio > 0.0)
        require(maximumExitMotionRatio >= maximumEnterMotionRatio)
    }

    fun onFrame(
        score: Double,
        motionRatio: Double?,
        entryEligible: Boolean,
        retentionEligible: Boolean,
        timestampMs: Long,
    ): CaptureAcquisitionState {
        val boundedScore = score.coerceIn(0.0, 1.0)
        val motion = motionRatio ?: 0.0
        if (acquired) {
            if (!retentionEligible || boundedScore < exitScore || motion > maximumExitMotionRatio) {
                reset()
                return CaptureAcquisitionState(false, false, false)
            }
            return CaptureAcquisitionState(false, true, false)
        }

        if (!entryEligible || boundedScore < enterScore || motion > maximumEnterMotionRatio) {
            holdStartedAtMs = null
            return CaptureAcquisitionState(false, false, false)
        }

        val startedAt = holdStartedAtMs ?: timestampMs.also { holdStartedAtMs = it }
        if (timestampMs - startedAt < requiredDwellMs) {
            return CaptureAcquisitionState(true, false, false)
        }
        acquired = true
        return CaptureAcquisitionState(false, true, true)
    }

    fun reset() {
        holdStartedAtMs = null
        acquired = false
    }
}

/** Continuous quality score for the one selected quadrilateral. */
object CaptureQualityScorer {
    fun score(
        archetype: Archetype,
        observation: FrameObservation,
        assessment: Assessment,
    ): Double {
        val quad = observation.quad ?: return 0.0
        if (!observation.perspectiveReliable) return 0.0

        val registrationScore = observation.targetRegistration?.let { evidence ->
            val fill = 1.0 - abs((evidence.widthRatio + evidence.heightRatio) / 2.0 - 0.95) / 0.35
            val center = 1.0 - maxOf(
                evidence.centerOffsetXRatio,
                evidence.centerOffsetYRatio,
            ) / 0.12
            val corner = 1.0 - evidence.maximumCornerErrorRatio / 0.18
            (
                fill.coerceIn(0.0, 1.0) * 0.45 +
                    center.coerceIn(0.0, 1.0) * 0.35 +
                    corner.coerceIn(0.0, 1.0) * 0.20
                )
        } ?: if (observation.targetAligned) 1.0 else 0.0

        val poseScore = when (archetype) {
            Archetype.FLAT -> average(
                1.0 - abs(quad.rollDeg()) / 12.0,
                1.0 - quad.perspectiveTaper() / 0.16,
            )
            Archetype.ANGLED -> assessment.achievedAngleDeg
                ?.takeUnless { it.isNaN() }
                ?.let { 1.0 - abs(it - 30.0) / 24.0 }
                ?.coerceIn(0.0, 1.0)
                ?: 0.0
            Archetype.CENTERFOLD -> average(
                1.0 - abs(quad.rollDeg()) / 8.0,
                observation.verticalFeatureOffsetRatio
                    ?.let { 1.0 - abs(it) / 0.45 }
                    ?: 0.0,
                observation.gutterConfidence ?: 0.5,
            )
        }
        val motionScore = 1.0 - (observation.maximumCornerMotionRatio ?: 0.0) / 0.08
        return (
            registrationScore * 0.55 +
                poseScore.coerceIn(0.0, 1.0) * 0.30 +
                motionScore.coerceIn(0.0, 1.0) * 0.15
            ).coerceIn(0.0, 1.0)
    }

    fun retentionEligible(
        archetype: Archetype,
        observation: FrameObservation,
        assessment: Assessment,
    ): Boolean {
        val quad = observation.quad ?: return false
        if (!observation.perspectiveReliable) return false
        return when (archetype) {
            Archetype.FLAT ->
                abs(quad.rollDeg()) <= 7.0 && quad.perspectiveTaper() <= 0.10
            Archetype.ANGLED -> assessment.achievedAngleDeg
                ?.takeUnless { it.isNaN() }
                ?.let { abs(it - 30.0) <= 17.0 }
                ?: false
            Archetype.CENTERFOLD ->
                abs(quad.rollDeg()) <= 5.0 &&
                    observation.verticalFeatureOffsetRatio?.let { abs(it) <= 0.25 } == true
        }
    }

    private fun average(vararg values: Double): Double =
        values.sumOf { it.coerceIn(0.0, 1.0) } / values.size
}
