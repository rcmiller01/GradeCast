package com.comicgrader.app.detection

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertIs
import kotlin.test.assertTrue

// Classification and angle-estimation tests over synthetic quads generated at
// known angles (ticket 07 test plan).
class QuadClassifierTest {

    private val calibration = 400.0

    @Test
    fun squareOnRectangleClassifiesFlat() {
        val quad = SyntheticQuads.flat(widthPx = 400.0, heightPx = 560.0)
        assertIs<QuadClassification.Flat>(QuadClassifier.classify(quad, calibration))
    }

    @Test
    fun flatClassificationReportsSmallRollForTheStrategyGate() {
        val quad = SyntheticQuads.flat(400.0, 560.0, rollDeg = 2.0)
        val result = QuadClassifier.classify(quad, calibration)
        assertIs<QuadClassification.Flat>(result)
        assertEquals(2.0, result.rollDeg, 0.5)
    }

    @Test
    fun tiltedTrapezoidClassifiesAngled() {
        val quad = SyntheticQuads.angled(fullWidthPx = calibration, heightPx = 560.0, angleDeg = 30.0)
        val result = QuadClassifier.classify(quad, calibration)
        assertIs<QuadClassification.Angled>(result)
        assertEquals(30.0, result.angleDeg, 2.0)
    }

    @Test
    fun angleEstimationHoldsAcrossTheTargetBand() {
        // The band is 30 deg +/- 10; every generated angle must estimate within
        // a tight tolerance of its true value.
        var angle = 15.0
        while (angle <= 45.0) {
            val quad = SyntheticQuads.angled(calibration, 560.0, angle)
            val estimated = QuadClassifier.classify(quad, calibration)
            assertIs<QuadClassification.Angled>(estimated)
            assertEquals(angle, estimated.angleDeg, 1.5, "at $angle deg")
            angle += 5.0
        }
    }

    @Test
    fun bandMembershipMatchesSpec() {
        assertTrue(QuadClassifier.angleInBand(18.0))
        assertTrue(QuadClassifier.angleInBand(30.0))
        assertTrue(QuadClassifier.angleInBand(42.0))
        assertFalse(QuadClassifier.angleInBand(17.0))
        assertFalse(QuadClassifier.angleInBand(43.0))
    }

    @Test
    fun nonConvexOrTinyShapesAreNone() {
        val bowtie = Quad(
            listOf(Pt(0.0, 0.0), Pt(100.0, 100.0), Pt(100.0, 0.0), Pt(0.0, 100.0)),
        )
        assertIs<QuadClassification.None>(QuadClassifier.classify(bowtie, calibration))
        assertIs<QuadClassification.None>(QuadClassifier.classify(null, calibration))
    }

    @Test
    fun ambiguousMidTaperIsNoneSoJitterCannotFlapArchetypes() {
        // Taper between FLAT_MAX_TAPER and ANGLED_MIN_TAPER is hysteresis.
        // Top width 420, bottom width 380: taper 0.095, inside the band.
        val quad = Quad(
            listOf(Pt(110.0, 60.0), Pt(530.0, 60.0), Pt(510.0, 420.0), Pt(130.0, 420.0)),
        )
        assertIs<QuadClassification.None>(QuadClassifier.classify(quad, calibration))
    }

    @Test
    fun mildDetectorTaperStillClassifiesFlat() {
        // Top width 420, bottom width 402: taper 0.0429. The real-cover
        // detector reports this range for a reference photo near 2% taper.
        val quad = Quad(
            listOf(Pt(110.0, 60.0), Pt(530.0, 60.0), Pt(521.0, 420.0), Pt(119.0, 420.0)),
        )

        assertIs<QuadClassification.Flat>(QuadClassifier.classify(quad, calibration))
    }

    @Test
    fun uncalibratedTrapezoidYieldsAnglelessAngled() {
        val quad = SyntheticQuads.angled(calibration, 560.0, 30.0)
        val result = QuadClassifier.classify(quad, null)
        assertIs<QuadClassification.Angled>(result)
        assertFalse(result.angleDeg.isFinite())
    }

    @Test
    fun longLeftSpineAndShortRightEdgeClassifiesAngled() {
        val quad = Quad(
            listOf(
                Pt(100.0, 60.0),
                Pt(500.0, 130.0),
                Pt(500.0, 410.0),
                Pt(100.0, 480.0),
            ),
        )

        assertEquals(1.0 / 3.0, quad.sideTaper(), 0.01)
        assertIs<QuadClassification.Angled>(QuadClassifier.classify(quad, null))
    }
}
