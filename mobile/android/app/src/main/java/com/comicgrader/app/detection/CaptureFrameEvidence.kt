package com.comicgrader.app.detection

import java.util.Locale

/** Debug-only per-frame evidence used to tune physical capture behavior. */
data class CaptureFrameEvidence(
    val slotId: String?,
    val candidateSource: LuminanceDetectionSource?,
    val targetRegistration: TargetRegistrationEvidence?,
    val rollDeg: Double?,
    val perspectiveTaper: Double?,
    val achievedAngleDeg: Double?,
    val maximumCornerMotionRatio: Double?,
    val gutterOffsetRatio: Double?,
    val gutterConfidence: Double?,
    val correctionId: String?,
    val state: FramingState,
    val captureQualityScore: Double,
    val frameDurationMs: Double,
    val perspectiveReliable: Boolean,
) {
    fun toLogLine(): String = listOf(
        "slot=${slotId ?: "none"}",
        "source=${candidateSource?.name ?: "none"}",
        "aligned=${targetRegistration?.aligned ?: false}",
        "fill=${format(targetRegistration?.widthRatio)}/${format(targetRegistration?.heightRatio)}",
        "center=${format(targetRegistration?.centerOffsetXRatio)}/${format(targetRegistration?.centerOffsetYRatio)}",
        "corner=${format(targetRegistration?.maximumCornerErrorRatio)}",
        "roll=${format(rollDeg)}",
        "taper=${format(perspectiveTaper)}",
        "angle=${format(achievedAngleDeg)}",
        "motion=${format(maximumCornerMotionRatio)}",
        "gutter=${format(gutterOffsetRatio)}",
        "gutter_conf=${format(gutterConfidence)}",
        "correction=${correctionId ?: "none"}",
        "state=$state",
        "score=${format(captureQualityScore)}",
        "frame_ms=${format(frameDurationMs)}",
        "reliable=$perspectiveReliable",
    ).joinToString(" ")

    private fun format(value: Double?): String =
        value?.let { String.format(Locale.US, "%.4f", it) } ?: "none"
}
