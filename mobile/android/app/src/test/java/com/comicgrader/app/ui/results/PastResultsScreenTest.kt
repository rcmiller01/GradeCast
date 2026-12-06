package com.comicgrader.app.ui.results

import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.comicgrader.app.network.comicGraderJson
import com.comicgrader.app.results.HistoryPage
import com.comicgrader.app.ui.theme.ComicGraderTheme
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.annotation.Config

/**
 * History on Android (alpha plan M4.2, gap G2): every comic of the account, newest first, each opening
 * its result. A grade shows only once its audit is locked; until then the row says where the comic is.
 */
@RunWith(AndroidJUnit4::class)
@Config(sdk = [34])
class PastResultsScreenTest {
    @get:Rule
    val compose = createComposeRule()

    private val page = comicGraderJson.decodeFromString(HistoryPage.serializer(), """{"items":[
        {"submission_id":"s4","job_id":"j4","state":"completed","title":"X-Men #241","created_at":"2026-11-12T20:01:00Z","grade":"9.2","reviewed":8,"total":8},
        {"submission_id":"s3","job_id":"j3","state":"in_review","title":null,"created_at":"2026-11-11T09:00:00Z","grade":null,"reviewed":3,"total":8},
        {"submission_id":"s2","job_id":"j2","state":"processing","title":"Spawn #1","created_at":"2026-11-10T09:00:00Z","grade":null},
        {"submission_id":"s1","job_id":"j1","state":"needs_attention","title":"Hulk #181","created_at":"2026-11-09T09:00:00Z","grade":null,
         "failure":{"code":"quality_blocked","message":"The back cover photo is too blurry.","retryable":true}}],
        "counts":{},"next_cursor":"more"}""")

    @Test
    fun eachRowSaysWhereItsComicIsAndOpensItsResult() {
        val opened = mutableListOf<String>()
        var more = false
        compose.setContent {
            ComicGraderTheme {
                PastResultsScreen(items = page.items, hasMore = page.nextCursor != null, loading = false, error = null,
                    onOpen = { opened += it }, onMore = { more = true }, onRetry = {})
            }
        }
        compose.onNodeWithText("X-Men #241").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("9.2", substring = true).performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Audit in progress: 3 of 8 checked").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Being assessed").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("The back cover photo is too blurry.").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Unidentified comic", substring = true).performScrollTo().performClick()
        assertEquals(listOf("s3"), opened)
        compose.onNodeWithText("Show older comics").performScrollTo().performClick()
        assertTrue(more)
    }
}
