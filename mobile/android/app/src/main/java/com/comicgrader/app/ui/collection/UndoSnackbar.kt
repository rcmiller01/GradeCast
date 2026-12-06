package com.comicgrader.app.ui.collection

import androidx.compose.material3.SnackbarDuration
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.SnackbarResult
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

/** How long a delete can be undone from the Snackbar (Material's Short is only 4 s). */
const val UNDO_WINDOW_MS = 10_000L

/**
 * Shows [message] with an Undo action for [UNDO_WINDOW_MS], then dismisses it.
 * [onUndo] runs only if the user taps Undo in time.
 */
fun CoroutineScope.showUndoSnackbar(
    host: SnackbarHostState,
    message: String,
    onUndo: () -> Unit,
) {
    launch {
        host.currentSnackbarData?.dismiss()
        val timer = launch {
            delay(UNDO_WINDOW_MS)
            host.currentSnackbarData?.dismiss()
        }
        val result = host.showSnackbar(
            message = message,
            actionLabel = "Undo",
            duration = SnackbarDuration.Indefinite,
        )
        timer.cancel()
        if (result == SnackbarResult.ActionPerformed) onUndo()
    }
}

/** A plain confirmation with no action (used after a permanent delete: there is no undo). */
fun CoroutineScope.showPlainSnackbar(host: SnackbarHostState, message: String) {
    launch {
        host.currentSnackbarData?.dismiss()
        host.showSnackbar(message = message, duration = SnackbarDuration.Short)
    }
}
