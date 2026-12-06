package com.comicgrader.app.ui.collection

import androidx.compose.foundation.layout.requiredSize
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.hasContentDescription
import androidx.compose.ui.test.onFirst
import androidx.compose.ui.test.performTextInput
import androidx.compose.ui.test.performTextReplacement
import androidx.compose.ui.unit.dp
import com.comicgrader.app.collection.sync.SyncFailure
import androidx.compose.ui.test.hasClickAction
import androidx.compose.ui.test.hasScrollAction
import androidx.compose.ui.test.performScrollToNode
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.onLast
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.longClick
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performTouchInput
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.comicgrader.app.collection.CollectionItem
import com.comicgrader.app.ui.theme.ComicGraderTheme
import java.time.ZoneId
import kotlin.test.assertEquals
import kotlin.test.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.annotation.Config

private const val DAY = 24L * 60 * 60 * 1000
private val NOW = java.time.Instant.parse("2026-10-09T16:00:00Z").toEpochMilli()

private fun comic(id: String, comicId: String, grade: String = "9.4", deletedAgoDays: Long? = null) = CollectionItem(
    id = id, comicId = comicId, gradeStr = grade, provenanceDisplay = "Graded", totalDeduction = 0.9,
    owned = true, acceptedAtEpochMs = 1_000L,
    deletedAtEpochMs = deletedAgoDays?.let { NOW - it * DAY - 3_600_000 },
)

/** The collection grid: select, delete, Undo, and the overflow entry to Recently deleted. */
@RunWith(AndroidJUnit4::class)
@Config(sdk = [34])
class CollectionListDeleteTest {
    @get:Rule
    val rule = createComposeRule()

    private val items = listOf(comic("a", "hulk-181"), comic("b", "thor-337", "8.0"), comic("c", "batman-404", "4.5"))

    private fun show(
        deletedCount: Int = 0,
        onDelete: (List<String>) -> Unit = {},
        onUndo: (List<String>) -> Unit = {},
        onOpen: () -> Unit = {},
    ) = rule.setContent {
        ComicGraderTheme {
            CollectionListScreen(items, deletedCount = deletedCount, onDelete = onDelete, onUndoDelete = onUndo, onOpenRecentlyDeleted = onOpen)
        }
    }

    @Test
    fun overflowMenuOpensRecentlyDeletedWithItsCount() {
        var opened = false
        show(deletedCount = 2, onOpen = { opened = true })
        rule.onNodeWithContentDescription("More options").performClick()
        rule.onNodeWithText("Recently deleted · 2").performClick()
        assertTrue(opened)
    }

    @Test
    fun overflowMenuShowsTheEntryEvenWhenEmpty() {
        show(deletedCount = 0)
        rule.onNodeWithContentDescription("More options").performClick()
        rule.onNodeWithText("Recently deleted").assertIsDisplayed()
    }

    @Test
    fun longPressSelectsAndOneComicDeletesAtOnceWithAnUndoSnackbar() {
        val deleted = mutableListOf<List<String>>()
        val undone = mutableListOf<List<String>>()
        show(onDelete = { deleted += it }, onUndo = { undone += it })
        rule.onNodeWithContentDescription("hulk-181").performTouchInput { longClick() }
        rule.onNodeWithText("1 selected").assertIsDisplayed()
        rule.onNodeWithText("Delete").performClick()
        assertEquals(listOf(listOf("a")), deleted)
        rule.onNodeWithText("hulk-181 deleted").assertIsDisplayed()
        rule.onNodeWithText("Undo").performClick()
        rule.waitForIdle()
        assertEquals(listOf(listOf("a")), undone)
    }

    @Test
    fun theUndoSnackbarGoesAwayAfterTenSecondsAndUndoIsGone() {
        val undone = mutableListOf<List<String>>()
        rule.mainClock.autoAdvance = false
        show(onUndo = { undone += it })
        rule.onNodeWithContentDescription("thor-337").performTouchInput { longClick() }
        rule.onNodeWithText("Delete").performClick()
        rule.mainClock.advanceTimeBy(500)
        rule.onNodeWithText("thor-337 deleted").assertIsDisplayed()
        rule.mainClock.advanceTimeBy(UNDO_WINDOW_MS + 1_000)
        rule.waitForIdle()
        assertTrue(rule.onAllNodesWithTextCount("Undo") == 0)
        assertTrue(undone.isEmpty())
    }

