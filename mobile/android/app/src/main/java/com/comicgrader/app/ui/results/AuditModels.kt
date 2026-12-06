package com.comicgrader.app.ui.results

import androidx.compose.ui.graphics.Color
import com.comicgrader.app.ui.theme.gradeBand
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlin.math.abs
import kotlin.math.roundToInt

/**
 * Grade provenance states and their display wording (mobile/CLAUDE.md).
 * The wording travels WITH the grade record into exports, shares, listings,
 * and the Collection item; it is never re-derived at display sites.
 *
 * WO-D finding 5: [UNKNOWN] exists so a payload that carries no recognizable
 * provenance signal is rendered as explicit unknown wording instead of being
 * silently claimed as AI graded.
 */
enum class GradeProvenance(val display: String) {
    AI("Graded"),
    AI_HUMAN_EDITED("Graded, user-adjusted"),
    SELF_GRADED("Self-graded"),
    CERTIFIED("Certified"),
    UNKNOWN("Provenance unknown");

    companion object {
        private val aliases = mapOf(
            "ai" to AI,
            "ai_human_edited" to AI_HUMAN_EDITED,
            "self_graded" to SELF_GRADED,
            "certified" to CERTIFIED,
        )

        /**
         * Maps a served wire value to its state. Returns null for absent or
         * unrecognized values: callers render unknown wording rather than
         * inventing provenance. Only recognized wire values map.
         */
        fun fromWire(raw: String?): GradeProvenance? {
            val key = raw?.trim()?.lowercase() ?: return null
            return aliases[key] ?: entries.firstOrNull { it.name.equals(key, ignoreCase = true) }
        }
    }
}

/** One attributed deduction line as served by the backend. */
data class DefectLine(
    val detectionId: String,
    val defectType: String,
    val severityBand: String?,
    val points: Double,
)

/** Points removed by a binding cap, disclosed exactly as served. */
data class CapAbsorption(
    val category: String,
    val absorbedPoints: Double,
)

/** Per-photo status row, rendered verbatim from the served payload. */
data class PhotoStatus(
    val slot: String,
    val status: String,
)

/**
 * The client-side view of the served grade report. The server sends
 * PremiumJobStatus.result as a WorkspaceReadModel.to_dict() projection whose
 * grading fields are nested under result.grade_report (verified against
 * impressable-node app/core/workspace_read_model.py and
 * app/core/condition_grading.py).
 *
 * WO-D finding 6 contract (backend app/core/condition_grading.py):
 *   total_deduction  = sum(per_defect_attribution.points) + count penalties   (NET)
 *   gross_deduction  = total_deduction + sum(cap_absorptions.absorbed_points) (GROSS)
 * Attribution lines arrive ALREADY capped. The phone therefore derives
 * NOTHING: the displayed net total is the served total_deduction verbatim,
 * lines are listed as served, absorptions are disclosed separately as gross
 * reconciliation info, and any inconsistency between served values surfaces
 * as a warning row instead of one value silently winning.
 */
