package com.comicgrader.app.ui.collection

import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.requiredSize
import androidx.compose.ui.Modifier
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertTextContains
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.performTextReplacement
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.longClick
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performTouchInput
import androidx.compose.ui.unit.dp
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.comicgrader.app.collection.CollectionItem
import com.comicgrader.app.collection.CollectionSort
import com.comicgrader.app.ui.theme.ComicGraderTheme
import kotlin.test.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.annotation.Config

@androidx.compose.runtime.Composable
private fun Tall(content: @androidx.compose.runtime.Composable () -> Unit) =
    Box(Modifier.requiredSize(360.dp, 2600.dp)) { content() }

private fun served(
    id: String, title: String, issue: String, grade: String = "9.4", fmv: Double? = null, at: String? = null,
    character: String? = null, deleted: Long? = null,
) = CollectionItem(
    id = id, comicId = id, gradeStr = grade, provenanceDisplay = "Graded", totalDeduction = 0.0, owned = true,
    acceptedAtEpochMs = 1_790_000_000_000, title = title, issueNumber = issue, publisher = "Marvel", year = 1974,
    deletedAtEpochMs = deleted, fmvValue = fmv, fmvUpdated = at, primaryCharacter = character, fromServer = true,
)

/** Screens fed by the synced cache: value and character show up, and actions the server cannot yet take are absent. */
@RunWith(AndroidJUnit4::class)
@Config(sdk = [34])
class SyncedCollectionUiTest {
    @get:Rule
    val rule = createComposeRule()

    private val hulk = served("a", "Hulk", "181", fmv = 120.0, at = "2026-10-01T00:00:00+00:00", character = "Hulk")
    private val noValue = served("b", "Batman", "1")

    @Test
    fun theBookPageShowsValueWithItsDateAndTheCharacter() {
        rule.setContent { ComicGraderTheme { CollectionDetailScreen(hulk, {}, {}, {}, readOnly = true) } }
        rule.onNodeWithText("Value").performScrollTo().assertIsDisplayed()
        rule.onNodeWithText("$120.00 as of Oct 1, 2026").performScrollTo().assertIsDisplayed()
        rule.onNodeWithText("Character").performScrollTo().assertIsDisplayed()
        rule.onNodeWithText("Hulk", substring = false, ignoreCase = false).assertExists()
    }

    @Test
    fun aBookWithNoValueSaysSoInsteadOfShowingZero() {
        rule.setContent { ComicGraderTheme { CollectionDetailScreen(noValue, {}, {}, {}, readOnly = true) } }
        rule.onNodeWithText("No value yet").performScrollTo().assertIsDisplayed()
        assertEquals(0, rule.onAllNodes(hasText("$0", substring = true)).fetchSemanticsNodes().size)
    }

    @Test
    fun theBookPageHidesTheLocalOnlyDeductionAndTheDeleteButtonWhenReadOnly() {
        rule.setContent { ComicGraderTheme { CollectionDetailScreen(hulk, {}, {}, {}, readOnly = true) } }
        assertEquals(0, rule.onAllNodes(hasText("Total deduction")).fetchSemanticsNodes().size)
        assertEquals(0, rule.onAllNodes(hasText("Delete")).fetchSemanticsNodes().size)
    }

    @Test
    fun aLocalBookPageStillShowsTheDeductionAndDelete() {
        val local = hulk.copy(fromServer = false, fmvValue = null, fmvUpdated = null, totalDeduction = 1.25)
        rule.setContent { ComicGraderTheme { CollectionDetailScreen(local, {}, {}, {}) } }
        rule.onNodeWithText("Total deduction").performScrollTo().assertIsDisplayed()
        rule.onNodeWithText("Delete").performScrollTo().assertIsDisplayed()
    }

    @Test
    fun cardsShowTheValueAndTheSortMenuOffersValueAndCharacter() {
        rule.setContent {
            ComicGraderTheme {
                Tall { CollectionListScreen(items = listOf(hulk, noValue), readOnly = true, sortOptions = CollectionSort.SYNCED_OPTIONS) }
            }
        }
        rule.onNodeWithText("$120.00 · Graded", substring = true).assertExists()
        rule.onNodeWithContentDescription("More options").performClick()
        rule.onNodeWithText("Value, high to low").assertIsDisplayed()
        rule.onNodeWithText("Value, low to high").assertIsDisplayed()
        rule.onNodeWithText("Character, A to Z").assertIsDisplayed()
    }

    @Test
    fun theLocalListDoesNotOfferValueOrCharacter() {
        rule.setContent { ComicGraderTheme { Tall { CollectionListScreen(items = listOf(noValue.copy(fromServer = false))) } } }
        rule.onNodeWithContentDescription("More options").performClick()
        assertEquals(0, rule.onAllNodes(hasText("Value, high to low")).fetchSemanticsNodes().size)
        assertEquals(0, rule.onAllNodes(hasText("Character, A to Z")).fetchSemanticsNodes().size)
    }

