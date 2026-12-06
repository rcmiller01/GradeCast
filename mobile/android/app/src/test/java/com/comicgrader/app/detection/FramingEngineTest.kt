package com.comicgrader.app.detection

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertIs
import kotlin.test.assertNull
import kotlin.test.assertTrue

// End-to-end pipeline tests over synthetic frames, including telemetry capture.
class FramingEngineTest {

    private fun landscapeAngledQuad(taper: Double = 1.0 / 3.0): Quad {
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

    private class RecordingSink : TelemetrySink {
        val events = mutableListOf<FramingTelemetryEvent>()
        override fun record(event: FramingTelemetryEvent) {
            events.add(event)
        }
    }

    private fun engine(sink: RecordingSink, clock: () -> Long = { 0L }) =
        FramingEngine(telemetrySink = sink, clockMs = clock)

    private fun holdReady(
        engine: FramingEngine,
        observation: FrameObservation,
    ): FramingSnapshot {
        var snapshot = engine.onFrame(observation)
        repeat(14) { snapshot = engine.onFrame(observation) }
        return snapshot
    }

    @Test
    fun readyHoldsAcrossConsecutiveGoodFramesAndEmitsTelemetry() {
        val sink = RecordingSink()
        var now = 1_000L
        val e = engine(sink) { now }
        e.beginSlot("front_flat", Archetype.FLAT)
        val quad = SyntheticQuads.flat(400.0, 560.0)
        val observation = FrameObservation(quad, 16.0)
        var snapshot = e.onFrame(observation)
        assertEquals(FramingState.HOLDING, snapshot.state)
        repeat(13) { snapshot = e.onFrame(observation) }
        assertFalse(snapshot.readyJustHeld)
        now += 900
        snapshot = e.onFrame(observation)
        assertTrue(snapshot.readyJustHeld)
        assertEquals(FramingState.READY, snapshot.state)
        assertNull(snapshot.correction)

        val ready = sink.events.filterIsInstance<FramingTelemetryEvent.ReadyReached>().single()
        assertEquals("front_flat", ready.slotId)
        assertEquals(0.0, ready.achievedAngleDeg!!, 1.0)
        assertEquals(900L, ready.timeToReadyMs)
    }

    @Test
    fun flatReadyCalibratesAngledAttitude() {
        val sink = RecordingSink()
        val e = engine(sink)
        e.beginSlot("front_flat", Archetype.FLAT)
        val flatQuad = SyntheticQuads.flat(400.0, 560.0)
        holdReady(e, FrameObservation(flatQuad, 16.0))
        assertEquals(400.0, e.calibrationWidthPx()!!, 1.0)

        // Switch to the angled slot: a 30 deg trapezoid measured against the
        // calibration from the flat shot must reach Ready without corrections.
        e.beginSlot("front_angled", Archetype.ANGLED)
        val tilted = landscapeAngledQuad()
        val observation = FrameObservation(tilted, 16.0)
        var snapshot = e.onFrame(observation)
        assertNull(snapshot.correction)
        repeat(14) { snapshot = e.onFrame(observation) }
        assertTrue(snapshot.readyJustHeld)
        assertEquals(30.0, snapshot.achievedAngleDeg!!, 1.5)
    }

    @Test
    fun uncalibratedAngledSlotAsksForTheFlatShotFirst() {
        val e = engine(RecordingSink())
        e.beginSlot("front_angled", Archetype.ANGLED)
        val snapshot = e.onFrame(FrameObservation(SyntheticQuads.angled(400.0, 560.0, 30.0), 16.0))
        assertEquals("needs_calibration", snapshot.correction?.id)
    }

    @Test
    fun holdResetsWhenFramesTurnBadMidStreak() {
        val e = engine(RecordingSink())
        e.beginSlot("front_flat", Archetype.FLAT)
        val good = FrameObservation(SyntheticQuads.flat(400.0, 560.0), 16.0)
        repeat(14) { e.onFrame(good) }
        e.onFrame(FrameObservation(null, 16.0))
        var snapshot = e.onFrame(good)
        assertFalse(snapshot.readyJustHeld)
        repeat(14) { snapshot = e.onFrame(good) }
        assertTrue(snapshot.readyJustHeld)
    }

    @Test
    fun offTargetRectangleCannotCompleteReadyHold() {
        val e = engine(RecordingSink())
        e.beginSlot("front_flat", Archetype.FLAT)
        val rectangle = SyntheticQuads.flat(400.0, 560.0)

        var snapshot = e.onFrame(
            FrameObservation(rectangle, 16.0, targetAligned = false),
        )
        repeat(6) {
            snapshot = e.onFrame(
                FrameObservation(rectangle, 16.0, targetAligned = false),
            )
        }

        assertEquals(FramingState.GUIDING, snapshot.state)
        assertFalse(snapshot.readyJustHeld)
        assertEquals("outside_target", snapshot.correction?.id)
    }

    @Test
    fun visiblyRotatedFlatViewCannotCompleteReadyHold() {
        val e = engine(RecordingSink())
        e.beginSlot("front_flat", Archetype.FLAT)
        val rotated = SyntheticQuads.flat(400.0, 560.0, rollDeg = 5.0)

        var snapshot = e.onFrame(FrameObservation(rotated, 16.0))
        repeat(6) { snapshot = e.onFrame(FrameObservation(rotated, 16.0)) }

        assertEquals(FramingState.GUIDING, snapshot.state)
        assertFalse(snapshot.readyJustHeld)
        assertEquals("roll_cw", snapshot.correction?.id)
    }

    @Test
    fun rotationCorrectionPrecedesFrameAlignmentCorrection() {
        val e = engine(RecordingSink())
        e.beginSlot("front_flat", Archetype.FLAT)
        val snapshot = e.onFrame(
            FrameObservation(
                quad = SyntheticQuads.flat(400.0, 560.0, rollDeg = -6.0),
                frameDurationMs = 16.0,
                targetAligned = false,
            ),
        )

        assertEquals("roll_ccw", snapshot.correction?.id)
        assertEquals("Rotate slightly clockwise.", snapshot.correction?.message)
        assertFalse(snapshot.readyJustHeld)
    }

    @Test
    fun clearlyAngledPerspectiveCannotCompleteFlatReadyHold() {
        val e = engine(RecordingSink())
        e.beginSlot("front_flat", Archetype.FLAT)
        val tilted = SyntheticQuads.angled(400.0, 560.0, angleDeg = 8.0)

        var snapshot = e.onFrame(FrameObservation(tilted, 16.0))
        repeat(6) { snapshot = e.onFrame(FrameObservation(tilted, 16.0)) }

        assertEquals(FramingState.GUIDING, snapshot.state)
        assertFalse(snapshot.readyJustHeld)
        assertEquals("square_on", snapshot.correction?.id)
    }

    @Test
    fun componentFallbackCannotCompleteFlatReadyHold() {
        val sink = RecordingSink()
        val e = engine(sink)
        e.beginSlot("front_flat", Archetype.FLAT)
        val fallbackRectangle = FrameObservation(
            quad = SyntheticQuads.flat(400.0, 560.0),
            frameDurationMs = 16.0,
            perspectiveReliable = false,
        )

        var snapshot = e.onFrame(fallbackRectangle)
        repeat(30) { snapshot = e.onFrame(fallbackRectangle) }

        assertEquals(FramingState.GUIDING, snapshot.state)
        assertFalse(snapshot.readyJustHeld)
        assertEquals("edge_lock", snapshot.correction?.id)
        assertTrue(sink.events.none { it is FramingTelemetryEvent.ReadyReached })
    }

    @Test
    fun correctionTelemetryRecordsEachDistinctFiring() {
        val sink = RecordingSink()
        val e = engine(sink)
        e.beginSlot("front_flat", Archetype.FLAT)
        e.onFrame(FrameObservation(null, 16.0))
        e.onFrame(FrameObservation(null, 16.0)) // same correction repeated
        e.onFrame(
            FrameObservation(SyntheticQuads.flat(400.0, 560.0, rollDeg = 12.0), 16.0),
        )
        val fired = sink.events.filterIsInstance<FramingTelemetryEvent.CorrectionFired>()
        assertEquals(listOf("no_book", "roll_cw"), fired.map { it.correctionId })
        assertEquals(12.0, fired.last().rollDeg!!, 0.5)
        assertEquals(0.0, fired.last().taper!!, 0.001)
        assertTrue(fired.last().targetAligned!!)
        assertTrue(fired.last().perspectiveReliable!!)
    }

    @Test
    fun capabilityFloorDegradesGuidanceAndBlocksAutoReady() {
        val sink = RecordingSink()
        val e = engine(sink)
        e.beginSlot("front_flat", Archetype.FLAT)
        // Simulated throttling: sustained slow frames trip the floor. The
        // quads are absent so no Ready streak builds during the slow window.
        var snapshot = e.onFrame(FrameObservation(null, 120.0))
        repeat(9) { snapshot = e.onFrame(FrameObservation(null, 120.0)) }
        assertTrue(snapshot.capabilityFloorActive)
        assertEquals(FramingEngine.FLOOR_MESSAGE, snapshot.correction?.message)
        assertFalse(snapshot.readyJustHeld)
        assertIs<FramingTelemetryEvent.CapabilityFloorTripped>(sink.events.last())

        // Recovery: fast frames clear the floor and the hold can complete.
        var fired = false
        repeat(25) {
            snapshot = e.onFrame(FrameObservation(SyntheticQuads.flat(400.0, 560.0), 12.0))
            fired = fired || snapshot.readyJustHeld
        }
        assertTrue(fired)
    }

    @Test
    fun noActiveSessionYieldsIdleSnapshot() {
        val e = engine(RecordingSink())
        assertEquals(FramingSnapshot.IDLE, e.onFrame(FrameObservation(null, 16.0)))
    }
}