data class AuditResult(
    /**
     * WO-H P1-2: nullable. A served payload whose grade is JSON null (the
     * real pending_audit projection: current_grade=null,
     * grading_status=pending_audit, audit_lock_required=true) parses to a
     * present [AuditResult] with a NULL grade instead of the literal string
     * "null" that used to render and save.
     */
    val gradeStr: String?,
    val provenance: GradeProvenance,
    /** Served grading_status verbatim ("complete", "pending_audit", ...). */
    val gradingStatus: String? = null,
    /** Served audit_lock_required flag. True means a human audit is owed. */
    val auditLockRequired: Boolean? = null,
    val lines: List<DefectLine> = emptyList(),
    val capAbsorptions: List<CapAbsorption> = emptyList(),
    val capsApplied: List<String> = emptyList(),
    val photos: List<PhotoStatus> = emptyList(),
    /** Served net figure (grade_report.total_deduction). Authoritative. */
    val servedTotalDeduction: Double? = null,
    /** Served gross figure (grade_report.gross_deduction). */
    val servedGrossDeduction: Double? = null,
    /**
     * Served grade_report.views_analyzed count (WO-F finding 3: the only
     * per-photo coverage signal the projection serves). Null when absent.
     */
    val viewsAnalyzed: Int? = null,
    /** Served identity (series, issue, publisher, year) when the result carries one. */
    val identity: com.comicgrader.app.collection.ComicIdentity? = null,
) {
    /** Displayed total deduction: the served NET figure, verbatim. */
    val displayedTotalDeduction: Double?
        get() = servedTotalDeduction

    /** True when any cap actually bound (points were absorbed). */
    val capBinding: Boolean get() = capAbsorptions.any { it.absorbedPoints > 0.0 }

    /**
     * Consistency CHECKS between independently served values. Each returned
     * string becomes a warning row on screen. Nothing here recomputes or
     * replaces a served number.
     */
    fun consistencyWarnings(): List<String> {
        val warnings = mutableListOf<String>()
        val absorbedSum = capAbsorptions.sumOf { it.absorbedPoints }
        val linesSum = lines.sumOf { it.points }
        servedTotalDeduction?.let { total ->
            // Lines are capped, but count penalties can also add to the net
            // total without appearing as attribution lines, so this check is
            // informational: a mismatch means the phone cannot reconcile the
            // served figures and says so instead of picking one.
            if (abs(total - linesSum) >= 0.005 && abs(total - (linesSum + absorbedSum)) >= 0.005) {
                warnings.add(
                    "Served total %.2f does not match attribution lines %.2f".format(total, round2(linesSum)),
                )
            }
        }
        if (servedGrossDeduction != null && servedTotalDeduction != null) {
            val expectedGross = servedTotalDeduction + absorbedSum
            if (abs(expectedGross - servedGrossDeduction) >= 0.005) {
                warnings.add(
                    "Served gross %.2f does not equal net + absorptions %.2f"
                        .format(servedGrossDeduction, round2(expectedGross)),
                )
            }
        }
        return warnings
    }

    /** Slab Night display band (1..6) for this grade, or null with no grade. Colour only; see Theme.kt. */
    fun gradeBandOrNull(): Int? = gradeStr?.let { parseGrade(it) }?.let(::gradeBand)

    /**
     * WO-H P1-2: true only when the payload carries a usable numeric-ish
     * grade. A null/pending grade must never be accepted into Collection.
     */
    val hasUsableGrade: Boolean
        get() = gradeStr != null && parseGrade(gradeStr) != null

    /** True when this payload is waiting on a human audit, per served flags. */
    val isPendingAudit: Boolean
        get() = gradingStatus == GRADING_STATUS_PENDING_AUDIT || auditLockRequired == true

    companion object {
        const val GRADING_STATUS_PENDING_AUDIT = "pending_audit"

        /**
         * Defensive parse of the served result JsonObject. Primary shape:
         * grading fields nested under result.grade_report (the
         * WorkspaceReadModel.to_dict() projection). A flat legacy payload
         * (fields at top level) is accepted as a documented fallback so old
         * cached results still render.
         *
         * Missing sections degrade to empty lists rather than throwing: the
         * screen renders what the server actually sent. WO-H P1-2: a JSON
         * null grade does NOT abort the parse either; it lands as a null
         * grade with the served pending-audit state intact so the UI can
         * explain WHY there is no number yet.
         */
        fun fromJson(result: JsonObject?): AuditResult? {
            if (result == null) return null
            // Served projection nests under grade_report; fall back to the
            // top level for legacy/flat payloads only.
            val report = result.obj("grade_report") ?: result
            val gradeStr = report.str("current_grade")
                ?: report.str("current_grade_str")
                ?: result.str("current_grade")

            // Provenance served sources (WO-F finding 1), verified against
            // workspace_read_model.py to_dict() + GradeReport:
            //   1. grade_report.audit_locked == true -> a human audit produced
            //      this revision (AI_HUMAN_EDITED).
            //   2. A ProvenanceHeader OBJECT at report["provenance"] or
            //      result["provenance"] (versions/run-id dict) -> a real AI
            //      pipeline run (AI). Note str() nulls JsonObjects, so the
            //      header must be detected as an object, not a string.
            //   3. A recognized wire-contract STRING still maps directly.
            //   Anything absent or unrecognized yields UNKNOWN wording.
            val provenance = when {
                report.boolean("audit_locked") == true -> GradeProvenance.AI_HUMAN_EDITED
                report.obj("provenance") != null || result.obj("provenance") != null ->
                    GradeProvenance.AI
                else -> GradeProvenance.fromWire(
                    report.str("provenance")
                        ?: report.str("grade_source")
                        ?: result.str("provenance"),
                ) ?: GradeProvenance.UNKNOWN
            }

            return AuditResult(
                gradeStr = gradeStr,
                provenance = provenance,
                // WO-H P1-2: model the served audit state from the payload.
                gradingStatus = report.str("grading_status"),
                auditLockRequired = report.boolean("audit_lock_required"),
                lines = report.array("per_defect_attribution").mapNotNull { el ->
                    (el as? JsonObject)?.let { o ->
                        DefectLine(
                            detectionId = o.str("detection_id") ?: "",
                            defectType = o.str("defect_type") ?: "unknown",
                            severityBand = o.str("severity_band"),
                            points = o.double("points") ?: 0.0,
                        )
                    }
                },
                capAbsorptions = report.array("cap_absorptions").mapNotNull { el ->
                    (el as? JsonObject)?.let { o ->
                        CapAbsorption(
                            category = o.str("category") ?: "unknown",
                            absorbedPoints = o.double("absorbed_points") ?: 0.0,
                        )
                    }
                },
                capsApplied = report.array("caps_applied").mapNotNull { it.jsonPrimitive.content },
                // WO-F finding 3: no projection serves a per-view "views"
                // array (GradeReport carries views_analyzed: int). Keep the
                // legacy per-photo parse for old cached payloads, but the
                // real projection renders an aggregate count instead of
                // empty fake rows.
                photos = report.array("views").mapNotNull { el ->
                    (el as? JsonObject)?.let { o ->
                        PhotoStatus(
                            slot = o.str("view") ?: o.str("slot") ?: "",
                            // Served status verbatim; a missing status renders
                            // unknown wording, never an invented "analyzed".
                            status = o.str("status") ?: "unknown",
                        )
                    }
                },
                viewsAnalyzed = report.int("views_analyzed"),
                identity = result.obj("identity")?.let { id ->
                    com.comicgrader.app.collection.ComicIdentity(
                        title = id.str("series_name") ?: id.str("title"),
                        issueNumber = id.str("issue_number"),
                        publisher = id.str("publisher"),
                        year = id.int("year"),
                    )
                }?.takeIf { it.title != null || it.issueNumber != null },
                servedTotalDeduction = report.double("total_deduction"),
                servedGrossDeduction = report.double("gross_deduction"),
            )
        }

        fun parseGrade(gradeStr: String): Double? = gradeStr.trim().toDoubleOrNull()
            ?: Regex("""(\d+(?:\.\d+)?)""").find(gradeStr)?.groupValues?.get(1)?.toDoubleOrNull()

        internal fun round2(v: Double): Double = (v * 100).roundToInt() / 100.0

        private fun JsonElement?.asJsonArrayOrNull(): JsonArray? = runCatching { this?.jsonArray }.getOrNull()

        private fun JsonObject.array(key: String): List<JsonElement> =
            runCatching { (this@array[key] as? JsonArray)?.toList() ?: emptyList() }.getOrDefault(emptyList())

        private fun JsonObject.obj(key: String): JsonObject? =
            this[key] as? JsonObject

        // WO-H P1-2: JSON null is "absent", never content. JsonPrimitive.content
        // on kotlinx.serialization.json.JsonNull yields the literal string
        // "null", which used to become a grade named "null".
        private fun JsonObject.str(key: String): String? = when (this[key]) {
            is kotlinx.serialization.json.JsonNull, null -> null
            else -> runCatching { this@str[key]?.jsonPrimitive?.content }.getOrNull()
        }

        private fun JsonObject.double(key: String): Double? = when (this[key]) {
            is kotlinx.serialization.json.JsonNull, null -> null
            else -> runCatching { this@double[key]?.jsonPrimitive?.content?.toDoubleOrNull() }.getOrNull()
        }

        private fun JsonObject.int(key: String): Int? = when (this[key]) {
            is kotlinx.serialization.json.JsonNull, null -> null
            else -> runCatching { this@int[key]?.jsonPrimitive?.content?.toIntOrNull() }.getOrNull()
        }

        private fun JsonObject.boolean(key: String): Boolean? = when (this[key]) {
            is kotlinx.serialization.json.JsonNull, null -> null
            else -> runCatching { this@boolean[key]?.jsonPrimitive?.content?.toBooleanStrictOrNull() }.getOrNull()
        }
    }
}
