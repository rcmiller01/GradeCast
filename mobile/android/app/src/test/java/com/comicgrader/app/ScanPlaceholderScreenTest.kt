package com.comicgrader.app

import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.comicgrader.app.ui.theme.ComicGraderTheme
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.annotation.Config

@RunWith(AndroidJUnit4::class)
@Config(sdk = [34])
class ScanPlaceholderScreenTest {

    @get:Rule
    val composeRule = createComposeRule()

    @Test
    fun scanPlaceholderRendersWithoutAudit() {
        composeRule.setContent {
            ComicGraderTheme {
                ScanPlaceholderScreen()
            }
        }
        composeRule.onAllNodesWithText("Scan")[0].assertIsDisplayed()
        // Audit is PWA-only and must never appear in the native app.
        composeRule.onAllNodesWithText("Audit").fetchSemanticsNodes().let {
            check(it.isEmpty()) { "Audit must not appear in the native app" }
        }
    }

    @Test
    fun scanPlaceholderShowsStandardComicsNotice() {
        composeRule.setContent {
            ComicGraderTheme {
                ScanPlaceholderScreen()
            }
        }
        composeRule.onNodeWithText("Standard comics only").assertIsDisplayed()
        composeRule.onNodeWithText("This version grades single-issue comics.", substring = true).assertIsDisplayed()
    }

    @Test
    fun contextualNavRendersForScanSection() {
        composeRule.setContent {
            ComicGraderTheme {
                val items = listOf(
                    com.comicgrader.app.ui.components.ContextualNavItem(
                        label = "Capture",
                        selected = true,
                        onClick = {},
                    ),
                    com.comicgrader.app.ui.components.ContextualNavItem(
                        label = "History",
                        selected = false,
                        onClick = {},
                    ),
                    com.comicgrader.app.ui.components.ContextualNavItem(
                        label = "Dashboard",
                        selected = false,
                        onClick = {},
                    ),
                    com.comicgrader.app.ui.components.ContextualNavItem(
                        label = "Settings",
                        selected = false,
                        onClick = {},
                    ),
                )
                com.comicgrader.app.ui.components.ContextualBottomNav(items = items)
            }
        }
        composeRule.onNodeWithContentDescription("Section navigation").assertIsDisplayed()
        listOf("Capture", "History", "Dashboard", "Settings").forEach { item ->
            composeRule.onAllNodesWithText(item, useUnmergedTree = true)
                .fetchSemanticsNodes()
                .let { check(it.isNotEmpty()) { "nav item $item not found" } }
        }
    }

    @Test
    fun contextualNavRendersForCollectionSection() {
        composeRule.setContent {
            ComicGraderTheme {
                val items = listOf(
                    com.comicgrader.app.ui.components.ContextualNavItem(label = "Dashboard", onClick = {}),
                    com.comicgrader.app.ui.components.ContextualNavItem(label = "Collection", onClick = {}),
                    com.comicgrader.app.ui.components.ContextualNavItem(label = "Wantlist", onClick = {}),
                    com.comicgrader.app.ui.components.ContextualNavItem(label = "History", onClick = {}),
                    com.comicgrader.app.ui.components.ContextualNavItem(label = "Settings", onClick = {}),
                )
                com.comicgrader.app.ui.components.ContextualBottomNav(items = items)
            }
        }
        composeRule.onNodeWithContentDescription("Section navigation").assertIsDisplayed()
        listOf("Dashboard", "Collection", "Wantlist", "History", "Settings").forEach { item ->
            composeRule.onAllNodesWithText(item, useUnmergedTree = true)
                .fetchSemanticsNodes()
                .let { check(it.isNotEmpty()) { "nav item $item not found" } }
        }
    }
}
