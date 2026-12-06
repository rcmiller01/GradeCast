package com.comicgrader.app.ui.progress

import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.comicgrader.app.jobs.SubmissionObservation
import com.comicgrader.app.ui.theme.ComicGraderTheme
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.annotation.Config
import kotlin.test.assertEquals

@RunWith(AndroidJUnit4::class)
@Config(sdk = [34])
class SavedSubmissionsScreenTest {
    @get:Rule val composeRule = createComposeRule()

    @Test fun reviewShowsRecordErrorAndReadOnlyAction() {
        val checks = mutableListOf<String>()
        composeRule.setContent {
            ComicGraderTheme {
                SavedSubmissionsScreen(
                    listOf(SavedSubmissionStatus("scan-17", SubmissionObservation.Failed("Capture plan rejected"))),
                    onCheckStatus = { checks += it },
                    onBack = {},
                )
            }
        }
        composeRule.onNodeWithText("Submission: scan-17").assertIsDisplayed()
        composeRule.onNodeWithText("Capture plan rejected").assertIsDisplayed()
        composeRule.onNodeWithText("Check status only reads the saved upload record; it does not retry or send photos.").assertIsDisplayed()
        composeRule.onNodeWithText("Check status").performClick()
        composeRule.runOnIdle { assertEquals(listOf("scan-17"), checks) }
    }

    @Test fun checkIsDisabledWhileAnObservationIsRunning() {
        composeRule.setContent {
            SavedSubmissionsScreen(
                listOf(SavedSubmissionStatus("scan-18", SubmissionObservation.Cancelled, checking = true)),
                onCheckStatus = { error("must remain disabled") },
                onBack = {},
            )
        }
        composeRule.onNodeWithText("Checking status…").assertIsNotEnabled()
    }
}
