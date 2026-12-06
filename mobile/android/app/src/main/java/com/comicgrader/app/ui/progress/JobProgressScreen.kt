package com.comicgrader.app.ui.progress

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.Button
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.TextButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import com.comicgrader.app.jobs.GradingJobController
import com.comicgrader.app.jobs.GradingJobError
import com.comicgrader.app.jobs.JobProgressState
import com.comicgrader.app.ui.results.ResultsPlaceholderScreen
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.launch

/**
 * Progress screen (ticket 08). Renders ONLY server-provided phase copy from the
 * job payload's message field, verbatim. There is deliberately no local phase
 * text in this file: if the server sends nothing, nothing phase-like is shown.
 *
 * Terminal routing: complete goes to [ResultsPlaceholderScreen] (real Audit is
 * ticket 09); failed renders the typed error.
 */
@Composable
fun JobProgressScreen(
    stateFlow: StateFlow<JobProgressState>,
    // WO-G P1-2: submission originates in capture; this callback (optional
    // now) enqueues the session-truth request once the user confirms the
    // comic id. Null only in tests / already-submitted renders.
    onSubmit: (suspend (comicId: String) -> Unit)? = null,
    submissionInFlight: Boolean = false,
    submissionMessage: String? = null,
    // WO-D finding 7: the application-scoped CollectionStore, created at
    // activity level and passed through to the results screen. Null only in
    // tests; Accept is disabled rather than silently dropping records.
    collection: com.comicgrader.app.collection.CollectionStore? = null,
    onRecovery: (suspend (GradingJobError.JobFailed) -> Unit)? = null,
    // The comic's result once the job is done (alpha plan M4.2): the server's result for the submission,
    // with no grade before the audit. Null keeps the older placeholder, for tests only.
    resultContent: (@Composable (jobId: String, submissionId: String?) -> Unit)? = null,
    modifier: Modifier = Modifier,
) {
    val state by stateFlow.collectAsState()
    when (val s = state) {
        is JobProgressState.Complete -> if (resultContent != null) {
            resultContent(s.finalStatus.jobId, s.finalStatus.submissionId)
        } else {
            // WO-G P1-3: the served result payload travels with the job id so
            // the real Audit screen renders instead of a placeholder.
            ResultsPlaceholderScreen(
                jobId = s.finalStatus.jobId,
                result = s.finalStatus.result,
                collection = collection,
            )
        }
        else -> ProgressContent(
            s,
            onSubmit,
            submissionInFlight,
            submissionMessage,
            onRecovery,
            modifier,
        )
    }
}

@Composable
private fun ProgressContent(
    state: JobProgressState,
    onSubmit: (suspend (comicId: String) -> Unit)?,
    submissionInFlight: Boolean,
    submissionMessage: String?,
    onRecovery: (suspend (GradingJobError.JobFailed) -> Unit)?,
    modifier: Modifier = Modifier,
) {
    var comicId by rememberSaveable { mutableStateOf(defaultSubmissionId()) }
    val scope = rememberCoroutineScope()
    Column(
        modifier = modifier
            .fillMaxSize()
            .padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Text("Grading job", style = MaterialTheme.typography.titleLarge)

        if (state == JobProgressState.NotStarted && onSubmit != null) {
            Text(
                "This ID keeps the five photos together. It is generated automatically.",
                style = MaterialTheme.typography.bodyMedium,
            )
            OutlinedTextField(
                value = comicId,
                onValueChange = { comicId = it },
                label = { Text("Submission ID") },
                modifier = Modifier.fillMaxWidth(),
            )
            Button(
                onClick = { scope.launch { onSubmit(comicId.trim()) } },
                enabled = comicId.isNotBlank() && !submissionInFlight,
                modifier = Modifier.fillMaxWidth(),
            ) {
                Text(if (submissionInFlight) "Uploading photos..." else "Submit for grading")
            }
            submissionMessage?.let {
                Text(it, color = MaterialTheme.colorScheme.error)
            }
        }

        when (state) {
            is JobProgressState.Submitting -> Text("Submitting...")
            is JobProgressState.Polling -> PollingView(state)
            is JobProgressState.Failed -> {
                ErrorView(state.error)
                val error = state.error as? GradingJobError.JobFailed
                val failure = error?.failure
                var confirmRecovery by rememberSaveable { mutableStateOf(false) }
                if (error != null && failure != null && onRecovery != null &&
                    (failure.canAcknowledge || failure.retryable)) {
                    Button(enabled = !submissionInFlight, onClick = { confirmRecovery = true }) {
                        Text(if (failure.canAcknowledge) "Review warnings" else "Retry saved set")
                    }
                    if (confirmRecovery) {
                        AlertDialog(
                            onDismissRequest = { confirmRecovery = false },
                            title = { Text(if (failure.canAcknowledge) "Use these photos despite the warnings?" else "Retry this saved set?") },
                            text = { Text(failure.message) },
                            dismissButton = { TextButton(onClick = { confirmRecovery = false }) { Text("Cancel") } },
                            confirmButton = {
                                TextButton(onClick = {
                                    confirmRecovery = false
                                    scope.launch { onRecovery(error) }
                                }) { Text(if (failure.canAcknowledge) "Accept warnings and retry" else "Retry") }
                            },
                        )
                    }
                }
                submissionMessage?.let { Text(it, color = MaterialTheme.colorScheme.error) }
            }
            else -> Unit
        }
    }
}

internal fun defaultSubmissionId(nowMillis: Long = System.currentTimeMillis()): String =
    "scan-${nowMillis.toString(36)}"

@Composable
private fun PollingView(state: JobProgressState.Polling) {
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        // Served phase copy, verbatim. No fallback text invents a phase.
        state.phaseLabel?.let {
            Text(
                it,
                modifier = Modifier.semantics { contentDescription = "Job phase" },
            )
        }
        LinearProgressIndicator(
            progress = { state.progress.coerceIn(0f, 1f) },
            modifier = Modifier
                .fillMaxWidth()
                .semantics { contentDescription = "Job progress" },
        )
        Text("job: ${state.jobId}", style = MaterialTheme.typography.bodySmall)
    }
}

@Composable
private fun ErrorView(error: GradingJobError) {
    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Text(
            when (error) {
                is GradingJobError.SubmitRejected -> "Submission rejected (HTTP ${error.code})"
                is GradingJobError.JobNotFound -> "Job not found"
                is GradingJobError.JobFailed ->
                    if (error.failure?.code == "input_quality") "Photo quality check"
                    else "The grading job failed"
                is GradingJobError.NetworkFailure -> "Network problem (${error.step})"
            },
            color = MaterialTheme.colorScheme.error,
        )
        // Server-provided detail travels with typed errors where one exists.
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            when (error) {
                is GradingJobError.JobFailed -> error.servedMessage?.let { Text(it) }
                else -> Unit
            }
        }
    }
}
