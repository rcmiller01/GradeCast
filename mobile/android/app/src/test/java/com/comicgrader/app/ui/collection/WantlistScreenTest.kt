package com.comicgrader.app.ui.collection

import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performTextInput
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.comicgrader.app.collection.CollectionItem
import com.comicgrader.app.collection.sync.WantedComicInput
import com.comicgrader.app.collection.sync.WantlistAddResult
import com.comicgrader.app.ui.theme.ComicGraderTheme
import kotlin.test.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.annotation.Config

private fun wanted(id: String, title: String, issue: String?, publisher: String? = null, year: Int? = null, notes: String? = null) = CollectionItem(
    id = id, comicId = id, gradeStr = "Not graded", provenanceDisplay = "Not graded yet", totalDeduction = 0.0,
    acceptedAtEpochMs = 1_794_000_000_000, title = title, issueNumber = issue, publisher = publisher, year = year,
    notes = notes, fromServer = true, wanted = true,
)

/**
 * The Android wantlist screen (alpha plan M4.5, gap G5): the account's wanted comics, an add form with the fields the
 * server's wantlist takes, removal with Undo into Recently deleted, and "I have it now". Written before the screen.
 */
@RunWith(AndroidJUnit4::class)
@Config(sdk = [34])
class WantlistScreenTest {
    @get:Rule
    val rule = createComposeRule()

    private val detective = wanted("w1", "Detective Comics", "27", publisher = "DC", year = 1939, notes = "Any grade")
    private val xmen = wanted("w2", "X-Men", "1")

    @Test
    fun listsEachWantedComicWithItsDetails() {
        rule.setContent { ComicGraderTheme { WantlistScreen(items = listOf(detective, xmen)) } }
        rule.onNodeWithText("2 wanted").assertExists()
        rule.onNodeWithText("Detective Comics #27").performScrollTo().assertIsDisplayed()
        rule.onNodeWithText("DC · 1939").performScrollTo().assertIsDisplayed()
        rule.onNodeWithText("Any grade").performScrollTo().assertIsDisplayed()
        rule.onNodeWithText("X-Men #1").performScrollTo().assertIsDisplayed()
    }

    @Test
    fun anEmptyWantlistSaysHowToStart() {
        rule.setContent { ComicGraderTheme { WantlistScreen(items = emptyList<CollectionItem>()) } }
        rule.onNodeWithText("No wanted comics yet. Add one to start your list.").assertExists()
    }

    @Test
    fun addingNeedsATitleAndSendsWhatWasTyped() {
        val sent = mutableListOf<WantedComicInput>()
        rule.setContent {
            ComicGraderTheme {
                WantlistScreen(items = emptyList(), onAdd = { sent += it; WantlistAddResult.Added("w1", "Added Detective Comics #27 to your wantlist", alreadyThere = false) })
            }
        }
        rule.onNodeWithText("Add a comic").performScrollTo().performClick()
        rule.onNodeWithText("Add to wantlist").performScrollTo().assertIsNotEnabled()
        rule.onNodeWithText("Title").performTextInput("Detective Comics")
        rule.onNodeWithText("Issue").performTextInput("27")
        rule.onNodeWithText("Publisher").performTextInput("DC")
        rule.onNodeWithText("Year").performTextInput("1939")
        rule.onNodeWithText("Notes").performTextInput("Any grade")
        rule.onNodeWithText("Add to wantlist").performScrollTo().assertIsEnabled().performClick()
        rule.waitForIdle()
        assertEquals(listOf(WantedComicInput("Detective Comics", "27", "DC", 1939, "Any grade")), sent)
        rule.onNodeWithText("Added Detective Comics #27 to your wantlist").assertExists()
        // The form closes after a successful add.
        assertEquals(0, rule.onAllNodes(hasText("Add to wantlist")).fetchSemanticsNodes().size)
    }

    @Test
    fun theCatalogueIsSearchedAndAFoundIssueIsWantedWithATap() {
        val sent = mutableListOf<WantedComicInput>()
        val issue = com.comicgrader.app.collection.sync.CatalogIssue(gcdId = "123", title = "The Amazing Spider-Man",
            issueNumber = "300", publisher = "Marvel", year = 1963, publicationDate = "May 1988")
        rule.setContent {
            ComicGraderTheme {
                WantlistScreen(items = emptyList(),
                    onSearch = { com.comicgrader.app.collection.sync.CatalogSearch.Found(listOf(issue)) },
                    onAdd = { sent += it; WantlistAddResult.Added("w1", "Added The Amazing Spider-Man #300 to your wantlist", alreadyThere = false) })
            }
        }
        rule.onNodeWithText("Add a comic").performScrollTo().performClick()
        rule.onNodeWithText("Search the catalogue").performTextInput("Amazing Spider-Man #300")
        rule.onNodeWithText("Search").performScrollTo().performClick()
        rule.waitForIdle()
        rule.onNodeWithText("The Amazing Spider-Man #300").performScrollTo().assertIsDisplayed()
        rule.onNodeWithText("Marvel · May 1988").performScrollTo().assertIsDisplayed()
        rule.onNodeWithText("Want this").performScrollTo().performClick()
        rule.waitForIdle()
        assertEquals(123, sent.single().gcdIssueId)
        assertEquals(1988, sent.single().year)
        rule.onNodeWithText("Added The Amazing Spider-Man #300 to your wantlist").assertExists()
    }

