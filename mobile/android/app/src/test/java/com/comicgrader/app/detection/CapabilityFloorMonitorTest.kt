package com.comicgrader.app.detection

import kotlin.test.Test
import kotlin.test.assertFalse
import kotlin.test.assertTrue

// Capability floor verified by simulated throttled frames (PRD: synthetic
// throttling verifies the floor; no hardware needed).
class CapabilityFloorMonitorTest {

    private fun monitor() = CapabilityFloorMonitor(
        windowFrames = 10,
        slowFrameThresholdMs = 50.0,
        minSlowFramesInWindow = 8,
    )

    @Test
    fun fastFramesNeverTripTheFloor() {
        val floor = monitor()
        repeat(20) { assertFalse(floor.onFrameDuration(16.0)) }
    }

    @Test
    fun sustainedSlowFramesTripTheFloor() {
        val floor = monitor()
        repeat(9) { floor.onFrameDuration(120.0) }
        assertFalse(floor.isActive(), "window not yet full")
        assertTrue(floor.onFrameDuration(120.0), "full slow window trips the floor")
    }

    @Test
    fun isolatedSlowFramesDoNotTripTheFloor() {
        val floor = monitor()
        repeat(8) { floor.onFrameDuration(16.0) }
        repeat(2) { floor.onFrameDuration(200.0) }
        assertFalse(floor.isActive())
    }

    @Test
    fun recoveringFastFramesClearTheFloor() {
        val floor = monitor()
        repeat(10) { floor.onFrameDuration(120.0) }
        assertTrue(floor.isActive())
        repeat(10) { floor.onFrameDuration(12.0) }
        assertFalse(floor.isActive())
    }
}