    @Test
    fun twoOrMoreComicsAskFirstAndCancelDeletesNothing() {
        val deleted = mutableListOf<List<String>>()
        show(onDelete = { deleted += it })
        rule.onNodeWithContentDescription("hulk-181").performTouchInput { longClick() }
        rule.onNodeWithContentDescription("thor-337").performClick()
        rule.onNodeWithText("2 selected").assertIsDisplayed()
        rule.onNodeWithText("Delete…").performClick()
        rule.onNodeWithText("Delete 2 comics?").assertIsDisplayed()
        rule.onNodeWithText("You can undo for 10 seconds, or restore from Recently deleted for 30 days.").assertIsDisplayed()
        rule.onNodeWithText("Cancel").performClick()
        assertTrue(deleted.isEmpty())
    }

    @Test
    fun confirmingTheDialogDeletesBothAndSaysSo() {
        val deleted = mutableListOf<List<String>>()
        show(onDelete = { deleted += it })
        rule.onNodeWithContentDescription("hulk-181").performTouchInput { longClick() }
        rule.onNodeWithContentDescription("thor-337").performClick()
        rule.onNodeWithText("Delete…").performClick()
        rule.onNodeWithText("Delete 2 comics").performClick()
        assertEquals(listOf(listOf("a", "b")), deleted)
        rule.onNodeWithText("2 comics deleted").assertIsDisplayed()
    }
}

private fun androidx.compose.ui.test.junit4.ComposeContentTestRule.onAllNodesWithTextCount(text: String): Int =
    this.onAllNodes(hasText(text)).fetchSemanticsNodes().size

/** The Recently deleted screen. */
@RunWith(AndroidJUnit4::class)
@Config(sdk = [34])
class RecentlyDeletedScreenTest {
    @get:Rule
    val rule = createComposeRule()

    private val zone = ZoneId.of("UTC")
    private val deleted = listOf(
        comic("a", "hulk-181", deletedAgoDays = 28),
        comic("b", "thor-337", "8.0", deletedAgoDays = 5),
        comic("c", "batman-404", "4.5", deletedAgoDays = 1),
    )

    private fun show(
        items: List<CollectionItem> = deleted,
        onBack: () -> Unit = {},
        onRestore: (List<String>) -> Unit = {},
        onPurge: (List<String>) -> Unit = {},
        onEmpty: () -> Unit = {},
    ) = rule.setContent {
        ComicGraderTheme {
            RecentlyDeletedScreen(items, NOW, onBack, onRestore, onPurge, onEmpty, zone = zone)
        }
    }

    @Test
    fun emptyStateExplainsTheThirtyDaysAndOffersTheWayBack() {
        var back = false
        show(items = emptyList(), onBack = { back = true })
        rule.onNodeWithText("Nothing in Recently deleted").assertIsDisplayed()
        rule.onNodeWithText("Back to collection").performClick()
        assertTrue(back)
    }

    @Test
    fun listsEachComicWithItsCountdownInWords() {
        show()
        rule.onNodeWithText("3 comics").assertIsDisplayed()
        rule.onNodeWithText("Comics you delete stay here for 30 days. After that they're deleted forever, along with their grades and defect photos.").assertIsDisplayed()
        // The test window is small, so rows below the fold exist but are not on screen.
        rule.onNodeWithText("Deleted Sep 11 · Expires in 2 days").assertExists()
        rule.onNodeWithText("Deleted Oct 4 · 25 days left").assertExists()
        rule.onNode(hasScrollAction()).performScrollToNode(hasText("Deleted Oct 8 · 29 days left"))
        rule.onNodeWithText("Deleted Oct 8 · 29 days left").assertExists()
    }

    @Test
    fun restoreNeedsNoConfirmAndConfirmsInASnackbar() {
        val restored = mutableListOf<List<String>>()
        show(onRestore = { restored += it })
        rule.onNodeWithContentDescription("thor-337").performClick() // not selecting: ignored
        rule.onAllNodes(hasText("Restore"))[1].performScrollTo().performClick()
        assertEquals(1, restored.size)
        rule.onNodeWithText("Restored thor-337").assertIsDisplayed()
    }

