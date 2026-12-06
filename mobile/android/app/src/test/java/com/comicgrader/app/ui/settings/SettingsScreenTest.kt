package com.comicgrader.app.ui.settings

import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.performClick
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.comicgrader.app.ui.theme.ComicGraderTheme
import kotlin.test.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.annotation.Config

@RunWith(AndroidJUnit4::class)
@Config(sdk = [34])
class SettingsScreenTest {

    @get:Rule
    val composeRule = createComposeRule()

    @Test
    fun rowsWithoutLongPressHandlersRemainClickable() {
        var clicked = false
        composeRule.setContent {
            ComicGraderTheme {
                SettingsScreen(onAccountClick = { clicked = true })
            }
        }

        composeRule.onNodeWithContentDescription("Account").performClick()
        composeRule.runOnIdle { assertTrue(clicked) }
    }
}

@RunWith(AndroidJUnit4::class)
@Config(sdk = [34])
class CollectionSyncSettingTest {
    @get:Rule
    val composeRule = createComposeRule()

    @Test
    fun theSyncSectionIsHiddenWhenNoModeIsOffered() {
        composeRule.setContent { ComicGraderTheme { SettingsScreen() } }
        assertTrue(composeRule.onAllNodesWithText("Collection sync").fetchSemanticsNodes().isEmpty())
    }

    @Test
    fun aDebugBuildOffersOffReadOnlyAndFullAndReportsTheChoice() {
        val chosen = mutableListOf<com.comicgrader.app.collection.sync.CollectionSyncMode?>()
        composeRule.setContent {
            ComicGraderTheme {
                SettingsScreen(
                    showCollectionSync = true,
                    collectionSyncOverride = com.comicgrader.app.collection.sync.CollectionSyncMode.OFF,
                    onCollectionSyncOverrideChange = { chosen += it },
                )
            }
        }
        composeRule.onNodeWithText("Collection sync").assertIsDisplayed()
        composeRule.onNodeWithText("Read-only").performClick()
        composeRule.runOnIdle { kotlin.test.assertEquals(listOf<com.comicgrader.app.collection.sync.CollectionSyncMode?>(com.comicgrader.app.collection.sync.CollectionSyncMode.READ_ONLY), chosen) }
    }

    @Test
    fun theDebugSectionAlsoOffersFollowTheNodeAndReportsItAsNull() {
        val chosen = mutableListOf<com.comicgrader.app.collection.sync.CollectionSyncMode?>()
        composeRule.setContent {
            ComicGraderTheme {
                SettingsScreen(
                    showCollectionSync = true,
                    collectionSyncOverride = com.comicgrader.app.collection.sync.CollectionSyncMode.FULL,
                    onCollectionSyncOverrideChange = { chosen += it },
                )
            }
        }
        composeRule.onNodeWithText("Server").performClick()
        composeRule.runOnIdle { kotlin.test.assertEquals(listOf<com.comicgrader.app.collection.sync.CollectionSyncMode?>(null), chosen) }
    }
}
