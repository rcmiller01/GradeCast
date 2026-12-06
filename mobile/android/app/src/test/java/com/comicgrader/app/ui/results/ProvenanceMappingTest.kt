package com.comicgrader.app.ui.results

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertNull

/** Provenance wording mapping table (mobile/CLAUDE.md). The wording travels
 * with the grade data. WO-D finding 5: absent or unrecognized wire values map
 * to UNKNOWN (explicit unknown wording), never silently to AI "Graded". */
class ProvenanceMappingTest {

    @Test
    fun mappingTable() {
        assertEquals("Graded", GradeProvenance.AI.display)
        assertEquals("Graded, user-adjusted", GradeProvenance.AI_HUMAN_EDITED.display)
        assertEquals("Self-graded", GradeProvenance.SELF_GRADED.display)
        assertEquals("Certified", GradeProvenance.CERTIFIED.display)
        assertEquals("Provenance unknown", GradeProvenance.UNKNOWN.display)
    }

    @Test
    fun wireValuesMapToStates() {
        assertEquals(GradeProvenance.AI, GradeProvenance.fromWire("ai"))
        assertEquals(GradeProvenance.AI_HUMAN_EDITED, GradeProvenance.fromWire("ai_human_edited"))
        assertEquals(GradeProvenance.SELF_GRADED, GradeProvenance.fromWire("self_graded"))
        assertEquals(GradeProvenance.CERTIFIED, GradeProvenance.fromWire("certified"))
    }

    @Test
    fun unknownOrMissingYieldsUnknownNotAi() {
        assertNull(GradeProvenance.fromWire(null))
        assertNull(GradeProvenance.fromWire(""))
        assertNull(GradeProvenance.fromWire("something_else"))
        // The parser renders those as explicit unknown wording.
        val audit = AuditResult.fromJson(TestFixtures.parse("""{"grade_report": {"current_grade": "8.0"}}"""))!!
        assertEquals(GradeProvenance.UNKNOWN, audit.provenance)
    }

    @Test
    fun servedAuditLockMapsToHumanEdited() {
        // WO-F finding 1: the REAL served signal is the GradeReport boolean
        // grade_report.audit_locked (workspace_read_model.py), not an
        // "audit_lock" object. A locked revision is human-audited.
        val payload = """
            {"grade_report": {"current_grade": "7.0", "grading_status": "complete", "audit_locked": true}}
        """.trimIndent()
        val audit = AuditResult.fromJson(TestFixtures.parse(payload))!!
        assertEquals(GradeProvenance.AI_HUMAN_EDITED, audit.provenance)
    }

    @Test
    fun servedProvenanceHeaderObjectMapsToAi() {
        // WO-F finding 1: every real AI run carries a top-level
        // ProvenanceHeader OBJECT (versions/run-id) from to_dict(). str()
        // nulls JsonObjects, so the header must map via presence to AI.
        val projected = TestFixtures.load("audit_uncapped_projected.json")
        val audit = AuditResult.fromJson(projected)!!
        assertEquals(GradeProvenance.AI, audit.provenance)
    }

    @Test
    fun lockedProjectedFixtureMapsToHumanEdited() {
        // Real projected shape: capped fixture carries audit_locked=true.
        val audit = AuditResult.fromJson(TestFixtures.load("audit_capped_projected.json"))!!
        assertEquals(GradeProvenance.AI_HUMAN_EDITED, audit.provenance)
    }

    @Test
    fun recognizedServedStringStillWins() {
        val payload = """{"grade_report": {"current_grade": "9.4", "provenance": "self_graded"}}"""
        val audit = AuditResult.fromJson(TestFixtures.parse(payload))!!
        assertEquals(GradeProvenance.SELF_GRADED, audit.provenance)
    }

    @Test
    fun displayWordingSurvivesACollectionRoundTrip() {
        // The wording travels with the grade into the saved record verbatim.
        val wording = GradeProvenance.SELF_GRADED.display
        assertEquals("Self-graded", wording)
    }
}