    @Test
    fun deleteForeverAlwaysAsksNamesTheBookAndCancelChangesNothing() {
        val purged = mutableListOf<List<String>>()
        show(onPurge = { purged += it })
        rule.onAllNodes(hasText("Delete forever"))[0].performClick()
        rule.onNodeWithText("Delete hulk-181 forever?").assertIsDisplayed()
        rule.onNodeWithText("This can't be undone. Their grades and defect photos will be erased.").assertIsDisplayed()
        rule.onNodeWithText("Cancel").performClick()
        assertTrue(purged.isEmpty())
    }

    @Test
    fun confirmingDeleteForeverPurgesAndOffersNoUndo() {
        val purged = mutableListOf<List<String>>()
        show(onPurge = { purged += it })
        rule.onAllNodes(hasText("Delete forever"))[0].performClick()
        rule.onAllNodes(hasText("Delete forever") and hasClickAction()).onLast().performClick() // the dialog's button
        assertEquals(listOf(listOf("a")), purged)
        rule.onNodeWithText("Deleted forever").assertIsDisplayed()
        assertEquals(0, rule.onAllNodesWithTextCount("Undo"))
    }

    @Test
    fun emptyStatesTheCountAndNeedsAConfirm() {
        var emptied = false
        show(onEmpty = { emptied = true })
        rule.onNodeWithContentDescription("More options").performClick()
        rule.onNodeWithText("Empty Recently deleted…").performClick()
        rule.onNodeWithText("Empty Recently deleted?").assertIsDisplayed()
        rule.onNodeWithText("All 3 comics will be deleted forever. This can't be undone.").assertIsDisplayed()
        assertTrue(!emptied)
        rule.onNodeWithText("Empty Recently deleted").performClick()
        assertTrue(emptied)
    }

    @Test
    fun longPressSelectsSeveralAndBulkDeleteForeverAsksWithTheCount() {
        val purged = mutableListOf<List<String>>()
        show(onPurge = { purged += it })
        rule.onNodeWithContentDescription("hulk-181").performTouchInput { longClick() }
        rule.onNodeWithContentDescription("thor-337").performClick()
        rule.onNodeWithText("2 selected").assertIsDisplayed()
        rule.onNodeWithText("Delete forever…").performClick()
        rule.onNodeWithText("Delete 2 comics forever?").assertIsDisplayed()
        rule.onNodeWithText("Delete 2 forever").performClick()
        assertEquals(listOf(listOf("a", "b")), purged)
    }
}

@androidx.compose.runtime.Composable
private fun TallBox(content: @androidx.compose.runtime.Composable () -> Unit) =
    androidx.compose.foundation.layout.Box(androidx.compose.ui.Modifier.requiredSize(360.dp, 2600.dp)) { content() }

/**
 * Recently deleted to the design (alpha plan M4.5, gaps G9 and G10; DESIGN.md, Recently deleted): search, the sorts
 * (expires, deleted, title; no value sort while prices are off), offline and error states, and where a removed
 * wanted comic came from. Written before the implementation.
 */
@RunWith(AndroidJUnit4::class)
@Config(sdk = [34])
class RecentlyDeletedDesignTest {
    @get:Rule
    val rule = createComposeRule()

    private val zone = ZoneId.of("UTC")
    private val deleted = listOf(
        comic("a", "hulk-181", deletedAgoDays = 28),
        comic("b", "thor-337", "8.0", deletedAgoDays = 5),
        comic("c", "batman-404", "4.5", deletedAgoDays = 1),
    )

    private fun show(
        items: List<CollectionItem> = deleted,
        status: DeletedListStatus = DeletedListStatus.Current,
        onRetry: (() -> Unit)? = null,
        onRestore: (List<String>) -> Unit = {},
    ) = rule.setContent {
        ComicGraderTheme {
            TallBox {
                RecentlyDeletedScreen(
                    items, NOW, onBack = {}, onRestore = onRestore, onPurge = {}, onEmpty = {}, zone = zone,
                    status = status, onRetry = onRetry,
                )
            }
        }
    }

    /** Row names from top to bottom. */
    private fun order(): List<String> = rule.onAllNodes(hasContentDescription("-", substring = true))
        .fetchSemanticsNodes()
        .sortedBy { it.positionInRoot.y }
        .map { it.config[SemanticsProperties.ContentDescription].first() }

    @Test
    fun theDefaultOrderIsSoonestToExpireFirst() {
        show()
        assertEquals(listOf("hulk-181", "thor-337", "batman-404"), order())
    }

