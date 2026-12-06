package com.comicgrader.app.ui.progress

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.Card
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.comicgrader.app.jobs.SubmissionObservation

/** Local transport facts, not server grading phases or proof that a job was lost. */
internal fun SubmissionObservation.submissionMessage(): String = when (this) {
    is SubmissionObservation.Accepted -> "Added to the grading queue. Job: $jobId"
    is SubmissionObservation.Failed -> detail
    SubmissionObservation.Cancelled -> "The background upload was cancelled. Server acceptance is not confirmed."
    is SubmissionObservation.Pending -> when (reason) {
        SubmissionObservation.PendingReason.WorkActive ->
            "The upload is still waiting or running in the background. Acceptance is not confirmed yet."
        SubmissionObservation.PendingReason.WorkMissing ->
            "No background upload record was found. This does not prove the server did not receive the comic."
        SubmissionObservation.PendingReason.StatusUnavailable ->
            "The saved submission status could not be read. Check again before trying to submit again."
        SubmissionObservation.PendingReason.AcceptanceUnconfirmed ->
            "The upload finished without a confirmed job ID. Check its status before submitting again."
    }
}

/** Per-record review remains reachable after moving on to a different comic. */
@Composable
fun SavedSubmissionsScreen(
    submissions: List<SavedSubmissionStatus>,
    onCheckStatus: (String) -> Unit,
    onBack: () -> Unit,
    modifier: Modifier = Modifier,
) {
    Column(modifier.fillMaxSize().padding(16.dp)) {
        Text("Saved submissions", style = MaterialTheme.typography.headlineSmall)
        TextButton(onClick = onBack) { Text("Back") }
        LazyColumn(verticalArrangement = Arrangement.spacedBy(12.dp)) {
            items(submissions, key = { it.recordName }) { status ->
                Card {
                    Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        Text("Submission: ${status.recordName}", style = MaterialTheme.typography.titleSmall)
                        Text(status.outcome.submissionMessage())
                        if (status.outcome !is SubmissionObservation.Accepted) {
                            Text("Check status only reads the saved upload record; it does not retry or send photos.")
                            Text("If it remains unresolved, keep this submission ID for support. Do not clear app data or submit the same comic again until server acceptance is checked.")
                            TextButton(
                                onClick = { onCheckStatus(status.recordName) },
                                enabled = !status.checking,
                            ) {
                                Text(if (status.checking) "Checking status…" else "Check status")
                            }
                        }
                    }
                }
            }
        }
    }
}
