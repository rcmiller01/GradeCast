package com.comicgrader.app.retake

import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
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
class RetakeListTest {
    @get:Rule val composeRule = createComposeRule()

    @Test fun emptyListIsNotADeadEnd() {
        var backs = 0
        composeRule.setContent { ComicGraderTheme { RetakeList(emptyList(), null, onBack = { backs++ }) { _, _ -> } } }
        composeRule.onNodeWithText("No requested retakes.").assertIsDisplayed()
        composeRule.onNodeWithContentDescription("Back").assertIsDisplayed().performClick()
        assertEquals(1, backs)
    }

    @Test fun loadErrorStillOffersBack() {
        var backs = 0
        composeRule.setContent { ComicGraderTheme { RetakeList(emptyList(), "Requested retakes could not be loaded.", onBack = { backs++ }) { _, _ -> } } }
        composeRule.onNodeWithText("Requested retakes could not be loaded.").assertIsDisplayed()
        composeRule.onNodeWithContentDescription("Back").performClick()
        assertEquals(1, backs)
    }
}
