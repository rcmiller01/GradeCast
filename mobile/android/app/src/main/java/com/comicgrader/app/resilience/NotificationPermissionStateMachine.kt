package com.comicgrader.app.resilience

// Pure-Kotlin POST_NOTIFICATIONS runtime permission state machine (Android
// 13+). Mirrors camera/CameraPermissionStateMachine.kt exactly: same states,
// same don't-ask-again handling, same settings-only escape hatch, because the
// runtime permission lifecycle is identical and the two machines must not
// drift.
//
// Ticket 11 rule: the notification permission gate NEVER blocks submission.
// Uploads and grade submission proceed regardless of the state below; the
// permission only controls whether the user sees "grade ready" notifications.
// There is no user-facing setting for the push-vs-poll mechanism itself.

sealed interface NotificationPermissionState {

    /** No ask has happened yet in this context. */
    data object NotRequested : NotificationPermissionState

    /** The system permission dialog is on screen. */
    data object Requesting : NotificationPermissionState

    /** Notifications may be posted. */
    data object Granted : NotificationPermissionState

    /** Denied at least once; show a rationale in context, then ask again. */
    data class DeniedRationale(val denialCount: Int) : NotificationPermissionState

    /** Don't-ask-again. Route to app settings; never re-issue the launcher. */
    data object PermanentlyDenied : NotificationPermissionState
}

sealed interface NotificationPermissionEvent {

    /** User reached a point where asking makes sense (first submission). */
    data object Requested : NotificationPermissionEvent

    /** Launcher returned. [shouldShowRationale] read after a denial. */
    data class Result(
        val granted: Boolean,
        val shouldShowRationale: Boolean,
    ) : NotificationPermissionEvent

    /** Returned from app settings; re-check the actual grant on entry. */
    data class SettingsReturned(val granted: Boolean) : NotificationPermissionEvent
}

object NotificationPermissionStateMachine {

    /**
     * Whether the current permission state may proceed with submission work.
     * Constantly true by design: notification permission gates notifications,
     * never uploads or grade submission (ticket 11 test pin).
     */
    fun blocksSubmission(state: NotificationPermissionState): Boolean = false

    fun reduce(
        state: NotificationPermissionState,
        event: NotificationPermissionEvent,
    ): NotificationPermissionState = when (event) {
        is NotificationPermissionEvent.Requested -> when (state) {
            // A permanent denial cannot be re-asked through the launcher;
            // only settings can move out of it.
            NotificationPermissionState.PermanentlyDenied -> state
            else -> NotificationPermissionState.Requesting
        }

        is NotificationPermissionEvent.Result -> when {
            event.granted -> NotificationPermissionState.Granted
            // Already denied before and now the rationale check is false:
            // the system stopped showing the dialog. Don't-ask-again.
            state is NotificationPermissionState.DeniedRationale &&
                !event.shouldShowRationale -> NotificationPermissionState.PermanentlyDenied

            else -> NotificationPermissionState.DeniedRationale(
                denialCount =
                    (state as? NotificationPermissionState.DeniedRationale)?.denialCount?.plus(1) ?: 1,
            )
        }

        is NotificationPermissionEvent.SettingsReturned -> when {
            event.granted -> NotificationPermissionState.Granted
            state == NotificationPermissionState.PermanentlyDenied ->
                NotificationPermissionState.PermanentlyDenied

            else -> NotificationPermissionState.DeniedRationale(
                denialCount = (state as? NotificationPermissionState.DeniedRationale)?.denialCount ?: 1,
            )
        }
    }
}
