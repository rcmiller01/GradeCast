package com.comicgrader.app.history

import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onFirst
import androidx.compose.ui.test.onNodeWithText
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.comicgrader.app.ui.theme.ComicGraderTheme
import kotlin.test.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.annotation.Config

// Ticket 10: History list renders fixture rows, including failed and blocked
// attempts alongside delivered ones. Restyled to the comic-noir design system:
// SubTabPill filters, row cards, blocked de-emphasis, EmptyState.
@RunWith(AndroidJUnit4::class)
@Config(sdk = [34])
class HistoryScreenTest {

    @get:Rule
    val composeRule = createComposeRule()

    private fun storeWithFixtures(): HistoryStore {
        val store = HistoryStore()
        store.record(recordId = "rec-1", planName = "raw_premium_v1", outcome = ScanOutcome.DELIVERED, gradeStr = "9.2", timestampEpochMs = 1_760_000_000_000)
        store.record(recordId = "rec-2", planName = "slab_v1", outcome = ScanOutcome.FAILED, timestampEpochMs = 1_760_000_100_000)
        store.record(recordId = "rec-3", planName = "slab_v1", outcome = ScanOutcome.BLOCKED, timestampEpochMs = 1_760_000_200_000)
        return store
    }

    @Test
    fun rendersFixtureRowsIncludingFailures() {
        composeRule.setContent {
            ComicGraderTheme {
                HistoryScreen(store = storeWithFixtures())
            }
        }
        composeRule.onNodeWithText("History").assertIsDisplayed()
        // Plans render (slab_v1 appears on two rows, so match all nodes).
        composeRule.onNodeWithText("raw_premium_v1").assertIsDisplayed()
        composeRule.onAllNodesWithText("slab_v1").onFirst().assertIsDisplayed()
        assertEquals(2, composeRule.onAllNodesWithText("slab_v1").fetchSemanticsNodes().size)
        // Every attempt renders, not just successes. The filter chips render
        // the outcome labels (Delivered/Failed/Blocked) AND the row pills
        // render them uppercased; assert presence via all-nodes.
        composeRule.onAllNodesWithText("Delivered").onFirst().assertIsDisplayed()
        composeRule.onAllNodesWithText("Failed").onFirst().assertIsDisplayed()
        composeRule.onAllNodesWithText("Blocked").onFirst().assertIsDisplayed()
        // Delivered grade shows in the GradeBadge; failed rows show none.
        // useUnmergedTree: GradeBadge sets a contentDescription on its
        // container, which merges the inner value text in the merged tree.
        composeRule.onAllNodesWithText("9.2", useUnmergedTree = true).onFirst().assertIsDisplayed()
    }

    @Test
    fun terminalFailureAppearsWhileHistoryIsAlreadyOpen() {
        val store = HistoryStore()
        composeRule.setContent { ComicGraderTheme { HistoryScreen(store) } }
        // Empty state copy contains "No scans yet".
        composeRule.onNodeWithText("No scans yet. Your audit trail will appear here.").assertIsDisplayed()
        store.record("scan-terminal", "five_view_acquisition_v1", ScanOutcome.FAILED)
        composeRule.onAllNodesWithText("Failed").onFirst().assertIsDisplayed()
        composeRule.onNodeWithText("five_view_acquisition_v1").assertIsDisplayed()
    }

    @Test
    fun emptyHistoryShowsEmptyState() {
        composeRule.setContent {
            ComicGraderTheme {
                HistoryScreen(store = HistoryStore())
            }
        }
        composeRule.onNodeWithText("No scans yet. Your audit trail will appear here.").assertIsDisplayed()
    }
}
