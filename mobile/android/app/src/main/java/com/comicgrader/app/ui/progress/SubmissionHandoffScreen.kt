package com.comicgrader.app.ui.progress

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.delay

/** The honest, user-visible milestones between Capture and the next book. */
enum class SubmissionHandoffPhase {
    SecuringPhotos,
    UploadingViews,
    AddedToQueue,
    AwaitingConfirmation,
    Failed,
}

/**
 * Short handoff surface for a background submission. It never waits for a
 * grade to finish. Once WorkManager has durably accepted the upload, the user
 * may start the next comic immediately and is returned automatically after
 * [autoReturnMillis].
 */
@Composable
fun SubmissionHandoffScreen(
    phase: SubmissionHandoffPhase,
    canStartNext: Boolean,
    onStartNext: () -> Unit,
    viewCount: Int = 5,
    failureMessage: String? = null,
    captureSessionRecoveryBlocked: Boolean = false,
    onReviewSavedSubmission: (() -> Unit)? = null,
    autoReturnMillis: Long = 60_000L,
    modifier: Modifier = Modifier,
) {
    require(autoReturnMillis > 0)
    require(viewCount > 0)

    LaunchedEffect(canStartNext, phase) {
        if (canStartNext && phase != SubmissionHandoffPhase.Failed &&
            phase != SubmissionHandoffPhase.AwaitingConfirmation
        ) {
            delay(autoReturnMillis)
            onStartNext()
        }
    }

    Column(
        modifier = modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .padding(24.dp)
            .semantics { liveRegion = LiveRegionMode.Polite },
        verticalArrangement = Arrangement.spacedBy(18.dp, Alignment.CenterVertically),
        horizontalAlignment = Alignment.CenterHorizontally,
    ) {
        val needsReview = phase == SubmissionHandoffPhase.Failed ||
            phase == SubmissionHandoffPhase.AwaitingConfirmation
        if (!needsReview) {
            CircularProgressIndicator()
            Text("Your comic is on its way", style = MaterialTheme.typography.headlineSmall)
        } else if (captureSessionRecoveryBlocked) {
            Text("Your upload is queued", style = MaterialTheme.typography.headlineSmall)
        } else if (canStartNext) {
            Text("This submission needs attention", style = MaterialTheme.typography.headlineSmall)
        } else {
            Text("Your photos are still saved", style = MaterialTheme.typography.headlineSmall)
        }

        if (!needsReview) {
            Milestone(
                label = "Securing your photos",
                reached = phase != SubmissionHandoffPhase.SecuringPhotos,
                active = phase == SubmissionHandoffPhase.SecuringPhotos,
            )
            Milestone(
                label = "Uploading ${viewCountLabel(viewCount)}",
                reached = phase == SubmissionHandoffPhase.AddedToQueue,
                active = phase == SubmissionHandoffPhase.UploadingViews,
            )
            Milestone(
                label = "Added to the grading queue",
                reached = phase == SubmissionHandoffPhase.AddedToQueue,
                active = false,
            )
        }

        if (needsReview) {
            Text(
                failureMessage ?: if (canStartNext) {
                    "Submission acceptance is not confirmed. Review the saved submission before trying again."
                } else {
                    "The upload was not queued. Return to your photos and try again."
                },
                color = MaterialTheme.colorScheme.error,
            )
            onReviewSavedSubmission?.let { review ->
                Button(onClick = review, modifier = Modifier.fillMaxWidth()) {
                    Text("Review saved submission")
                }
            }
            if (captureSessionRecoveryBlocked) {
                Text("Capture is paused to protect this queued submission. Review its saved status; do not submit these photos again.")
            } else if (canStartNext) {
                Text("You can capture the next comic. This submission stays available for review.")
                TextButton(onClick = onStartNext) { Text("Start next comic") }
            } else {
                Button(onClick = onStartNext, modifier = Modifier.fillMaxWidth()) {
                    Text("Return to photos")
                }
            }
        } else if (canStartNext) {
            Text("You can start the next comic. Processing will continue in the background.")
            Button(onClick = onStartNext, modifier = Modifier.fillMaxWidth()) {
                Text("Start next comic")
            }
        }
    }
}

private fun viewCountLabel(viewCount: Int): String = when (viewCount) {
    1 -> "one view"
    2 -> "two views"
    3 -> "three views"
    4 -> "four views"
    5 -> "five views"
    else -> "$viewCount views"
}

@Composable
private fun Milestone(label: String, reached: Boolean, active: Boolean) {
    val prefix = when {
        reached -> "Done:"
        active -> "Now:"
        else -> "Next:"
    }
    Text(
        "$prefix $label",
        style = if (active) MaterialTheme.typography.titleMedium else MaterialTheme.typography.bodyLarge,
    )
}