    @Test
    fun aYearOutsideTheRangeIsCaughtBeforeSending() {
        var calls = 0
        rule.setContent { ComicGraderTheme { WantlistScreen(items = emptyList(), onAdd = { calls++; WantlistAddResult.NotAdded("x") }) } }
        rule.onNodeWithText("Add a comic").performScrollTo().performClick()
        rule.onNodeWithText("Title").performTextInput("Detective Comics")
        rule.onNodeWithText("Year").performTextInput("39")
        rule.onNodeWithText("Year must be between 1800 and 2100").assertExists()
        rule.onNodeWithText("Add to wantlist").performScrollTo().assertIsNotEnabled()
        assertEquals(0, calls)
    }

    @Test
    fun aFailedAddIsShownKeepsWhatWasTypedAndCanBePressedAgain() {
        var calls = 0
        rule.setContent {
            ComicGraderTheme {
                WantlistScreen(items = emptyList(), onAdd = { calls++; WantlistAddResult.NotAdded("Not added. Check your connection and try again.") })
            }
        }
        rule.onNodeWithText("Add a comic").performScrollTo().performClick()
        rule.onNodeWithText("Title").performTextInput("Detective Comics")
        rule.onNodeWithText("Add to wantlist").performScrollTo().performClick()
        rule.waitForIdle()
        rule.onNodeWithText("Not added. Check your connection and try again.").assertExists()
        rule.onNodeWithText("Detective Comics").assertExists()
        rule.onNodeWithText("Add to wantlist").performScrollTo().performClick()
        rule.waitForIdle()
        assertEquals(2, calls)
    }

    @Test
    fun removingIsImmediateWithTenSecondsToUndo() {
        val removed = mutableListOf<String>()
        val undone = mutableListOf<String>()
        rule.setContent {
            ComicGraderTheme { WantlistScreen(items = listOf(detective), onRemove = { removed += it }, onUndoRemove = { undone += it }) }
        }
        rule.onNodeWithText("Remove").performScrollTo().performClick()
        assertEquals(listOf("w1"), removed)
        rule.onNodeWithText("Detective Comics #27 removed from your wantlist").assertExists()
        rule.onNodeWithText("Undo").performClick()
        rule.waitForIdle()
        assertEquals(listOf("w1"), undone)
    }

    @Test
    fun iHaveItNowMovesItIntoTheCollection() {
        val got = mutableListOf<String>()
        rule.setContent { ComicGraderTheme { WantlistScreen(items = listOf(detective), onHaveIt = { got += it }) } }
        rule.onNodeWithText("I have it now").performScrollTo().performClick()
        assertEquals(listOf("w1"), got)
        rule.onNodeWithText("Detective Comics #27 is in your collection now").assertExists()
    }

    @Test
    fun aViewOnlyPhoneShowsTheListButCannotChangeIt() {
        rule.setContent { ComicGraderTheme { WantlistScreen(items = listOf(detective), access = WantlistAccess.VIEW_ONLY, onHaveIt = {}) } }
        rule.onNodeWithText("Detective Comics #27").performScrollTo().assertIsDisplayed()
        rule.onNodeWithText("This phone can show your wantlist but not change it", substring = true).assertExists()
        for (control in listOf("Add a comic", "Remove", "I have it now")) {
            assertEquals(0, rule.onAllNodes(hasText(control)).fetchSemanticsNodes().size, control)
        }
    }

    @Test
    fun withSyncOffThePhoneSaysWhereTheWantlistIs() {
        rule.setContent { ComicGraderTheme { WantlistScreen(items = emptyList(), access = WantlistAccess.SYNC_OFF) } }
        rule.onNodeWithText("Collection sync is off for this account", substring = true).assertExists()
        assertEquals(0, rule.onAllNodes(hasText("Add a comic")).fetchSemanticsNodes().size)
    }

    @Test
    fun aNoteSaysWhenTheListMayBeOutOfDate() {
        rule.setContent { ComicGraderTheme { WantlistScreen(items = listOf(detective), syncNote = "Offline, showing your last sync") } }
        rule.onNodeWithText("Offline, showing your last sync").assertExists()
    }
}
