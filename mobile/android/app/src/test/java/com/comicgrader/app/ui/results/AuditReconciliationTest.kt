package com.comicgrader.app.ui.results

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertTrue

/**
 * WO-D finding 6 reconciliation contract, tested against REAL projected
 * payloads captured from the live backend shape (WorkspaceReadModel.to_dict()
 * with grading fields nested under grade_report; fixtures generated from
 * app/core/condition_grading.py's GradeResult.to_dict() and verified against
 * app/core/workspace_read_model.py's GradeReport projection).
 *
 * The phone derives nothing: the displayed total is the served net figure
 * verbatim (including count penalties), lines are as served, and served-value
 * inconsistencies surface as warnings instead of a derived total winning.
 */
class AuditReconciliationTest {

    private fun fixture(name: String) =
        AuditResult.fromJson(TestFixtures.load(name))!!

    @Test
    fun parsesGradeReportNestingNotTopLevel() {
        // Finding 5: fields live under result.grade_report in real payloads.
        val capped = fixture("audit_capped_projected.json")
        assertEquals("7.0", capped.gradeStr)
        assertEquals(4.4, capped.servedTotalDeduction)
        assertEquals(5.3, capped.servedGrossDeduction)
        assertEquals(2, capped.lines.size)
        assertEquals(1, capped.capAbsorptions.size)
    }

    @Test
    fun displayedTotalIsServedNetVerbatim() {
        val uncapped = fixture("audit_uncapped_projected.json")
        assertEquals(0.9, uncapped.displayedTotalDeduction)
        assertEquals(uncapped.servedTotalDeduction, uncapped.displayedTotalDeduction)
    }

    @Test
    fun cappedCaseShowsAbsorptionSeparatelyNeverSubtractedTwice() {
        // Backend already caps lines: lines sum to 4.4 with tape absorbed 0.9,
        // gross = 4.4 + 0.9 = 5.3. The phone must NOT subtract absorptions
        // again (which would render 3.5).
        val capped = fixture("audit_capped_projected.json")
        assertEquals(4.4, capped.displayedTotalDeduction)
        assertTrue(capped.capBinding)
        assertEquals(listOf("tape"), capped.capsApplied)
        assertEquals(0.9, capped.capAbsorptions.single().absorbedPoints)
        assertTrue(capped.consistencyWarnings().isEmpty())
    }

    @Test
    fun countPenaltyCaseRendersServedNetEvenWhenLinesDoNotSumToIt() {
        // Served net 4.6 includes a count penalty not present as an
        // attribution line. Serve, don't derive: display 4.6 verbatim and
        // raise a consistency warning rather than overwriting it.
        val penalized = fixture("audit_count_penalty_projected.json")
        assertEquals(4.6, penalized.displayedTotalDeduction)
        assertEquals(
            listOf(
                "Served total 4.60 does not match attribution lines 4.40",
            ),
            penalized.consistencyWarnings(),
        )
    }

    @Test
    fun grossMismatchWarnsOnServedValuesOnly() {
        val capped = fixture("audit_capped_projected.json")
        val lying = capped.copy(servedGrossDeduction = 9.9)
        assertTrue(
            lying.consistencyWarnings().contains(
                "Served gross 9.90 does not equal net + absorptions 5.30",
            ),
        )
    }

    @Test
    fun consistentPayloadsProduceNoWarnings() {
        assertTrue(fixture("audit_capped_projected.json").consistencyWarnings().isEmpty())
        assertTrue(fixture("audit_uncapped_projected.json").consistencyWarnings().isEmpty())
    }

    @Test
    fun missingServedSectionsDegradeToEmptyWithoutThrowing() {
        val audit = AuditResult.fromJson(TestFixtures.parse("""{"grade_report": {"current_grade": "8.0"}}"""))!!
        assertEquals("8.0", audit.gradeStr)
        assertEquals(GradeProvenance.UNKNOWN, audit.provenance)
        assertTrue(audit.lines.isEmpty())
        assertTrue(audit.photos.isEmpty())
        assertEquals(null, audit.displayedTotalDeduction)
    }
}
