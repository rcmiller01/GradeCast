package com.comicgrader.app.ui.collection

import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.requiredSize
import androidx.compose.ui.Modifier
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.unit.dp
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.comicgrader.app.collection.CollectionItem
import com.comicgrader.app.collection.sync.ReviewEntry
import com.comicgrader.app.collection.sync.SyncedItem
import com.comicgrader.app.ui.theme.ComicGraderTheme
import kotlin.test.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.annotation.Config

@androidx.compose.runtime.Composable
private fun Tall(content: @androidx.compose.runtime.Composable () -> Unit) =
    Box(Modifier.requiredSize(360.dp, 2600.dp)) { content() }

private fun saved(id: String, title: String, issue: String, grade: String = "7.5", deletedAt: Long? = null) = CollectionItem(
    id = id, comicId = "job-$id", gradeStr = grade, provenanceDisplay = "Graded", totalDeduction = 0.0, acceptedAtEpochMs = 1_780_000_000_000,
    title = title, issueNumber = issue, publisher = "Marvel", year = 1974, deletedAtEpochMs = deletedAt,
)

private fun inCollection(id: String, title: String, issue: String, grade: Double? = 7.5, value: Double? = 640.0) = SyncedItem(
    id = id, title = title, issueNumber = issue, publisher = "Marvel", year = 1974, grade = grade, fmvValue = value, changeSeq = 1,
)

@RunWith(AndroidJUnit4::class)
@Config(sdk = [34])
class MigrationReviewUiTest {
    @get:Rule
    val rule = createComposeRule()

    private val one = ReviewEntry(saved("h", "Hulk", "181"), listOf(inCollection("s-h", "Hulk", "181")))

    private fun show(entries: List<ReviewEntry>, same: (String, String) -> Unit = { _, _ -> }, separate: (String) -> Unit = {}, back: () -> Unit = {}) =
        rule.setContent { ComicGraderTheme { Tall { MigrationReviewScreen(entries, onSame = same, onSeparate = separate, onBack = back) } } }

    @Test
    fun explainsWhatThisIsAndShowsBothSidesOfEachLookalike() {
        show(listOf(one))
        // The tall test box is centred in a small window, so its header sits off screen: check it exists.
        rule.onNodeWithText("Saved comics to review").assertExists()
        rule.onNodeWithText("Saved on this phone", substring = true).assertExists()
        rule.onNodeWithText("In your collection", substring = true).assertExists()
        assertEquals(2, rule.onAllNodesWithText("Hulk #181", substring = true).fetchSemanticsNodes().size)
        rule.onNodeWithText("$640.00", substring = true).assertExists()
    }

    @Test
    fun sameComicReportsTheSavedComicAndTheRowItIsTheSameAs() {
        var got: Pair<String, String>? = null
        show(listOf(one), same = { l, s -> got = l to s })
        rule.onNodeWithText("Same comic").performClick()
        assertEquals("h" to "s-h", got?.let { it.first.removePrefix("") to it.second })
    }

    @Test
    fun separateCopyReportsTheSavedComic() {
        var got: String? = null
        show(listOf(one), separate = { got = it })
        rule.onNodeWithText("Separate copy").performClick()
        assertEquals("h", got)
    }

    @Test
    fun severalCandidatesEachGetTheirOwnSameComicButton() {
        val entry = ReviewEntry(saved("h", "Hulk", "181"), listOf(inCollection("s1", "Hulk", "181"), inCollection("s2", "Hulk", "181", grade = 6.0)))
        var got: String? = null
        show(listOf(entry), same = { _, s -> got = s })
        assertEquals(2, rule.onAllNodesWithText("Same comic").fetchSemanticsNodes().size)
        rule.onAllNodesWithText("Same comic")[1].performClick()
        assertEquals("s2", got)
    }

    @Test
    fun anEntryWithNoCandidatesLeftOnlyOffersSeparateCopy() {
        show(listOf(ReviewEntry(saved("h", "Hulk", "181"), emptyList())))
        assertEquals(0, rule.onAllNodes(hasText("Same comic")).fetchSemanticsNodes().size)
        rule.onNodeWithText("Separate copy").assertExists()
    }

    @Test
    fun aSavedComicThatWasDeletedOnThePhoneSaysSo() {
        show(listOf(ReviewEntry(saved("h", "Hulk", "181", deletedAt = 1_785_000_000_000), listOf(inCollection("s-h", "Hulk", "181")))))
        rule.onNodeWithText("deleted on this phone", substring = true).assertExists()
    }

    @Test
    fun nothingLeftSaysSoAndBackWorks() {
        var backs = 0
        show(emptyList(), back = { backs++ })
        rule.onNodeWithText("Nothing left to review").assertExists()
        rule.onNodeWithContentDescription("Back").performClick()
        assertEquals(1, backs)
    }
}

@RunWith(AndroidJUnit4::class)
@Config(sdk = [34])
class ReviewMenuEntryTest {
    @get:Rule
    val rule = createComposeRule()

    private val book = CollectionItem(id = "a", comicId = "a", gradeStr = "9.0", provenanceDisplay = "Graded", totalDeduction = 0.0, acceptedAtEpochMs = 1, title = "Hulk", fromServer = true)

    @Test
    fun theOverflowMenuOffersTheReviewWithItsCount() {
        var opened = 0
        rule.setContent { ComicGraderTheme { Tall { CollectionListScreen(items = listOf(book), reviewCount = 2, onOpenReview = { opened++ }) } } }
        rule.onNodeWithContentDescription("More options").performClick()
        rule.onNodeWithText("Saved comics to review · 2").performClick()
        assertEquals(1, opened)
    }

    @Test
    fun noReviewEntryWhenThereIsNothingToReview() {
        rule.setContent { ComicGraderTheme { Tall { CollectionListScreen(items = listOf(book)) } } }
        rule.onNodeWithContentDescription("More options").performClick()
        assertEquals(0, rule.onAllNodes(hasText("Saved comics to review", substring = true)).fetchSemanticsNodes().size)
    }
}
