package com.comicgrader.app.ui.collection

import androidx.compose.foundation.verticalScroll
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.hasContentDescription
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.comicgrader.app.collection.CollectionItem
import com.comicgrader.app.collection.sync.MarketMatch
import com.comicgrader.app.collection.sync.MarketPoint
import com.comicgrader.app.collection.sync.MarketValue
import com.comicgrader.app.collection.sync.MarketValueAnswer
import com.comicgrader.app.collection.sync.MarketValueApi
import com.comicgrader.app.collection.sync.MarketValueRepository
import com.comicgrader.app.collection.sync.RefreshPrices
import com.comicgrader.app.ui.theme.ComicGraderTheme
import kotlin.test.assertEquals
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.annotation.Config
import retrofit2.HttpException
import retrofit2.Response

private class FakeMarketValues(
    var read: () -> MarketValueAnswer,
    var refreshed: () -> MarketValueAnswer = read,
) : MarketValueApi {
    val asked = mutableListOf<String>()
    override suspend fun get(itemId: String): MarketValueAnswer { asked += "get $itemId"; return read() }
    override suspend fun refresh(itemId: String, body: RefreshPrices): MarketValueAnswer { asked += "refresh $itemId"; return refreshed() }
    override suspend fun list(): com.comicgrader.app.collection.sync.MarketValueList = com.comicgrader.app.collection.sync.MarketValueList()
}

private fun httpError(code: Int, body: String): Nothing =
    throw HttpException(Response.error<Any>(code, body.toResponseBody()))

private val matched = MarketValueAnswer(
    match = MarketMatch(state = "matched", productId = "p1", productName = "Amazing Spider-Man #300", matchedBy = "owner"),
    value = MarketValue(
        grade = "5.5", lowGrade = "5.0", low = 100.5, highGrade = "6.0", high = 125.0, average = 112.75,
        publishedGrades = listOf("2.0", "4.0", "6.0"), fetchedAt = "2026-11-14T12:00:00+00:00",
    ),
    history = listOf(MarketPoint("2026-11-14", 36.95), MarketPoint("2026-11-16", 40.0)),
)

/**
 * The market value card on the Android book page (Robert, 15 Nov): the value, the matched PriceCharting comic, the
 * chart and "Get today's prices". Picking the comic stays on the web. Written before the card.
 */
@RunWith(AndroidJUnit4::class)
@Config(sdk = [34])
class MarketValueCardTest {
    @get:Rule
    val rule = createComposeRule()

    private fun show(api: FakeMarketValues) =
        rule.setContent {
            ComicGraderTheme {
                // The book page scrolls; so does the card under test.
                androidx.compose.foundation.layout.Column(
                    androidx.compose.ui.Modifier.verticalScroll(androidx.compose.foundation.rememberScrollState()),
                ) { MarketValueCard(itemId = "item-42", repository = MarketValueRepository(api)) }
            }
        }

    @Test
    fun aMatchedComicShowsItsPricesTheMatchAndTheChart() {
        val api = FakeMarketValues({ matched })
        show(api)
        rule.onNodeWithText("Market value").assertExists()
        rule.onNodeWithText("At 5.0 (below)").assertExists()
        rule.onNodeWithText("$100.50").assertExists()
        rule.onNodeWithText("At 6.0 (above)").assertExists()
        rule.onNodeWithText("Average, your value").assertExists()
        rule.onNodeWithText("$112.75").assertExists()
        rule.onNodeWithText("Matched to Amazing Spider-Man #300", substring = true).assertExists()
        rule.onNode(hasContentDescription("Your value from Nov 14, 2026 ($36.95) to Nov 16, 2026 ($40.00)")).assertExists()
        rule.onNodeWithText("Up $3.05 since Nov 14, 2026").assertExists()
        rule.onNodeWithText("Get today's prices").performScrollTo().assertIsDisplayed()
        assertEquals(listOf("get item-42"), api.asked)
    }

    @Test
    fun anAccountThatMayNotSeeValuesSeesNoCard() {
        show(FakeMarketValues({ httpError(404, """{"detail":"Not found"}""") }))
        rule.waitForIdle()
        rule.onNodeWithText("Market value").assertDoesNotExist()
    }

    @Test
    fun anUnmatchedComicIsPickedOnTheWebWithNoButton() {
        show(FakeMarketValues({ MarketValueAnswer(match = MarketMatch(state = "candidates")) }))
        rule.onNodeWithText("Pick which PriceCharting comic this is on the web.").assertExists()
        rule.onNodeWithText("Get today's prices").assertDoesNotExist()
    }

    @Test
    fun todaysPricesReplaceTheCard() {
        val api = FakeMarketValues({ matched }, refreshed = { matched.copy(value = matched.value!!.copy(average = 120.0)) })
        show(api)
        rule.onNodeWithText("Get today's prices").performScrollTo().performClick()
        rule.onNodeWithText("$120.00").assertExists()
        assertEquals(listOf("get item-42", "refresh item-42"), api.asked)
    }

    @Test
    fun aFailedRefreshSaysWhatTheServerSaid() {
        show(FakeMarketValues({ matched }, refreshed = { httpError(502, """{"detail":"PriceCharting could not be reached. Try again in a minute."}""") }))
        rule.onNodeWithText("Get today's prices").performScrollTo().performClick()
        rule.onNodeWithText("PriceCharting could not be reached. Try again in a minute.").assertExists()
        rule.onNodeWithText("$112.75").assertExists()
    }

    @Test
    fun theBookPageShowsTheCardOnlyForComicsFromTheNode() {
        val local = CollectionItem(
            id = "local-1", comicId = "c1", gradeStr = "5.5", provenanceDisplay = "Graded", totalDeduction = 0.0,
            acceptedAtEpochMs = 1_794_000_000_000, title = "Hulk", issueNumber = "181", fromServer = false,
        )
        val api = FakeMarketValues({ matched })
        rule.setContent {
            ComicGraderTheme {
                CollectionDetailScreen(item = local, onBack = {}, onDelete = {}, onUndoDelete = {}, marketValues = MarketValueRepository(api))
            }
        }
        rule.waitForIdle()
        rule.onNodeWithText("Market value").assertDoesNotExist()
        assertEquals(emptyList(), api.asked)
    }

    @Test
    fun theBookPageAsksForTheNodesCollectionId() {
        val served = CollectionItem(
            id = "node-7", comicId = "c7", gradeStr = "5.5", provenanceDisplay = "Graded", totalDeduction = 0.0,
            acceptedAtEpochMs = 1_794_000_000_000, title = "Hulk", issueNumber = "181", fromServer = true,
        )
        val api = FakeMarketValues({ matched })
        rule.setContent {
            ComicGraderTheme {
                CollectionDetailScreen(item = served, onBack = {}, onDelete = {}, onUndoDelete = {}, marketValues = MarketValueRepository(api))
            }
        }
        rule.onNodeWithText("Market value").performScrollTo().assertIsDisplayed()
        assertEquals(listOf("get node-7"), api.asked)
    }
}
