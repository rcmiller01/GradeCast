package com.comicgrader.app.detection

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertNull
import kotlin.test.assertTrue

// Guidance-message selection table tests, per archetype. Exactly one correction
// at a time, never a checklist (mobile/CLAUDE.md).
class GuidanceSelectionTest {

    private val flat = FlatStrategy()
    private val angled = AngledStrategy()
    private val centerfold = CenterfoldStrategy()
    private val calibration = 400.0

    private fun angledQuad(taper: Double): Quad {
        val leftHeight = 400.0
        val rightHeight = leftHeight * (1.0 - taper)
        val rightInset = (leftHeight - rightHeight) / 2.0
        return Quad(
            listOf(
                Pt(100.0, 100.0),
                Pt(500.0, 100.0 + rightInset),
                Pt(500.0, 500.0 - rightInset),
                Pt(100.0, 500.0),
            ),
        )
    }

    private fun id(a: Assessment) = a.correction?.id

    @Test
    fun flatTable() {
        val cases = listOf(
            // (frame, expected correction or null-on-ready)
            Triple("no book", null as Quad?, "no_book"),
            Triple(
                "square on",
                SyntheticQuads.flat(400.0, 560.0) as Quad?,
                null,
            ),
            Triple(
                "minor flat-slot roll",
                SyntheticQuads.flat(400.0, 560.0, rollDeg = 3.5) as Quad?,
                null,
            ),
            Triple(
                "rolled clockwise",
                SyntheticQuads.flat(400.0, 560.0, rollDeg = 12.0) as Quad?,
                "roll_cw",
            ),
            Triple(
                "rolled counter-clockwise",
                SyntheticQuads.flat(400.0, 560.0, rollDeg = -12.0) as Quad?,
                "roll_ccw",
            ),
            Triple(
                "tilted book",
                angledQuad(1.0 / 3.0) as Quad?,
                "square_on",
            ),
        )
        cases.forEach { (label, frame, expected) ->
            val assessment = flat.assess(frame, calibration)
            assertEquals(expected, id(assessment), label)
        }
    }

    @Test
    fun angledTable() {
        val cases = listOf(
            Triple("square on is a failure", SyntheticQuads.flat(400.0, 560.0) as Quad?, "tilt_book"),
            Triple("too shallow", angledQuad(0.15) as Quad?, "more_angle"),
            Triple("too steep", angledQuad(0.50) as Quad?, "less_angle"),
            Triple("in band", angledQuad(1.0 / 3.0) as Quad?, null),
            Triple("no book", null as Quad?, "no_book"),
        )
        cases.forEach { (label, frame, expected) ->
            val assessment = angled.assess(frame, calibration)
            assertEquals(expected, id(assessment), label)
        }
    }

    @Test
    fun angledWithoutFlatCalibrationDemandsCalibrationFirst() {
        // The flat shot calibrates the angled shot; without it no angle talk.
        val assessment = angled.assess(SyntheticQuads.angled(400.0, 560.0, 30.0), null)
        assertEquals("needs_calibration", id(assessment))
    }

    @Test
    fun readyAssessmentsCarryNoCorrectionAndAnAchievedAngle() {
        val assessment = angled.assess(angledQuad((1.0 / 3.0) * (32.0 / 30.0)), calibration)
        assertNull(assessment.correction)
        assertTrue(assessment.readyNow)
        assertEquals(32.0, assessment.achievedAngleDeg!!, 1.5)
    }

    @Test
    fun centerfoldRequiresAVisibleCenteredGutter() {
        val quad = SyntheticQuads.flat(560.0, 400.0)
        val missing = centerfold.assess(FrameObservation(quad, 16.0), null)
        assertEquals("show_gutter", id(missing))

        val high = centerfold.assess(FrameObservation(quad, 16.0, -0.35), null)
        assertEquals("gutter_high", id(high))

        val low = centerfold.assess(FrameObservation(quad, 16.0, 0.35), null)
        assertEquals("gutter_low", id(low))

        val ready = centerfold.assess(FrameObservation(quad, 16.0, 0.05), null)
        assertNull(ready.correction)
        assertTrue(ready.readyNow)
    }
}
