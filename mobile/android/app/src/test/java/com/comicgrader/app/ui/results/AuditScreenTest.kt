package com.comicgrader.app.ui.results

import androidx.compose.foundation.layout.width
import androidx.compose.ui.Modifier
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onFirst
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.unit.dp
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.comicgrader.app.collection.CollectionStore
import com.comicgrader.app.ui.theme.ComicGraderTheme
import kotlin.test.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.annotation.Config

// WO-D Compose test on a REAL projected payload fixture (WorkspaceReadModel
// grade_report projection): rendered rows must equal the served values. No
// derived number ever appears in place of a served one.
@RunWith(AndroidJUnit4::class)
@Config(sdk = [34])
class AuditScreenTest {

    @get:Rule
    val composeRule = createComposeRule()

    private val cappedFixture = AuditResult.fromJson(
        TestFixtures.load("audit_capped_projected.json"),
    )!!

    @Test
    fun deductionValuesRemainVisibleWithWrappingLabelsOnNarrowScreen() {
        composeRule.setContent {
            ComicGraderTheme {
                AuditScreen(
                    result = cappedFixture,
                    jobId = "job-narrow",
                    collection = null,
                    modifier = Modifier.width(240.dp),
                )
            }
        }
        composeRule.onNodeWithText("4.40 pts").performScrollTo().assertIsDisplayed()
        composeRule.onNodeWithText("spine_stress (moderate)").performScrollTo().assertIsDisplayed()
        composeRule.onNodeWithText("-1.80 pts").performScrollTo().assertIsDisplayed()
    }

    @Test
    fun completedAuditWithoutGradeDoesNotClaimUserAdjustedGrade() {
        val result = AuditResult.fromJson(
            TestFixtures.parse(
                """{"grade_report": {"current_grade": null, "grading_status": "complete", "audit_locked": true}}""",
            ),
        )!!
        val store = CollectionStore()
        composeRule.setContent {
            ComicGraderTheme {
                AuditScreen(result = result, jobId = "job-audited", collection = store)
            }
        }
        assertEquals(GradeProvenance.AI_HUMAN_EDITED, result.provenance)
        composeRule.onNodeWithText("Grade pending").assertIsDisplayed()
        composeRule.onNodeWithText("The server did not provide a usable grade for this result.").assertIsDisplayed()
        composeRule.onNodeWithText("Graded, user-adjusted").assertDoesNotExist()
        composeRule.onNodeWithText("Grade required before saving").performScrollTo().assertIsNotEnabled()
        assertEquals(0, store.count())
    }

    @Test
    fun rendersGradeAndServedTotalVerbatim() {
        composeRule.setContent {
            ComicGraderTheme {
                AuditScreen(result = cappedFixture, jobId = "job-1", collection = CollectionStore())
            }
        }
        // useUnmergedTree: GradeBadge sets a contentDescription on its
        // container, which merges the inner value text in the merged tree.
        composeRule.onAllNodesWithText("7.0", useUnmergedTree = true).onFirst().assertIsDisplayed()
        // WO-F finding 1: the capped fixture carries the real served
        // grade_report.audit_locked=true, so wording reads user-adjusted.
        composeRule.onNodeWithText("Graded, user-adjusted").assertIsDisplayed()
        // Rendered equals served: net total 4.40 exactly as served, not the
        // double-subtracted 3.50 the old derivation produced.
        composeRule.onNodeWithText("4.40 pts").assertIsDisplayed()
        composeRule.onNodeWithText("Deduction points measure defect impact, not the number of defects.").assertIsDisplayed()
        composeRule.onAllNodesWithText("-3.50 pts").onFirst().assertDoesNotExist()
    }

    @Test
    fun rendersServedLinesAndGrossReconciliation() {
        composeRule.setContent {
            ComicGraderTheme {
                AuditScreen(result = cappedFixture, jobId = "job-1", collection = CollectionStore())
            }
        }
        composeRule.onNodeWithText("tape (severe)").assertIsDisplayed()
        composeRule.onNodeWithText("spine_stress (moderate)").performScrollTo().assertIsDisplayed()
        composeRule.onNodeWithText("-2.60 pts").assertExists()
        composeRule.onNodeWithText("-1.80 pts").assertExists()
        // Absorptions disclosed separately as gross reconciliation info.
        composeRule
            .onNodeWithText("Net 4.40 pts + absorbed 0.90 pts = gross 5.30 pts")
            .performScrollTo()
            .assertIsDisplayed()
        composeRule.onNodeWithText("Cap binding: tape absorbed 0.90 pts").performScrollTo().assertIsDisplayed()
    }

    @Test
    fun rendersPerPhotoStatusVerbatim() {
        val withViews = AuditResult.fromJson(
            TestFixtures.parse(
                """
                {"grade_report": {"current_grade": "7.0", "total_deduction": 0.0,
                 "views": [{"view": "front_flat"}, {"view": "back_flat", "status": "graded"}]}}
                """.trimIndent(),
            ),
        )!!
        composeRule.setContent {
            ComicGraderTheme {
                AuditScreen(result = withViews, jobId = "job-1", collection = CollectionStore())
            }
        }
        composeRule.onNodeWithText("front_flat").performScrollTo().assertIsDisplayed()
        // Missing served status renders unknown wording, never "analyzed".
        composeRule.onAllNodesWithText("unknown").onFirst().assertExists()
        composeRule.onAllNodesWithText("graded").onFirst().assertExists()
    }

    @Test
    fun realProjectionRendersViewsAnalyzedCountNotFakeRows() {
        // WO-F finding 3: the served projection carries views_analyzed (int),
        // no per-view array. The aggregate count renders; no fake rows.
        composeRule.setContent {
            ComicGraderTheme {
                AuditScreen(result = cappedFixture, jobId = "job-1", collection = CollectionStore())
            }
        }
        composeRule.onNodeWithText("2 views analyzed").performScrollTo().assertIsDisplayed()
    }

    @Test
    fun payloadWithoutAnyCoverageSignalSaysSo() {
        val bare = AuditResult.fromJson(
            TestFixtures.parse("""{"grade_report": {"current_grade": "7.0"}}"""),
        )!!
        composeRule.setContent {
            ComicGraderTheme {
                AuditScreen(result = bare, jobId = "job-1", collection = CollectionStore())
            }
        }
        composeRule.onNodeWithText("Per-photo status not provided").performScrollTo().assertIsDisplayed()
    }

    @Test
    fun acceptSavesServedValuesToCollection() {
        val store = CollectionStore()
        composeRule.setContent {
            ComicGraderTheme {
                AuditScreen(
                    result = cappedFixture,
                    jobId = "job-1",
                    collection = store,
                    comicId = "comic-9",
                )
            }
        }
        composeRule.onNodeWithText("Accept").performScrollTo().performClick()
        composeRule.onNodeWithText("Saved to Collection").assertExists()
        val saved = store.items().single()
        assertEquals("comic-9", saved.comicId)
        assertEquals(true, saved.owned)
        assertEquals("7.0", saved.gradeStr)
        assertEquals(4.4, saved.totalDeduction)
        assertEquals("Graded, user-adjusted", saved.provenanceDisplay)
    }

    @Test
    fun nullCollectionDisablesAccept() {
        composeRule.setContent {
            ComicGraderTheme {
                AuditScreen(result = cappedFixture, jobId = "job-1", collection = null)
            }
        }
        composeRule.onNodeWithText("Accept").performScrollTo().assertIsNotEnabled()
    }

    private fun androidx.compose.ui.test.SemanticsNodeInteraction.assertExistsCompat() {
        assertIsDisplayed()
    }
}
