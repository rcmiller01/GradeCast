package com.comicgrader.app.ui.results

import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.comicgrader.app.network.comicGraderJson
import com.comicgrader.app.results.CaptureResult
import com.comicgrader.app.ui.theme.ComicGraderTheme
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.annotation.Config

/**
 * One comic's result on Android (alpha plan M4.2 and M4.7), as the web shows it: no grade until the
 * owner's audit is locked (decisions 14 and 16, Robert 12 and 13 Nov), the audit itself on the web,
 * the comic's name and what it cost, and links to the web for the model key and for reporting a problem.
 */
@RunWith(AndroidJUnit4::class)
@Config(sdk = [34])
class ResultScreenTest {
    @get:Rule
    val compose = createComposeRule()

    private fun result(json: String) = comicGraderJson.decodeFromString(CaptureResult.serializer(), json)

    private fun show(result: CaptureResult, opened: MutableList<String> = mutableListOf()) = compose.setContent {
        ComicGraderTheme { ResultScreen(result = result, error = null, onOpenWeb = { opened += it }, onRetry = {}, onBack = {}) }
    }

    @Test
    fun beforeTheAuditThereIsNoGradeAndTheAuditOpensOnTheWeb() {
        val opened = mutableListOf<String>()
        show(result("""{"submission_id":"s1","job_id":"j1","state":"needs_audit","reviewed":2,"total":9,
            "identity":{"name":"X-Men #241","source":"cover"}}"""), opened)
        compose.onNodeWithText("Your audit comes first").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("X-Men #241").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("2 of 9 findings checked so far.").performScrollTo().assertIsDisplayed()
        assertEquals(0, compose.onAllNodesWithText("Your grade", substring = true).fetchSemanticsNodes().size)
        compose.onNodeWithText("Continue your audit on the web").performScrollTo().performClick()
        assertEquals(listOf("audit-queue/s1"), opened)
    }

    @Test
    fun aLockedResultShowsTheGradeWhatTheAuditChangedAndTheNotices() {
        show(result("""{"submission_id":"s1","job_id":"j1","state":"ready","title":"X-Men #241","grade":"9.2",
            "counts":{"kept":3,"rejected":1,"added":1,"severity_changed":1,"type_changed":0,"noted":0},
            "defects":[{"id":"c1","view":"front_flat","type":"corner_wear","label":"Top right corner wear","status":"kept",
              "severity":"Major","ai_severity":"Moderate","ai_type":null,"rejected_because":null,"note":null},
              {"id":"t1","view":"front_flat","type":"tear_chip","label":"Bottom left tear or chip","status":"rejected",
              "severity":null,"ai_severity":null,"ai_type":null,"rejected_because":"artwork","note":null}],
            "check_by_eye":["stains","foxing"],"not_checked":["restoration"],"disclaimer":"Decision support, not a certified grade."}"""))
        compose.onNodeWithText("9.2", substring = true).performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Your grade, locked after your audit").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("1 rejected · 1 added · 1 severity changed").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Top right corner wear").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Major (AI: Moderate)").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Rejected: artwork").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Not checked: restoration.").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Decision support, not a certified grade.").performScrollTo().assertIsDisplayed()
    }

    @Test
    fun theCostIsShownOnlyForTheOwnersKeyAndAProblemIsReportedOnTheWeb() {
        val opened = mutableListOf<String>()
        show(result("""{"submission_id":"s1","job_id":"j1","state":"needs_audit","reviewed":0,"total":4,
            "cost":{"paid_by":"you","cost_usd":1.37,"cost_complete":true,"calls":42,
              "models":[{"model":"google/gemini-3.8-flash","providers":["Google"],"calls":40,"cost_usd":1.2}]}}"""), opened)
        compose.onNodeWithText("This comic cost \$1.37 on your own model key", substring = true).performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("google/gemini-3.8-flash", substring = true).performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Report a problem on the web").performScrollTo().performClick()
        assertTrue(opened.contains("results/s1"))
    }

    @Test
    fun aComicOnGradeCastsKeyShowsNoFigure() {
        show(result("""{"submission_id":"s1","job_id":"j1","state":"needs_audit","reviewed":0,"total":4,
            "cost":{"paid_by":"gradecast","calls":42,"models":[]}}"""))
        compose.onNodeWithText("graded on GradeCast's key, at no cost to you", substring = true).performScrollTo().assertIsDisplayed()
        assertEquals(0, compose.onAllNodesWithText("$", substring = true).fetchSemanticsNodes().size)
    }

    @Test
    fun aComicPausedOnTheOwnersKeyLinksToKeySetUpOnTheWeb() {
        val opened = mutableListOf<String>()
        show(result("""{"submission_id":"s1","job_id":"j1","state":"failed",
            "failure":{"code":"own_key_invalid","message":"Your OpenRouter key was refused.","retryable":false}}"""), opened)
        compose.onNodeWithText("This comic is paused").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Your OpenRouter key was refused.").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Set up your key on the web").performScrollTo().performClick()
        assertEquals(listOf("settings"), opened)
    }
}
