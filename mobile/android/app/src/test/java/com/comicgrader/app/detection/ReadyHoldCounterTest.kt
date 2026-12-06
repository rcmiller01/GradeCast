package com.comicgrader.app.detection

import kotlin.test.Test
import kotlin.test.assertFalse
import kotlin.test.assertTrue

class CaptureAcquisitionGateTest {

    @Test
    fun strictEntryRequiresTheFullTimeBasedDwell() {
        val gate = CaptureAcquisitionGate(requiredDwellMs = 700L)

        val first = gate.onFrame(0.95, 0.0, true, true, timestampMs = 1_000L)
        val early = gate.onFrame(0.95, 0.0, true, true, timestampMs = 1_699L)
        val ready = gate.onFrame(0.95, 0.0, true, true, timestampMs = 1_700L)

        assertTrue(first.holding)
        assertTrue(early.holding)
        assertFalse(early.acquired)
        assertTrue(ready.acquired)
        assertTrue(ready.readyJustAcquired)
    }

    @Test
    fun scoreBelowEntryRestartsTheDwell() {
        val gate = CaptureAcquisitionGate(requiredDwellMs = 500L)
        gate.onFrame(0.95, 0.0, true, true, 0L)
        gate.onFrame(0.55, 0.0, true, true, 400L)

        assertFalse(gate.onFrame(0.95, 0.0, true, true, 700L).acquired)
        assertTrue(gate.onFrame(0.95, 0.0, true, true, 1_200L).acquired)
    }

    @Test
    fun relaxedExitThresholdToleratesSmallDriftAfterAcquisition() {
        val gate = CaptureAcquisitionGate(requiredDwellMs = 100L)
        gate.onFrame(0.95, 0.0, true, true, 0L)
        assertTrue(gate.onFrame(0.95, 0.0, true, true, 100L).acquired)

        val retained = gate.onFrame(
            score = 0.70,
            motionRatio = 0.06,
            entryEligible = false,
            retentionEligible = true,
            timestampMs = 150L,
        )
        assertTrue(retained.acquired)
        assertFalse(retained.readyJustAcquired)
    }

    @Test
    fun grossMotionOrExitScoreLossReleasesReady() {
        val motionGate = CaptureAcquisitionGate(requiredDwellMs = 100L)
        motionGate.onFrame(0.95, 0.0, true, true, 0L)
        motionGate.onFrame(0.95, 0.0, true, true, 100L)
        assertFalse(motionGate.onFrame(0.90, 0.11, true, true, 150L).acquired)

        val scoreGate = CaptureAcquisitionGate(requiredDwellMs = 100L)
        scoreGate.onFrame(0.95, 0.0, true, true, 0L)
        scoreGate.onFrame(0.95, 0.0, true, true, 100L)
        assertFalse(scoreGate.onFrame(0.49, 0.0, true, true, 150L).acquired)
    }

    @Test
    fun excessiveMotionCannotStartAcquisition() {
        val gate = CaptureAcquisitionGate(requiredDwellMs = 100L)
        assertFalse(gate.onFrame(0.95, 0.06, true, true, 0L).holding)
    }
}
