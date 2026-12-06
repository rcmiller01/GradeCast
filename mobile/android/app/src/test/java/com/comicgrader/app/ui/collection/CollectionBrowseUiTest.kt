package com.comicgrader.app.ui.collection

import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.requiredSize
import androidx.compose.ui.Modifier
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.unit.dp
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.assertIsSelected
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.longClick
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performTouchInput
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.comicgrader.app.collection.CollectionItem
import com.comicgrader.app.collection.CollectionSort
import com.comicgrader.app.ui.theme.ComicGraderTheme
import kotlin.test.assertEquals
import kotlin.test.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.annotation.Config

/** The test window is small, so give the screen a tall box and every card is composed and on screen. */
@androidx.compose.runtime.Composable
private fun Tall(content: @androidx.compose.runtime.Composable () -> Unit) =
    Box(Modifier.requiredSize(360.dp, 2600.dp)) { content() }

private fun book(
    id: String, comicId: String, grade: String, at: Long, title: String? = null, issue: String? = null,
    publisher: String? = null, year: Int? = null, deleted: Long? = null,
) = CollectionItem(
    id = id, comicId = comicId, gradeStr = grade, provenanceDisplay = "Graded, user-adjusted", totalDeduction = 1.25,
    owned = true, acceptedAtEpochMs = at, title = title, issueNumber = issue, publisher = publisher, year = year,
    deletedAtEpochMs = deleted,
)

@RunWith(AndroidJUnit4::class)
@Config(sdk = [34])
class CollectionBookPageTest {
    @get:Rule
    val rule = createComposeRule()

    private val hulk = book("a", "job-181", "9.4", 1_790_000_000_000, "Hulk", "181", "Marvel", 1974)

    private fun show(item: CollectionItem = hulk, onBack: () -> Unit = {}, onDelete: () -> Unit = {}, onUndo: () -> Unit = {}) =
        rule.setContent { ComicGraderTheme { CollectionDetailScreen(item, onBack, onDelete, onUndo) } }

    @Test
    fun showsTheNameGradeProvenanceAndTheRecordedFacts() {
        show()
        rule.onNodeWithText("Hulk #181").assertIsDisplayed()
        rule.onNodeWithText("9.4").assertIsDisplayed()
        rule.onNodeWithText("Graded, user-adjusted").assertIsDisplayed()
        // The facts sit below the grade, so on a small window they are on the page but scrolled out of view.
        rule.onNodeWithText("Marvel").performScrollTo().assertIsDisplayed()
        rule.onNodeWithText("1974").performScrollTo().assertIsDisplayed()
        rule.onNodeWithText("1.25").performScrollTo().assertIsDisplayed()
        rule.onNodeWithText("job-181").performScrollTo().assertIsDisplayed()
    }

    @Test
    fun aComicWithNoIdentityIsNamedByItsIdAndSkipsTheRowsItDoesNotHave() {
        show(book("b", "job-9", "8.0", 1))
        rule.onNodeWithText("Comic ID").performScrollTo().assertIsDisplayed()
        assertEquals(0, rule.onAllNodes(hasText("Publisher")).fetchSemanticsNodes().size)
        assertEquals(0, rule.onAllNodes(hasText("Year")).fetchSemanticsNodes().size)
    }

    @Test
    fun backAndDeleteAreReported() {
        var back = false
        var deleted = false
        show(onBack = { back = true }, onDelete = { deleted = true })
        rule.onNodeWithContentDescription("Back").performClick()
        rule.onNodeWithText("Delete").performScrollTo().performClick()
        assertTrue(back && deleted)
    }

    @Test
    fun afterADeleteThePageSaysSoAndOffersUndoInsteadOfDelete() {
        var undone = false
        show(item = hulk.copy(deletedAtEpochMs = 5), onUndo = { undone = true })
        rule.onNodeWithText("Deleted. It stays in Recently deleted for 30 days.").assertIsDisplayed()
        assertEquals(0, rule.onAllNodes(hasText("Delete")).fetchSemanticsNodes().size)
        rule.onNodeWithText("Undo").performClick()
        assertTrue(undone)
    }
}

