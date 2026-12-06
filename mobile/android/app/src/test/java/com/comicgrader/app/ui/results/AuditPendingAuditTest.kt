package com.comicgrader.app.ui.results

// WO-H P1-2: the pending_audit projection (generated through the backend's
// own GradeReport serializer, see generate_pending_audit_fixture.py) carries
// current_grade=null. The client used to render JsonPrimitive.content of
// JsonNull, the literal string "null", as a grade and let it be saved to
// Collection. These pins lock the fixed contract.

import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performScrollTo
import com.comicgrader.app.collection.CollectionStore
import com.comicgrader.app.ui.theme.ComicGraderTheme
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.annotation.Config

class AuditPendingAuditTest {

    private fun fixtureJson(): kotlinx.serialization.json.JsonObject =
        TestFixtures.load("audit_pending_audit_projected.json")

    private fun parsed(): AuditResult = AuditResult.fromJson(fixtureJson())!!

    @Test
    fun nullGradeParsesToNullGradeNotLiteralString() {
        val result = parsed()
        assertNull("current_grade=null must parse to a NULL grade", result.gradeStr)
        assertEquals("pending_audit", result.gradingStatus)
        assertEquals(true, result.auditLockRequired)
        assertTrue(result.isPendingAudit)
        assertFalse(result.hasUsableGrade)
    }

    @Test
    fun completeFixtureRemainsUsable() {
        val ok = AuditResult.fromJson(TestFixtures.load("audit_uncapped_projected.json"))!!
        assertTrue(ok.hasUsableGrade)
        assertFalse(ok.isPendingAudit)
    }

    @RunWith(androidx.test.ext.junit.runners.AndroidJUnit4::class)
    @Config(sdk = [34])
    class ScreenGating {

        @get:Rule
        val composeRule = createComposeRule()

        @Test
        fun screenShowsPendingStateAndDisablesAccept() {
            val result = AuditResult.fromJson(
                TestFixtures.load("audit_pending_audit_projected.json"),
            )!!
            val store = CollectionStore()

            composeRule.setContent {
                ComicGraderTheme {
                    AuditScreen(result = result, jobId = "job-pending", collection = store)
                }
            }
            // Explicit explanatory state, never the literal "null".
            composeRule.onNodeWithText("Grade pending").assertIsDisplayed()
            composeRule.onNodeWithText("A human audit is required before a numeric grade is issued.")
                .assertIsDisplayed()
            // The real pending fixture carries AI provenance, but no issued grade.
            assertEquals(GradeProvenance.AI, result.provenance)
            composeRule.onNodeWithText("Graded").assertDoesNotExist()
            // Accept is disabled with an explanation on the button (bottom of
            // the scrollable column, so scroll to it).
            composeRule.onNodeWithText("Grade required before saving")
                .performScrollTo()
                .assertIsDisplayed()
                .assertIsNotEnabled()
            // Nothing was saved to Collection.
            assertEquals(0, store.count())
        }
    }
}
