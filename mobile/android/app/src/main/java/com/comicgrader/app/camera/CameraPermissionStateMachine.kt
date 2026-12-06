package com.comicgrader.app.camera

// Pure-Kotlin camera runtime permission state machine. The Android lifecycle
// has a state iOS lacks: "don't ask again". After two denials the system
// dialog stops appearing entirely, so a blind re-request becomes a silent
// no-op. This machine models that explicitly.
//
// Rules (mobile/android/CLAUDE.md permissions section):
//   - The request happens in context at first capture. It never originates in
//     Settings; Settings only shows status and the deep link out.
//   - shouldShowRequestPermissionRationale decides whether an explanation is
//     shown before the next ask.
//   - Once permanently denied, the only route is app settings via
//     ACTION_APPLICATION_DETAILS_SETTINGS. Returning from settings with the
//     grant still missing keeps PermanentlyDenied; there is no third ask.

sealed interface CameraPermissionState {

    /** No ask has happened yet in this context. */
    data object NotRequested : CameraPermissionState

    /** A system permission dialog is on screen. */
    data object Requesting : CameraPermissionState

    /** Capture may proceed. */
    data object Granted : CameraPermissionState

    /**
     * Denied at least once and the system still shows the dialog. Show the
     * rationale, then request again in context.
     */
    data class DeniedRationale(val denialCount: Int) : CameraPermissionState

    /**
     * Denied and the system will not show the dialog again. Route to app
     * settings; never re-issue the launcher.
     */
    data object PermanentlyDenied : CameraPermissionState
}

sealed interface CameraPermissionEvent {

    /** User tapped capture (or resume) and we are about to launch the ask. */
    data object Requested : CameraPermissionEvent

    /**
     * Launcher returned. [granted] is the result;
     * [shouldShowRationale] is shouldShowRequestPermissionRationale read after
     * the denial (true means the system would still show the dialog).
     */
    data class Result(
        val granted: Boolean,
        val shouldShowRationale: Boolean,
    ) : CameraPermissionEvent

    /** Returned from app settings. Re-check the actual grant on entry. */
    data class SettingsReturned(val granted: Boolean) : CameraPermissionEvent
}

object CameraPermissionStateMachine {

    fun reduce(
        state: CameraPermissionState,
        event: CameraPermissionEvent,
    ): CameraPermissionState = when (event) {
        is CameraPermissionEvent.Requested -> when (state) {
            // A permanent denial cannot be re-asked through the launcher.
            // Only settings can move out of it.
            CameraPermissionState.PermanentlyDenied -> state
            else -> CameraPermissionState.Requesting
        }

        is CameraPermissionEvent.Result -> when {
            event.granted -> CameraPermissionState.Granted
            state is CameraPermissionState.DeniedRationale &&
                !event.shouldShowRationale ->
                // Already denied before and now the rationale check is false:
                // the system stopped showing the dialog. Don't-ask-again.
                CameraPermissionState.PermanentlyDenied

            else ->
                CameraPermissionState.DeniedRationale(
                    denialCount = (state as? CameraPermissionState.DeniedRationale)?.denialCount?.plus(1) ?: 1,
                )
        }

        is CameraPermissionEvent.SettingsReturned ->
            if (event.granted) {
                CameraPermissionState.Granted
            } else {
                // Still denied after visiting settings: stay put. There is no
                // further escalation; the user can retry from capture later.
                if (state == CameraPermissionState.PermanentlyDenied) {
                    CameraPermissionState.PermanentlyDenied
                } else {
                    CameraPermissionState.DeniedRationale(
                        denialCount = (state as? CameraPermissionState.DeniedRationale)?.denialCount ?: 1,
                    )
                }
            }
    }
}