@RunWith(AndroidJUnit4::class)
@Config(sdk = [34])
class CollectionBrowseTest {
    @get:Rule
    val rule = createComposeRule()

    private val items = listOf(
        book("a", "hulk-181", "9.4", 300, "Hulk", "181"),
        book("b", "asm-129", "8.0", 100, "Amazing Spider-Man", "129"),
        book("c", "thor-337", "4.5", 200, "Thor", "337"),
    )

    private fun cardOrder(): List<String> =
        listOf("Hulk #181", "Amazing Spider-Man #129", "Thor #337")
            .sortedBy { name -> rule.onNodeWithContentDescription(name).fetchSemanticsNode().boundsInRoot.let { it.top * 10_000 + it.left } }

    @Test
    fun tappingACardOpensItsBookPage() {
        val opened = mutableListOf<String>()
        rule.setContent { ComicGraderTheme { Tall { CollectionListScreen(items, onOpenItem = { opened += it }) } } }
        rule.onNodeWithContentDescription("Amazing Spider-Man #129").performClick()
        assertEquals(listOf("b"), opened)
    }

    @Test
    fun whileSelectingATapSelectsInsteadOfOpening() {
        val opened = mutableListOf<String>()
        rule.setContent { ComicGraderTheme { Tall { CollectionListScreen(items, onOpenItem = { opened += it }) } } }
        rule.onNodeWithContentDescription("Hulk #181").performTouchInput { longClick() }
        rule.onNodeWithContentDescription("Thor #337").performClick()
        // (The tall test box overflows the window at the top, so check it exists rather than that it is on screen.)
        rule.onNodeWithText("2 selected").assertExists()
        assertTrue(opened.isEmpty())
    }

    @Test
    fun theOverflowMenuListsEverySortMarksTheCurrentOneAndReportsAChange() {
        val chosen = mutableListOf<CollectionSort>()
        rule.setContent {
            ComicGraderTheme { CollectionListScreen(items, sort = CollectionSort.GRADE_HIGH, onSortChange = { chosen += it }) }
        }
        rule.onNodeWithContentDescription("More options").performClick()
        rule.onNodeWithText("SORT BY").assertIsDisplayed()
        CollectionSort.LOCAL_OPTIONS.forEach { rule.onNodeWithText(it.label).assertIsDisplayed() }
        rule.onNodeWithText("Recently deleted").assertIsDisplayed()
        rule.onNodeWithText("Grade, high to low").assertIsSelected()
        rule.onNodeWithText("Name, A to Z").performClick()
        assertEquals(listOf(CollectionSort.NAME_AZ), chosen)
    }

    @Test
    fun theGridFollowsTheChosenSort() {
        rule.setContent { ComicGraderTheme { Tall { CollectionListScreen(items, sort = CollectionSort.NAME_AZ) } } }
        assertEquals(listOf("Amazing Spider-Man #129", "Hulk #181", "Thor #337"), cardOrder())
    }

    @Test
    fun theGridFollowsGradeHighToLowToo() {
        rule.setContent { ComicGraderTheme { Tall { CollectionListScreen(items, sort = CollectionSort.GRADE_HIGH) } } }
        assertEquals(listOf("Hulk #181", "Amazing Spider-Man #129", "Thor #337"), cardOrder())
    }

    @Test
    fun tappingADashboardRowOpensItsBookPage() {
        val opened = mutableListOf<String>()
        rule.setContent { ComicGraderTheme { CollectionDashboardScreen(items, onOpenItem = { opened += it }) } }
        rule.onNodeWithText("Thor #337").performScrollTo().performClick()
        assertEquals(listOf("c"), opened)
    }
}
