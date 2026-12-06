package com.comicgrader.app.ui.progress

import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.comicgrader.app.ui.theme.ComicGraderTheme
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.annotation.Config
import kotlin.test.assertEquals

@RunWith(AndroidJUnit4::class)
@Config(sdk = [34])
class SubmissionHandoffScreenTest {

    @Test
    fun queuedCaptureResetFailureOffersReviewNotPhotoResubmission() {
        composeRule.setContent {
            ComicGraderTheme {
                SubmissionHandoffScreen(
                    phase = SubmissionHandoffPhase.AwaitingConfirmation,
                    canStartNext = false,
                    captureSessionRecoveryBlocked = true,
                    failureMessage = "The upload was queued, but this capture session could not reset.",
                    onStartNext = { error("blocked recovery must not start another capture") },
                    onReviewSavedSubmission = {},
                )
            }
        }

        composeRule.onNodeWithText("Your upload is queued").assertIsDisplayed()
        composeRule.onNodeWithText("Review saved submission").assertIsDisplayed()
        composeRule.onNodeWithText("Return to photos").assertDoesNotExist()
        composeRule.onNodeWithText("Start next comic").assertDoesNotExist()
    }

    @get:Rule
    val composeRule = createComposeRule()

    @Test
    fun uploadingShowsHonestMilestonesAndOffersNextComicAfterDurableEnqueue() {
        var starts = 0
        composeRule.setContent {
            ComicGraderTheme {
                SubmissionHandoffScreen(
                    phase = SubmissionHandoffPhase.UploadingViews,
                    canStartNext = true,
                    onStartNext = { starts++ },
                )
            }
        }

        composeRule.onNodeWithText("Done: Securing your photos").assertIsDisplayed()
        composeRule.onNodeWithText("Now: Uploading five views").assertIsDisplayed()
        composeRule.onNodeWithText("Next: Added to the grading queue").assertIsDisplayed()
        composeRule.onNodeWithText("Start next comic").performClick()
        composeRule.runOnIdle { assertEquals(1, starts) }
    }

    @Test
    fun queuedHandoffReturnsAutomaticallyAtConfiguredLimit() {
        var starts = 0
        composeRule.setContent {
            ComicGraderTheme {
                SubmissionHandoffScreen(
                    phase = SubmissionHandoffPhase.AddedToQueue,
                    canStartNext = true,
                    onStartNext = { starts++ },
                    autoReturnMillis = 25L,
                )
            }
        }

        composeRule.waitUntil(timeoutMillis = 1_000L) { starts == 1 }
        composeRule.runOnIdle { assertEquals(1, starts) }
    }

    @Test
    fun failedEnqueueKeepsUserWithSavedPhotosAndDoesNotAutoAdvance() {
        var returns = 0
        composeRule.setContent {
            ComicGraderTheme {
                SubmissionHandoffScreen(
                    phase = SubmissionHandoffPhase.Failed,
                    canStartNext = false,
                    failureMessage = "The upload was not queued.",
                    onStartNext = { returns++ },
                    autoReturnMillis = 1L,
                )
            }
        }

        composeRule.onNodeWithText("Your photos are still saved").assertIsDisplayed()
        composeRule.onNodeWithText("The upload was not queued.").assertIsDisplayed()
        composeRule.onNodeWithText("Return to photos").performClick()
        composeRule.runOnIdle { assertEquals(1, returns) }
    }

    @Test
    fun workerFailureOffersReviewAndNextComicWithoutReturningToConsumedPhotos() {
        var starts = 0
        var reviews = 0
        composeRule.mainClock.autoAdvance = false
        composeRule.setContent {
            ComicGraderTheme {
                SubmissionHandoffScreen(
                    phase = SubmissionHandoffPhase.Failed,
                    canStartNext = true,
                    failureMessage = "Capture plan rejected",
                    onStartNext = { starts++ },
                    onReviewSavedSubmission = { reviews++ },
                    autoReturnMillis = 1L,
                )
            }
        }
        composeRule.mainClock.advanceTimeBy(100)
        composeRule.runOnIdle { assertEquals(0, starts) }
        composeRule.onNodeWithText("Return to photos").assertDoesNotExist()
        composeRule.onNodeWithText("Capture plan rejected").assertIsDisplayed()
        composeRule.onNodeWithText("Review saved submission").performClick()
        composeRule.onNodeWithText("Start next comic").performClick()
        composeRule.runOnIdle {
            assertEquals(1, starts)
            assertEquals(1, reviews)
        }
    }

    @Test
    fun pendingConfirmationDoesNotClaimUploadSuccess() {
        composeRule.setContent {
            ComicGraderTheme {
                SubmissionHandoffScreen(
                    phase = SubmissionHandoffPhase.AwaitingConfirmation,
                    canStartNext = true,
                    failureMessage = "Still awaiting confirmation",
                    onStartNext = {},
                    onReviewSavedSubmission = {},
                )
            }
        }
        composeRule.onNodeWithText("Still awaiting confirmation").assertIsDisplayed()
        composeRule.onNodeWithText("Done: Added to the grading queue").assertDoesNotExist()
    }
}
