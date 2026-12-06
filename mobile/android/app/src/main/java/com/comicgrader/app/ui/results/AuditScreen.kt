package com.comicgrader.app.ui.results

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.unit.dp
import com.comicgrader.app.collection.CollectionStore
import com.comicgrader.app.ui.components.DefectDot
import com.comicgrader.app.ui.components.DefectSeverity
import com.comicgrader.app.ui.components.GradeBadge
import com.comicgrader.app.ui.components.GradeBadgeSize
import com.comicgrader.app.ui.components.GradeSource

/**
 * The Audit screen (ticket 09): displays served results, including pending grades. It never computes,
 * estimates, or adjusts a grade.
 *
 * WO-D finding 6: the displayed total deduction is the SERVED net figure,
 * verbatim (serve, don't derive). Attribution lines are listed as served and
 * cap absorptions are disclosed separately as gross reconciliation info
 * (net + absorptions = gross, all served values). Served-value inconsistencies
 * surface as warning rows; no derived value ever replaces a served one.
 */
@Composable
fun AuditScreen(
    result: AuditResult,
    jobId: String,
    collection: CollectionStore?,
    comicId: String = "",
    modifier: Modifier = Modifier,
) {
    var savedItem by remember { mutableStateOf<String?>(null) }
    Column(
        modifier = modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Text("Audit", style = MaterialTheme.typography.titleLarge)
        Text(
            "job: $jobId",
            style = MaterialTheme.typography.bodySmall,
        )

        // Grade block: hero GradeBadge with reserved hue band. Provenance
        // wording travels with it; unknown provenance says so explicitly
        // instead of claiming "Graded". WO-H P1-2: a null grade
        // (pending_audit payload) renders an explicit pending state, never
        // the literal string "null".
        Column(
            horizontalAlignment = Alignment.CenterHorizontally,
            modifier = Modifier
                .fillMaxWidth()
                .padding(vertical = 8.dp),
        ) {
            if (result.hasUsableGrade) {
                // Hero badge replaces the raw Text display; the reserved hue
                // is selected inside GradeBadge via gradeScaleColor.
                GradeBadge(
                    grade = result.gradeStr!!.toDoubleOrNull(),
                    size = GradeBadgeSize.HERO,
                    source = GradeSource.HUMAN,
                )
                // Provenance describes an issued grade. Keep the served value
                // for exports, but do not claim a pending result is graded.
                Text(
                    result.provenance.display,
                    style = MaterialTheme.typography.titleMedium,
                )
            } else {
                GradeBadge(
                    grade = null,
                    size = GradeBadgeSize.HERO,
                    source = GradeSource.BLOCKED,
                )
                Text(
                    "Grade pending",
                    style = MaterialTheme.typography.titleMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                Text(
                    when {
                        result.isPendingAudit ->
                            "A human audit is required before a numeric grade is issued."
                        else -> "The server did not provide a usable grade for this result."
                    },
                    style = MaterialTheme.typography.bodyMedium,
                )
            }
        }

        HorizontalDivider()

        // Deduction reconciliation block: total is the served net figure.
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            Text(
                "Total deduction",
                style = MaterialTheme.typography.titleMedium,
                modifier = Modifier.weight(1f).padding(end = 12.dp),
            )
            Text(
                result.displayedTotalDeduction?.let { "%.2f pts".format(it) } ?: "not provided",
                style = MaterialTheme.typography.titleMedium.copy(fontFamily = FontFamily.Monospace),
            )
        }
        Text(
            "Deduction points measure defect impact, not the number of defects.",
            style = MaterialTheme.typography.bodySmall,
        )

        // Attribution lines as served (already capped by the backend).
        // Restyled to DefectDot defect cards: each line gets a severity dot
        // derived from the served severity band, plus the served points.
        result.lines.forEach { line ->
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .clip(RoundedCornerShape(10.dp))
                    .background(MaterialTheme.colorScheme.surface)
                    .padding(horizontal = 12.dp, vertical = 10.dp),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Row(
                    modifier = Modifier.weight(1f),
                    horizontalArrangement = Arrangement.spacedBy(10.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    DefectDot(severity = severityBand(line.severityBand))
                    val severity = line.severityBand?.let { " ($it)" } ?: ""
                    Text(
                        "${line.defectType}$severity",
                        color = MaterialTheme.colorScheme.onSurface,
                    )
                }
                Text(
                    "-%.2f pts".format(line.points),
                    style = MaterialTheme.typography.bodyMedium.copy(fontFamily = FontFamily.Monospace),
                    color = MaterialTheme.colorScheme.onSurface,
                )
            }
        }

        // Absorptions disclosed separately: gross reconciliation info only.
        // Net + absorptions = gross, every figure a served value.
        val absorbedSum = result.capAbsorptions.sumOf { it.absorbedPoints }
        if (result.capBinding && result.servedGrossDeduction != null && result.displayedTotalDeduction != null) {
            Column(
                modifier = Modifier
                    .fillMaxWidth()
                    .background(
                        MaterialTheme.colorScheme.surfaceVariant,
                        RoundedCornerShape(8.dp),
                    )
                    .padding(8.dp),
            ) {
                Text(
                    "Net %.2f pts + absorbed %.2f pts = gross %.2f pts"
                        .format(result.displayedTotalDeduction, round2(absorbedSum), result.servedGrossDeduction),
                    style = MaterialTheme.typography.bodySmall.copy(fontFamily = FontFamily.Monospace),
                )
                result.capAbsorptions.filter { it.absorbedPoints > 0.0 }.forEach { cap ->
                    Text(
                        "Cap binding: ${cap.category} absorbed %.2f pts".format(cap.absorbedPoints),
                        style = MaterialTheme.typography.bodySmall.copy(fontFamily = FontFamily.Monospace),
                    )
                }
            }
        }

        // Consistency checks between served values: warning rows on mismatch.
        // A mismatch never silently picks one number over another.
        result.consistencyWarnings().forEach { warning ->
            Text(
                "Warning: $warning",
                color = MaterialTheme.colorScheme.error,
                style = MaterialTheme.typography.bodySmall,
            )
        }

        HorizontalDivider()

        // WO-F finding 3: the served projection carries no per-view array,
        // only views_analyzed. Per-photo rows render only when a payload
        // actually contains them (legacy cached payloads); otherwise the
        // aggregate count is shown, never empty fake rows.
        if (result.photos.isNotEmpty()) {
            Text("Photos", style = MaterialTheme.typography.titleMedium)
            result.photos.forEach { photo ->
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                ) {
                    Text(photo.slot)
                    Text(photo.status)
                }
            }
            HorizontalDivider()
        } else {
            Text(
                result.viewsAnalyzed?.let { "$it views analyzed" }
                    ?: "Per-photo status not provided",
                style = MaterialTheme.typography.bodySmall,
            )
            HorizontalDivider()
        }

        // One primary action per screen; teal is the only action colour.
        // WO-H P1-2: Collection acceptance is BLOCKED until a usable numeric
        // grade exists. A pending-audit payload can never save grade "null".
        val canAccept = collection != null && result.hasUsableGrade
        Button(
            onClick = {
                if (savedItem == null && canAccept) {
                    val item = collection!!.accept(
                        comicId = comicId.ifEmpty { jobId },
                        gradeStr = result.gradeStr!!,
                        provenanceDisplay = result.provenance.display,
                        totalDeduction = result.displayedTotalDeduction ?: 0.0,
                        identity = result.identity,
                    )
                    savedItem = item.id
                }
            },
            enabled = canAccept,
            modifier = Modifier.fillMaxWidth(),
        ) {
            Text(
                when {
                    savedItem != null -> "Saved to Collection"
                    !result.hasUsableGrade -> "Grade required before saving"
                    else -> "Accept"
                },
            )
        }
    }
}

private fun round2(v: Double): Double = Math.round(v * 100) / 100.0

/**
 * Maps a served severity band string to a DefectDot severity.
 * The band strings come from the backend verbatim; unknown or absent bands
 * default to LOW (informational). Never uses a grade-scale hue.
 */
private fun severityBand(band: String?): DefectSeverity {
    val lower = band?.trim()?.lowercase() ?: return DefectSeverity.LOW
    return when (lower) {
        "high", "severe", "critical" -> DefectSeverity.HIGH
        "medium", "moderate", "notable" -> DefectSeverity.MEDIUM
        else -> DefectSeverity.LOW
    }
}
