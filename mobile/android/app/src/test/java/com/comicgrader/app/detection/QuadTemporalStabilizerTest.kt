package com.comicgrader.app.detection

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertTrue

class QuadTemporalStabilizerTest {

    @Test
    fun rollingMedianRejectsCornerQuantizationOutliers() {
        val stabilizer = QuadTemporalStabilizer(windowSize = 5)
        val stable = SyntheticQuads.flat(400.0, 560.0)
        val outlier = Quad(
            listOf(
                Pt(stable.topLeft.x + 40.0, stable.topLeft.y - 35.0),
                Pt(stable.topRight.x - 15.0, stable.topRight.y + 30.0),
                stable.bottomRight,
                stable.bottomLeft,
            ),
        )

        stabilizer.onReliableFrame(stable)
        stabilizer.onReliableFrame(outlier)
        stabilizer.onReliableFrame(stable)
        stabilizer.onReliableFrame(outlier)
        val result = stabilizer.onReliableFrame(stable)

        assertEquals(stable, result)
        assertEquals(0.0, result.taper(), 0.001)
        assertEquals(0.0, result.rollDeg(), 0.001)
    }

    @Test
    fun sustainedPoseChangeReplacesTheOldWindow() {
        val stabilizer = QuadTemporalStabilizer(windowSize = 7)
        val flat = SyntheticQuads.flat(400.0, 560.0)
        val angled = SyntheticQuads.angled(400.0, 560.0, 30.0)
        repeat(7) { stabilizer.onReliableFrame(flat) }

        var result = flat
        repeat(7) { result = stabilizer.onReliableFrame(angled) }

        assertTrue(result.taper() > QuadClassifier.ANGLED_MIN_TAPER)
    }

    @Test
    fun resetDropsPreviousPose() {
        val stabilizer = QuadTemporalStabilizer(windowSize = 7)
        repeat(7) { stabilizer.onReliableFrame(SyntheticQuads.flat(400.0, 560.0)) }
        stabilizer.reset()
        val angled = SyntheticQuads.angled(400.0, 560.0, 30.0)

        assertEquals(angled, stabilizer.onReliableFrame(angled))
    }

    @Test
    fun reportsNormalizedRawCornerMotionBetweenFrames() {
        val stabilizer = QuadTemporalStabilizer(windowSize = 5)
        val first = SyntheticQuads.flat(400.0, 560.0)
        val shifted = SyntheticQuads.flat(400.0, 560.0, cx = 340.0)

        assertEquals(0.0, stabilizer.onReliableFrameWithEvidence(first).maximumCornerMotionRatio)
        assertEquals(
            0.05,
            stabilizer.onReliableFrameWithEvidence(shifted).maximumCornerMotionRatio,
            0.001,
        )
    }
}
