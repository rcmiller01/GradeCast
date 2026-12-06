package com.comicgrader.app.detection

// Classification of a detected quad into capture archetypes plus attitude
// (angle) estimation. Attitude-only guidance: the numbers here drive messages,
// never grades.

enum class Archetype { FLAT, ANGLED, CENTERFOLD }

/** What the classifier concluded about one frame's quad. */
sealed class QuadClassification {
    /** Convex, rectangle-like, square-on. */
    data class Flat(val rollDeg: Double) : QuadClassification()

    /** Trapezoid from a tilted book; [angleDeg] is the estimated tilt. */
    data class Angled(val angleDeg: Double) : QuadClassification()

    /** Square-on outline seen while the slot expects an angled shot. */
    data object SquareOnForAngled : QuadClassification()

    /** No usable book outline: degenerate, non-convex, or too ambiguous. */
    data object None : QuadClassification()
}

object QuadClassifier {

    // Thresholds. Taper below FLAT_MAX_TAPER reads as square-on; between that
    // and ANGLED_MIN_TAPER is a hysteresis band classified as None so jitter
    // cannot flap between archetypes frame to frame.
    // Guided-edge measurements on a hand-held phone carry several percent of
    // apparent taper even when a real comic is square-on. Keep that detector
    // noise in the flat lane; deliberate angled shots remain well beyond this
    // small hysteresis band.
    const val FLAT_MAX_TAPER = 0.085
    const val ANGLED_MIN_TAPER = 0.110
    const val MAX_FLAT_ROLL_DEG = 4.0
    const val MAX_CENTERFOLD_ROLL_DEG = 3.0
    const val MIN_CORNER_AREA = 2000.0

    /**
     * Classify [quad]. [calibratedFullWidthPx] is the mean width this book
     * measured square-on in the flat calibration shot; null until calibrated.
     */
    fun classify(quad: Quad?, calibratedFullWidthPx: Double? = null): QuadClassification {
        if (quad == null || !quad.isConvex() || quad.area() < MIN_CORNER_AREA) {
            return QuadClassification.None
        }
        val taper = quad.perspectiveTaper()
        val roll = quad.rollDeg()
        if (taper <= FLAT_MAX_TAPER) {
            return QuadClassification.Flat(roll)
        }
        if (taper < ANGLED_MIN_TAPER) {
            return QuadClassification.None
        }
        if (calibratedFullWidthPx == null || calibratedFullWidthPx <= 0.0) {
            // Trapezoid shape but no calibration to convert it into an angle.
            return QuadClassification.Angled(Double.NaN)
        }
        return QuadClassification.Angled(estimateTiltDeg(quad, calibratedFullWidthPx))
    }

    /**
     * The flat shot calibrates the angled shot (mobile/CLAUDE.md): the same
     * book measured square-on has mean width k = fW/d; tilted by theta about
     * its vertical axis the projected mean width is k * cos(theta). Invert.
     */
    fun estimateTiltDeg(quad: Quad, calibratedFullWidthPx: Double): Double {
        val ratio = (quad.meanWidth() / calibratedFullWidthPx).coerceIn(-1.0, 1.0)
        return Math.toDegrees(Math.acos(ratio))
    }

    /** True when [angleDeg] is inside the 30 deg +/- 12 deg target band. */
    fun angleInBand(angleDeg: Double, targetDeg: Double = 30.0, toleranceDeg: Double = 12.0): Boolean =
        !angleDeg.isNaN() && Math.abs(angleDeg - targetDeg) <= toleranceDeg
}
