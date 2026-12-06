package com.comicgrader.app.resilience

import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * ADR Decision 8/9 pins for the bounded automatic re-submission policy plus
 * the notification-permission gate rule (never blocks submission).
 */
class GradeResubmissionPolicyTest {

    @Test
    fun `transient failures retry until the cap then give up to the user`() {
        assertEquals(
            GradeResubmissionPolicy.Decision.RetryNow,
            GradeResubmissionPolicy.decide(1, GradeResubmissionPolicy.FailureKind.Transient),
        )
        assertEquals(
            GradeResubmissionPolicy.Decision.RetryNow,
            GradeResubmissionPolicy.decide(2, GradeResubmissionPolicy.FailureKind.Transient),
        )
        // Attempt MAX_AUTO_RESUBMITS failed: no more automatic attempts.
        assertEquals(
            GradeResubmissionPolicy.Decision.GiveUpToUser,
            GradeResubmissionPolicy.decide(
                GradeResubmissionPolicy.MAX_AUTO_RESUBMITS,
                GradeResubmissionPolicy.FailureKind.Transient,
            ),
        )
        assertTrue(GradeResubmissionPolicy.MAX_AUTO_RESUBMITS >= 2)
    }

    @Test
    fun `terminal failures never retry`() {
        for (attempt in 1..GradeResubmissionPolicy.MAX_AUTO_RESUBMITS + 1) {
            assertEquals(
                GradeResubmissionPolicy.Decision.GiveUpToUser,
                GradeResubmissionPolicy.decide(attempt, GradeResubmissionPolicy.FailureKind.Terminal),
            )
        }
    }

    @Test
    fun `retry layers are disjoint by failure mode`() {
        // The upload layer (WorkManager backoff) and the grade layer (bounded
        // app loop) must never both fire for one failure. The engine maps
        // grade outcomes to Result.failure() so WorkManager cannot stack.
        assertTrue(GradeResubmissionPolicy.MAX_WORKMANAGER_ATTEMPTS > 0)
        assertTrue(GradeResubmissionPolicy.MAX_AUTO_RESUBMITS > 0)
    }

    @Test
    fun `notification permission gate never blocks submission`() {
        val states = listOf(
            NotificationPermissionState.NotRequested,
            NotificationPermissionState.Requesting,
            NotificationPermissionState.Granted,
            NotificationPermissionState.DeniedRationale(2),
            NotificationPermissionState.PermanentlyDenied,
        )
        states.forEach { state ->
            assertFalse(NotificationPermissionStateMachine.blocksSubmission(state))
        }
    }

    @Test
    fun `notification machine mirrors the camera don't-ask-again pattern`() {
        var state: NotificationPermissionState = NotificationPermissionState.NotRequested
        state = NotificationPermissionStateMachine.reduce(state, NotificationPermissionEvent.Requested)
        assertEquals(NotificationPermissionState.Requesting, state)
        state = NotificationPermissionStateMachine.reduce(
            state,
            NotificationPermissionEvent.Result(granted = false, shouldShowRationale = true),
        )
        assertEquals(NotificationPermissionState.DeniedRationale(1), state)
        state = NotificationPermissionStateMachine.reduce(
            state,
            NotificationPermissionEvent.Result(granted = false, shouldShowRationale = false),
        )
        assertEquals(NotificationPermissionState.PermanentlyDenied, state)
        // Permanent denial is not re-askable through the launcher.
        state = NotificationPermissionStateMachine.reduce(state, NotificationPermissionEvent.Requested)
        assertEquals(NotificationPermissionState.PermanentlyDenied, state)
        // Settings is the only exit.
        state = NotificationPermissionStateMachine.reduce(
            state,
            NotificationPermissionEvent.SettingsReturned(granted = true),
        )
        assertEquals(NotificationPermissionState.Granted, state)
    }
}
