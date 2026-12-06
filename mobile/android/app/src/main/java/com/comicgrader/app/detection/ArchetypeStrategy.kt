package com.comicgrader.app.detection

// Per-archetype strategy contract. Flat, angled, and centerfold guidance share
// this seam; the current mobile-v1 plan carries spine evidence in angled views.

/** One guidance correction. Exactly one is ever shown at a time. */
data class Correction(
    val id: String,
    val message: String,
)

/** Result of one strategy's assessment of a frame. */
data class Assessment(
    val classification: QuadClassification,
    /** The single highest-priority correction, or null when nothing to fix. */
    val correction: Correction?,
    val achievedAngleDeg: Double? = null,
    val readyNow: Boolean = false,
)

interface ArchetypeStrategy {
    val archetype: Archetype

    fun assess(quad: Quad?, calibratedFullWidthPx: Double?): Assessment

    /** Structural-feature-aware path; flat and angled need only the quad. */
    fun assess(observation: FrameObservation, calibratedFullWidthPx: Double?): Assessment =
        assess(observation.quad, calibratedFullWidthPx)
}

class FlatStrategy : ArchetypeStrategy {
    override val archetype = Archetype.FLAT

    override fun assess(quad: Quad?, calibratedFullWidthPx: Double?): Assessment {
        return when (val c = QuadClassifier.classify(quad)) {
            is QuadClassification.Flat -> {
                val roll = c.rollDeg
                when {
                    Math.abs(roll) > QuadClassifier.MAX_FLAT_ROLL_DEG ->
                        Assessment(
                            c,
                            if (roll > 0) CORRECTION_ROLL_CW else CORRECTION_ROLL_CCW,
                            roll,
                        )

                    else -> Assessment(c, null, roll, readyNow = true)
                }
            }

            is QuadClassification.Angled ->
                // A tilted book does not satisfy the flat slot.
                Assessment(c, CORRECTION_SQUARE_ON)

            else -> Assessment(c, CORRECTION_NO_BOOK)
        }
    }

    companion object {
        val CORRECTION_NO_BOOK = Correction("no_book", "Hold the comic fully in frame.")
        val CORRECTION_SQUARE_ON = Correction("square_on", "Square the phone up to the cover.")
        val CORRECTION_ROLL_CW = Correction("roll_cw", "Rotate slightly counter-clockwise.")
        val CORRECTION_ROLL_CCW = Correction("roll_ccw", "Rotate slightly clockwise.")
    }
}

class AngledStrategy(
    private val targetDeg: Double = 30.0,
    private val toleranceDeg: Double = 12.0,
    private val targetTaper: Double = 1.0 / 3.0,
) : ArchetypeStrategy {
    override val archetype = Archetype.ANGLED

    override fun assess(quad: Quad?, calibratedFullWidthPx: Double?): Assessment {
        if (calibratedFullWidthPx == null) {
            // The flat shot calibrates this one; without it we cannot judge angle.
            val shape = QuadClassifier.classify(quad)
            val correction = when (shape) {
                is QuadClassification.None -> FlatStrategy.CORRECTION_NO_BOOK
                else -> CORRECTION_NEEDS_CALIBRATION
            }
            return Assessment(shape, correction)
        }
        return when (val shape = QuadClassifier.classify(quad)) {
            // Square-on is a FAILURE for angled (mobile/CLAUDE.md).
            is QuadClassification.Flat -> Assessment(shape, CORRECTION_TILT_BOOK)
            is QuadClassification.SquareOnForAngled -> Assessment(shape, CORRECTION_TILT_BOOK)
            is QuadClassification.None -> Assessment(shape, FlatStrategy.CORRECTION_NO_BOOK)
            is QuadClassification.Angled -> {
                // The angled view is rotated landscape relative to the flat
                // view, so pixel width is no longer the same physical book
                // dimension and cannot be divided by flat-shot width. Use the
                // converging-edge perspective encoded by the reference guide;
                // target registration remains the final spatial gate.
                val angle = targetDeg * ((quad?.perspectiveTaper() ?: 0.0) / targetTaper)
                val c = QuadClassification.Angled(angle)
                if (!QuadClassifier.angleInBand(angle, targetDeg, toleranceDeg)) {
                    val tooShallow = angle < targetDeg
                    Assessment(
                        c,
                        if (tooShallow) CORRECTION_MORE_ANGLE else CORRECTION_LESS_ANGLE,
                        angle,
                    )
                } else {
                    Assessment(c, null, angle, readyNow = true)
                }
            }
        }
    }

    companion object {
        val CORRECTION_TILT_BOOK =
            Correction("tilt_book", "Tilt the top of the comic away from you.")
        val CORRECTION_MORE_ANGLE = Correction("more_angle", "Tip it further, closer to 30 degrees.")
        val CORRECTION_LESS_ANGLE = Correction("less_angle", "Ease off the tilt, back toward 30 degrees.")
        val CORRECTION_NEEDS_CALIBRATION =
            Correction("needs_calibration", "Take the flat front shot first so angles can be measured.")
    }
}

/**
 * Centerfold guidance: the open-book outline must be square to the camera and
 * the strongest internal horizontal feature in the rotated guide, normally
 * the gutter/staple line, must remain near the center of the detected book.
 */
class CenterfoldStrategy(
    private val maximumGutterOffsetRatio: Double = 0.18,
) : ArchetypeStrategy {
    override val archetype = Archetype.CENTERFOLD

    init {
        require(maximumGutterOffsetRatio in 0.05..0.50)
    }

    override fun assess(quad: Quad?, calibratedFullWidthPx: Double?): Assessment =
        assess(FrameObservation(quad, frameDurationMs = 0.0), calibratedFullWidthPx)

    override fun assess(observation: FrameObservation, calibratedFullWidthPx: Double?): Assessment {
        return when (val classification = QuadClassifier.classify(observation.quad)) {
            is QuadClassification.None -> Assessment(classification, FlatStrategy.CORRECTION_NO_BOOK)
            is QuadClassification.Angled,
            is QuadClassification.SquareOnForAngled ->
                Assessment(classification, CORRECTION_SQUARE_ON)

            is QuadClassification.Flat -> {
                when {
                    kotlin.math.abs(classification.rollDeg) > QuadClassifier.MAX_CENTERFOLD_ROLL_DEG ->
                        Assessment(
                            classification,
                            if (classification.rollDeg > 0) {
                                FlatStrategy.CORRECTION_ROLL_CW
                            } else {
                                FlatStrategy.CORRECTION_ROLL_CCW
                            },
                        )

                    observation.verticalFeatureOffsetRatio == null ->
                        Assessment(classification, CORRECTION_SHOW_GUTTER)

                    observation.verticalFeatureOffsetRatio < -maximumGutterOffsetRatio ->
                        Assessment(classification, CORRECTION_MOVE_DOWN)

                    observation.verticalFeatureOffsetRatio > maximumGutterOffsetRatio ->
                        Assessment(classification, CORRECTION_MOVE_UP)

                    else -> Assessment(classification, null, readyNow = true)
                }
            }
        }
    }

    companion object {
        val CORRECTION_SQUARE_ON =
            Correction("centerfold_square_on", "Hold the phone level over the open centerfold.")
        val CORRECTION_SHOW_GUTTER =
            Correction("show_gutter", "Frame the center gutter and staples clearly.")
        val CORRECTION_MOVE_DOWN =
            Correction("gutter_high", "Move the open book slightly down.")
        val CORRECTION_MOVE_UP =
            Correction("gutter_low", "Move the open book slightly up.")
    }
}
