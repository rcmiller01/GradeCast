package com.comicgrader.app.retake

import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable

/** Display the server's findings without repeating advisory text as a blocker. */
internal fun RetakeQualityWire.reviewMessages(): List<String> {
    val relevant = issues.filter { !it.advisory && it.severity != "none" && it.message.isNotBlank() }
    val severe = relevant.filter { it.severity == "severe" }
    val messages = (if (verdict == "block" && severe.isNotEmpty()) severe else relevant).map { it.message }
    return (messages.ifEmpty { recommendations }).map { it.trim() }.filter { it.isNotEmpty() }.distinct()
}

@Composable
internal fun RetakeQualityBlockDialog(
    slotLabel: String,
    quality: RetakeQualityWire,
    onDismiss: () -> Unit,
    onRetake: () -> Unit,
) {
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("Retake required: $slotLabel") },
        text = {
            val reason = quality.reviewMessages().joinToString("\n\n")
                .ifBlank { "This photo did not pass the server quality check." }
            Text("$reason\n\nThis photo cannot be submitted. Retake only this view; the other views are kept.")
        },
        confirmButton = { TextButton(onClick = onRetake) { Text("Retake this view") } },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Keep reviewing") } },
    )
}
