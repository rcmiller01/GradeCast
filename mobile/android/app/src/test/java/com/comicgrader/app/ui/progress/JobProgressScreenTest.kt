package com.comicgrader.app.ui.progress

import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performTextClearance
import androidx.compose.ui.test.performTextInput
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.comicgrader.app.jobs.GradingJobError
import com.comicgrader.app.jobs.JobProgressState
import com.comicgrader.app.jobs.PremiumJobStatus
import com.comicgrader.app.jobs.CaptureFailure
import com.comicgrader.app.ui.theme.ComicGraderTheme
import kotlinx.coroutines.flow.MutableStateFlow
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.annotation.Config
import kotlin.test.assertEquals

// Hardware-free compose tests: the progress screen renders ONLY the served
// phase label, and terminal states route to the results placeholder or the
// typed error surface.
@RunWith(AndroidJUnit4::class)
@Config(sdk = [34])
class JobProgressScreenTest {

    @get:Rule
    val composeRule = createComposeRule()

    @Test
    fun warningRetryRequiresSeparateConfirmationAndCancelDoesNothing() {
        val state = MutableStateFlow<JobProgressState>(JobProgressState.Failed(
            GradingJobError.JobFailed("job", "Back angled: shadow", CaptureFailure(
                code = "input_quality", message = "Back angled: shadow", canAcknowledge = true,
            )),
        ))
        var calls = 0
        composeRule.setContent {
            ComicGraderTheme { JobProgressScreen(stateFlow = state, onRecovery = { calls++ }) }
        }
        composeRule.onNodeWithText("Photo quality check").assertIsDisplayed()
        composeRule.onNodeWithText("The grading job failed").assertDoesNotExist()
        assertEquals(0, calls)
        composeRule.onNodeWithText("Review warnings").performClick()
        assertEquals(0, calls)
        composeRule.onNodeWithText("Cancel").performClick()
        assertEquals(0, calls)
        composeRule.onNodeWithText("Review warnings").performClick()
        composeRule.onNodeWithText("Accept warnings and retry").performClick()
        composeRule.runOnIdle { assertEquals(1, calls) }
    }

    @Test
    fun hardBlockDoesNotOfferAcknowledgment() {
        val state = MutableStateFlow<JobProgressState>(JobProgressState.Failed(
            GradingJobError.JobFailed("job", "Retake back angled", CaptureFailure(
                code = "input_quality", message = "Retake back angled", canAcknowledge = false,
            )),
        ))
        composeRule.setContent {
            ComicGraderTheme { JobProgressScreen(stateFlow = state, onRecovery = {}) }
        }
        composeRule.onNodeWithText("Review warnings").assertDoesNotExist()
        composeRule.onNodeWithText("Retry saved set").assertDoesNotExist()
    }

    @Test
    fun rendersServedPhaseLabelVerbatim() {
        val state = MutableStateFlow<JobProgressState>(
            JobProgressState.Polling(
                jobId = "job-1",
                serverStatus = "processing",
                phaseLabel = "Running defect detection stage 2 of 4",
                progress = 0.5f,
            ),
        )
        composeRule.setContent {
            ComicGraderTheme {
                JobProgressScreen(stateFlow = state, onSubmit = {})
            }
        }
        // The exact server copy appears on screen.
        composeRule.onNodeWithText("Running defect detection stage 2 of 4").assertIsDisplayed()
        // And no invented local phase copy exists.
        composeRule.onNodeWithText("Processing", substring = true).assertDoesNotExist()
        composeRule.onNodeWithText("Analyzing", substring = true).assertDoesNotExist()
    }

    @Test
    fun completeRoutesToResultsPlaceholder() {
        val state = MutableStateFlow<JobProgressState>(
            JobProgressState.Complete(
                PremiumJobStatus(jobId = "job-1", comicId = "comic-9", status = "complete", progress = 1f),
            ),
        )
        composeRule.setContent {
            ComicGraderTheme {
                JobProgressScreen(stateFlow = state, onSubmit = {})
            }
        }
        composeRule.onNodeWithText("Results").assertIsDisplayed()
        composeRule.onNodeWithText("job: job-1").assertIsDisplayed()
    }

    @Test
    fun failedRendersTypedError() {
        val state = MutableStateFlow<JobProgressState>(
            JobProgressState.Failed(GradingJobError.JobFailed("job-1", "VLM judge lane unavailable")),
        )
        composeRule.setContent {
            ComicGraderTheme {
                JobProgressScreen(stateFlow = state, onSubmit = {})
            }
        }
        composeRule.onNodeWithText("The grading job failed").assertIsDisplayed()
        composeRule.onNodeWithText("VLM judge lane unavailable").assertIsDisplayed()
    }

    @Test
    fun notStartedCollectsComicIdAndCallsSubmit() {
        val state = MutableStateFlow<JobProgressState>(JobProgressState.NotStarted)
        var submitted: String? = null
        composeRule.setContent {
            ComicGraderTheme {
                JobProgressScreen(
                    stateFlow = state,
                    onSubmit = { comicId -> submitted = comicId },
                )
            }
        }
        composeRule.onNodeWithText("Submission ID").performTextClearance()
        composeRule.onNodeWithText("Submission ID").performTextInput("comic-42")
        composeRule.onNodeWithText("Submit for grading").performClick()
        assertEquals("comic-42", submitted)
    }

    @Test
    fun notStartedProvidesAnAutomaticSubmissionIdAndVisibleAction() {
        val state = MutableStateFlow<JobProgressState>(JobProgressState.NotStarted)
        var submitted: String? = null
        composeRule.setContent {
            ComicGraderTheme {
                JobProgressScreen(
                    stateFlow = state,
                    onSubmit = { comicId -> submitted = comicId },
                )
            }
        }

        composeRule.onNodeWithText("Submit for grading").assertIsDisplayed().assertIsEnabled()
        composeRule.onNodeWithText("Submit for grading").performClick()
        composeRule.runOnIdle {
            assertEquals(true, submitted?.startsWith("scan-") == true)
        }
    }

    @Test
    fun uploadFailureExplainsThatPhotosRemainSaved() {
        val state = MutableStateFlow<JobProgressState>(JobProgressState.NotStarted)
        composeRule.setContent {
            ComicGraderTheme {
                JobProgressScreen(
                    stateFlow = state,
                    onSubmit = {},
                    submissionMessage =
                        "Upload was not accepted. Your photos are saved; adjust the flagged capture and retry.",
                )
            }
        }

        composeRule.onNodeWithText(
            "Upload was not accepted. Your photos are saved; adjust the flagged capture and retry.",
        ).assertIsDisplayed()
    }
}