    @Test
    fun aReadOnlyListCannotBeSelectedForDeletion() {
        var deleted: List<String>? = null
        rule.setContent {
            ComicGraderTheme { Tall { CollectionListScreen(items = listOf(hulk), readOnly = true, onDelete = { deleted = it }) } }
        }
        rule.onNodeWithContentDescription("Hulk #181").performTouchInput { longClick() }
        assertEquals(0, rule.onAllNodes(hasText("Delete")).fetchSemanticsNodes().size)
        assertEquals(null, deleted)
    }

    @Test
    fun aReadOnlyRecentlyDeletedListOffersNoRestoreOrPurge() {
        val gone = hulk.copy(deletedAtEpochMs = 1_790_000_000_000)
        rule.setContent {
            ComicGraderTheme {
                Tall { RecentlyDeletedScreen(items = listOf(gone), nowEpochMs = 1_790_000_000_000, onBack = {}, onRestore = {}, onPurge = {}, onEmpty = {}, readOnly = true) }
            }
        }
        rule.onNodeWithContentDescription("Hulk #181", substring = true).performTouchInput { longClick() }
        assertEquals(0, rule.onAllNodes(hasText("Restore")).fetchSemanticsNodes().size)
        // The overflow menu only sorts: Empty is not offered while the node keeps this phone read-only.
        rule.onNodeWithContentDescription("More options").performClick()
        rule.onNodeWithText("Title, A to Z").assertExists()
        assertEquals(0, rule.onAllNodes(hasText("Empty Recently deleted", substring = true)).fetchSemanticsNodes().size)
        assertEquals(0, rule.onAllNodes(hasText("Delete forever")).fetchSemanticsNodes().size)
        // Read-only is the node's choice for this account, not a missing feature (the write path exists since phase 3).
        rule.onNodeWithText("This phone can show Recently deleted but not change it. Restore or delete comics on the web.").assertExists()
    }

    @Test
    fun theListCanShowWhySomethingMayBeOutOfDate() {
        rule.setContent {
            ComicGraderTheme { Tall { CollectionListScreen(items = listOf(hulk), readOnly = true, syncNote = "Offline, showing your last sync") } }
        }
        // The tall test box is centred in a small window, so its header sits off screen: check it exists.
        rule.onNodeWithText("Offline, showing your last sync").assertExists()
    }

    @Test
    fun aNoticeStaysUntilTheUserDismissesIt() {
        var dismissed = 0
        rule.setContent {
            ComicGraderTheme {
                Tall { CollectionListScreen(items = listOf(hulk), readOnly = true, syncNote = "Updated elsewhere: kept the newer notes", onDismissNote = { dismissed++ }) }
            }
        }
        rule.onNodeWithText("Updated elsewhere: kept the newer notes", substring = true).performClick()
        assertEquals(1, dismissed)
    }

    @Test
    fun aNoteWithoutADismissHandlerIsJustText() {
        var dismissed = 0
        rule.setContent {
            ComicGraderTheme { Tall { CollectionListScreen(items = listOf(hulk), readOnly = true, syncNote = "Offline, showing your last sync") } }
        }
        rule.onNodeWithText("Offline, showing your last sync").performClick()
        assertEquals(0, dismissed)
    }

    @Test
    fun noNoteMeansNoExtraLine() {
        rule.setContent { ComicGraderTheme { Tall { CollectionListScreen(items = listOf(hulk), readOnly = true) } } }
        assertEquals(0, rule.onAllNodes(hasText("Offline", substring = true)).fetchSemanticsNodes().size)
    }
}

@RunWith(AndroidJUnit4::class)
@Config(sdk = [34])
class SyncedDashboardUiTest {
    @get:Rule
    val rule = createComposeRule()

    private fun priced(id: String, fmv: Double?, at: String? = "2026-10-01T12:00:00+00:00") = CollectionItem(
        id = id, comicId = id, gradeStr = "9.0", provenanceDisplay = "Graded", totalDeduction = 0.0, acceptedAtEpochMs = 1,
        title = "Book $id", fmvValue = fmv, fmvUpdated = if (fmv != null) at else null, fromServer = true,
    )

    @Test
    fun theDashboardShowsTheTotalItsCoverageAndTheOldestPriceDate() {
        rule.setContent { ComicGraderTheme { CollectionDashboardScreen(items = listOf(priced("a", 100.0), priced("b", 50.5), priced("c", null))) } }
        rule.onNodeWithText("$150.50").assertIsDisplayed()
        rule.onNodeWithText("2 of 3 comics priced", substring = true).assertIsDisplayed()
        rule.onNodeWithText("Prices as of Oct 1, 2026", substring = true).assertIsDisplayed()
        assertEquals(0, rule.onAllNodes(hasText("Value history will appear", substring = true)).fetchSemanticsNodes().size)
    }

    @Test
    fun theLocalDashboardKeepsItsOldMessage() {
        val local = priced("a", null).copy(fromServer = false)
        rule.setContent { ComicGraderTheme { CollectionDashboardScreen(items = listOf(local)) } }
        rule.onNodeWithText("Value history will appear when pricing is available.").assertIsDisplayed()
    }