    @Test
    fun theMenuSortsByDeletedMostRecentlyOrTitle() {
        show()
        rule.onNodeWithContentDescription("More options").performClick()
        rule.onNodeWithText("Deleted most recently").performClick()
        assertEquals(listOf("batman-404", "thor-337", "hulk-181"), order())
        rule.onNodeWithContentDescription("More options").performClick()
        rule.onNodeWithText("Title, A to Z").performClick()
        assertEquals(listOf("batman-404", "hulk-181", "thor-337"), order())
        rule.onNodeWithContentDescription("More options").performClick()
        // No value sort: prices are off for the alpha (M2.8).
        assertEquals(0, rule.onAllNodes(hasText("FMV", substring = true)).fetchSemanticsNodes().size)
        assertEquals(0, rule.onAllNodes(hasText("Value", substring = true)).fetchSemanticsNodes().size)
        rule.onNodeWithText("Expires soonest").performClick()
        assertEquals(listOf("hulk-181", "thor-337", "batman-404"), order())
    }

    @Test
    fun searchNarrowsTheListAndSaysWhenNothingMatches() {
        show()
        rule.onNodeWithText("Search deleted comics").performTextInput("THOR")
        assertEquals(listOf("thor-337"), order())
        rule.onNodeWithText("Search deleted comics").performTextReplacement("hulk zz")
        rule.onNodeWithText("No deleted comics match “hulk zz”").assertExists()
        rule.onNodeWithText("Clear search").performClick()
        assertEquals(3, order().size)
    }

    @Test
    fun offlineRestoreIsQueuedButDeleteForeverAndEmptyWaitForTheNode() {
        val restored = mutableListOf<List<String>>()
        show(status = DeletedListStatus.Offline(lastSyncedEpochMs = NOW), onRestore = { restored += it })
        rule.onNodeWithText("Offline · Delete forever and Empty need the grading node. A restore is sent when you reconnect.").assertExists()
        rule.onNodeWithText("Last synced Oct 9, 4:00 PM").assertExists()
        val forever = rule.onAllNodes(hasText("Delete forever") and hasClickAction())
        assertEquals(3, forever.fetchSemanticsNodes().size)
        forever.onFirst().assertIsNotEnabled()
        rule.onAllNodes(hasText("Restore") and hasClickAction()).onFirst().assertIsEnabled().performClick()
        assertEquals(listOf(listOf("a")), restored)
        rule.onNodeWithContentDescription("More options").performClick()
        rule.onNodeWithText("Empty Recently deleted…").assertIsNotEnabled()
    }

    @Test
    fun anErrorShowsTheRealErrorTheLastSyncAndRetryWithTheRowsStillThere() {
        var retried = 0
        show(
            status = DeletedListStatus.Failed("The grading node answered with an error (HTTP 503).", lastSyncedEpochMs = NOW),
            onRetry = { retried++ },
        )
        rule.onNodeWithText("Couldn't load Recently deleted").assertExists()
        rule.onNodeWithText("The grading node answered with an error (HTTP 503).").assertExists()
        rule.onNodeWithText("Last synced Oct 9, 4:00 PM").assertExists()
        rule.onNodeWithText("Retry").performClick()
        assertEquals(1, retried)
        assertEquals(3, order().size)
    }

    @Test
    fun aRemovedWantedComicSaysWhereItCameFrom() {
        show(items = listOf(comic("w", "detective-27", grade = "Not graded", deletedAgoDays = 2).copy(owned = false, wanted = true)))
        rule.onNodeWithText("From your wantlist").assertExists()
    }

    @Test
    fun theSyncStateBecomesTheScreensStatus() {
        assertEquals(DeletedListStatus.Current, recentlyDeletedStatus(null, null, NOW))
        assertEquals(DeletedListStatus.Offline(NOW), recentlyDeletedStatus(SyncFailure.OFFLINE, "timeout", NOW))
        assertEquals(
            DeletedListStatus.Failed("The grading node answered with an error (HTTP 503).", NOW),
            recentlyDeletedStatus(SyncFailure.SERVER, "HTTP 503", NOW),
        )
        assertEquals(
            DeletedListStatus.Failed("Your sign-in has run out. Sign in again to refresh.", null),
            recentlyDeletedStatus(SyncFailure.UNAUTHORIZED, "HTTP 401", null),
        )
        assertEquals(
            DeletedListStatus.Failed("The grading node's answer could not be read.", NOW),
            recentlyDeletedStatus(SyncFailure.BAD_RESPONSE, "bad json", NOW),
        )
    }
}
