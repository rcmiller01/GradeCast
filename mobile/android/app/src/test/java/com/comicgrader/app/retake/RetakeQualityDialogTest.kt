package com.comicgrader.app.retake

import androidx.compose.ui.test.assertCountEquals
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.comicgrader.app.ui.theme.ComicGraderTheme
import kotlinx.serialization.json.Json
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.annotation.Config
import kotlin.test.assertEquals

@RunWith(AndroidJUnit4::class)
@Config(sdk = [34])
class RetakeQualityDialogTest {
    @get:Rule val composeRule = createComposeRule()

    private fun blocked() = RetakeQualityWire(
        overallScore = 30.0, passed = false, verdict = "block", allowed = false, policyVersion = "test",
        issues = listOf(
            RetakeQualityIssueWire("shadow", "moderate", 50.0, "Shadows", advisory = true),
            RetakeQualityIssueWire("too_dark", "mild", 80.0, "Slightly dark"),
            RetakeQualityIssueWire("blur", "severe", 30.0, "Photo is blurry"),
        ), recommendations = listOf("Shadows", "Photo is blurry", "Photo is blurry"),
    )

    @Test fun blockingMessageShowsActualRejectionOnce() {
        assertEquals(listOf("Photo is blurry"), blocked().reviewMessages())
    }

    @Test fun warningMessageRetainsAcknowledgmentReasonAndDecodesAdvisory() {
        val wire = Json.decodeFromString<RetakeQualityWire>("""{"overall_score":50,"passed":false,"verdict":"warn","allowed":false,"policy_version":"test","issues":[{"issue":"shadow","severity":"moderate","score":50,"message":"Shadows","advisory":true},{"issue":"blur","severity":"moderate","score":50,"message":"Review focus"}],"recommendations":["Review focus","Shadows"]}""")
        assertEquals(listOf("Review focus"), wire.reviewMessages())
    }

    @Test fun blockDialogOffersRetakeAndKeepsReviewWithoutAcceptBypass() {
        var retakes = 0
        var dismisses = 0
        composeRule.setContent {
            ComicGraderTheme { RetakeQualityBlockDialog("back angled", blocked(), { dismisses++ }, { retakes++ }) }
        }
        composeRule.onNodeWithText("Retake required: back angled").assertIsDisplayed()
        composeRule.onAllNodesWithText("Use this photo").assertCountEquals(0)
        composeRule.onNodeWithText("Keep reviewing").performClick()
        assertEquals(1, dismisses)
        assertEquals(0, retakes)
        composeRule.onNodeWithText("Retake this view").performClick()
        assertEquals(1, retakes)
    }
}