    @Test
    fun noPricesYetSaysSoInsteadOfZero() {
        rule.setContent { ComicGraderTheme { CollectionDashboardScreen(items = listOf(priced("a", null))) } }
        rule.onNodeWithText("No prices yet", substring = true).assertIsDisplayed()
        assertEquals(0, rule.onAllNodes(hasText("$0", substring = true)).fetchSemanticsNodes().size)
    }
}

@RunWith(AndroidJUnit4::class)
@Config(sdk = [34])
class SyncedEditUiTest {
    @get:Rule
    val rule = createComposeRule()

    private val book = CollectionItem(
        id = "a", comicId = "job-1", gradeStr = "9.0", provenanceDisplay = "Graded", totalDeduction = 0.0, acceptedAtEpochMs = 1_790_000_000_000,
        title = "Hulk", issueNumber = "181", publisher = "Marvel", year = 1974, fromServer = true,
        notes = "bought at a show", purchasePrice = 12.5, location = "Box 4",
    )

    private fun show(item: CollectionItem = book, onEdit: ((com.comicgrader.app.collection.sync.EditFields) -> Unit)?) =
        rule.setContent { ComicGraderTheme { CollectionDetailScreen(item, {}, {}, {}, readOnly = onEdit == null, onEdit = onEdit) } }

    @Test
    fun theBookPageShowsTheUsersOwnDetails() {
        show(onEdit = null)
        rule.onNodeWithText("bought at a show").performScrollTo().assertIsDisplayed()
        rule.onNodeWithText("Box 4").performScrollTo().assertIsDisplayed()
        rule.onNodeWithText("$12.50").performScrollTo().assertIsDisplayed()
    }

    @Test
    fun withoutAnEditHandlerThereIsNoEditButton() {
        show(onEdit = null)
        assertEquals(0, rule.onAllNodes(hasText("Edit")).fetchSemanticsNodes().size)
    }

    @Test
    fun editOpensADialogPrefilledWithTheCurrentValues() {
        show(onEdit = {})
        rule.onNodeWithText("Edit").performScrollTo().performClick()
        rule.onNodeWithText("Edit details").assertIsDisplayed()
        rule.onNodeWithTag("edit-notes").assertTextContains("bought at a show")
        rule.onNodeWithTag("edit-price").assertTextContains("12.50")
        rule.onNodeWithTag("edit-location").assertTextContains("Box 4")
    }

    @Test
    fun saveReportsOnlyWhatChanged() {
        var got: com.comicgrader.app.collection.sync.EditFields? = null
        show(onEdit = { got = it })
        rule.onNodeWithText("Edit").performScrollTo().performClick()
        rule.onNodeWithTag("edit-notes").performTextReplacement("signed copy")
        rule.onNodeWithTag("edit-price").performTextReplacement("20")
        rule.onNodeWithText("Save").performClick()
        assertEquals(com.comicgrader.app.collection.sync.EditFields(notes = "signed copy", purchasePrice = 20.0), got)
    }

    @Test
    fun savingWithNothingChangedSendsNothing() {
        var calls = 0
        show(onEdit = { calls++ })
        rule.onNodeWithText("Edit").performScrollTo().performClick()
        rule.onNodeWithText("Save").performClick()
        assertEquals(0, calls)
    }

    @Test
    fun clearingTheNoteIsAChange() {
        var got: com.comicgrader.app.collection.sync.EditFields? = null
        show(onEdit = { got = it })
        rule.onNodeWithText("Edit").performScrollTo().performClick()
        rule.onNodeWithTag("edit-notes").performTextReplacement("")
        rule.onNodeWithText("Save").performClick()
        assertEquals(com.comicgrader.app.collection.sync.EditFields(notes = ""), got)
    }

    @Test
    fun anUnreadablePriceKeepsTheDialogOpenAndExplains() {
        var calls = 0
        show(onEdit = { calls++ })
        rule.onNodeWithText("Edit").performScrollTo().performClick()
        rule.onNodeWithTag("edit-price").performTextReplacement("abc")
        rule.onNodeWithText("Save").performClick()
        rule.onNodeWithText("Enter a price like 12.50").assertIsDisplayed()
        assertEquals(0, calls)
    }

    @Test
    fun cancelDiscards() {
        var calls = 0
        show(onEdit = { calls++ })
        rule.onNodeWithText("Edit").performScrollTo().performClick()
        rule.onNodeWithTag("edit-notes").performTextReplacement("zzz")
        rule.onNodeWithText("Cancel").performClick()
        assertEquals(0, calls)
        assertEquals(0, rule.onAllNodes(hasText("Edit details")).fetchSemanticsNodes().size)
    }

    @Test
    fun aDeletedComicCannotBeEdited() {
        show(book.copy(deletedAtEpochMs = 1_790_000_000_000), onEdit = {})
        assertEquals(0, rule.onAllNodes(hasText("Edit")).fetchSemanticsNodes().size)
    }
}
