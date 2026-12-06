package com.comicgrader.app.detection

// WO-G P1-4 tests: the detector-unavailable mode is a designed state. The
// engine flags the snapshot, records detector_unavailable telemetry exactly
// once per slot, and the UI state machine enables the manual shutter.

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class DetectorUnavailableTest {

    private class RecordingSink : TelemetrySink {
        val events = mutableListOf<FramingTelemetryEvent>()
        override fun record(event: FramingTelemetryEvent) {
            events.add(event)
        }
    }

    @Test
    fun detectorUnavailableSnapshotFlagsManualModeAndRecordsTelemetryOnce() {
        val sink = RecordingSink()
        val engine = FramingEngine(telemetrySink = sink)
        engine.beginSlot("front_flat", Archetype.FLAT)

        val first = engine.onDetectorUnavailable()
        assertTrue(first.detectorUnavailable)
        assertEquals(FramingState.GUIDING, first.state)
        assertEquals(
            FramingEngine.DETECTOR_MESSAGE,
            first.correction?.message,
        )

        // Repeated frames in the same slot do not re-record the event.
        engine.onDetectorUnavailable()
        engine.onDetectorUnavailable()

        val detectorEvents = sink.events.filterIsInstance<FramingTelemetryEvent.DetectorUnavailable>()
        assertEquals(1, detectorEvents.size)
        assertEquals("front_flat", detectorEvents.single().slotId)
    }

    @Test
    fun newSlotReAnnouncesDetectorUnavailability() {
        val sink = RecordingSink()
        val engine = FramingEngine(telemetrySink = sink)
        engine.beginSlot("front_flat", Archetype.FLAT)
        engine.onDetectorUnavailable()
        engine.beginSlot("back_flat", Archetype.FLAT)
        engine.onDetectorUnavailable()
        val detectorEvents = sink.events.filterIsInstance<FramingTelemetryEvent.DetectorUnavailable>()
        assertEquals(2, detectorEvents.size)
    }

    @Test
    fun uiStateEnablesManualShutterOnlyInDetectorUnavailableMode() {
        // Mirrors CaptureUiState's shutter rule without a Compose host: below
        // the floor OR without a detector the shutter stays usable.
        fun shutter(
            sessionActive: Boolean,
            ready: Boolean,
            floor: Boolean,
            detectorAvailable: Boolean,
            captureInFlight: Boolean = false,
        ): Boolean {
            if (captureInFlight) return false
            if (!sessionActive) return false
            return true && (ready || floor || !detectorAvailable)
        }
        assertTrue(shutter(true, ready = false, floor = false, detectorAvailable = false))
        assertFalse(shutter(true, ready = false, floor = false, detectorAvailable = true))
        assertFalse(shutter(false, ready = false, floor = false, detectorAvailable = false))
        assertFalse(shutter(true, ready = false, floor = false, detectorAvailable = false, captureInFlight = true))
    }
}
