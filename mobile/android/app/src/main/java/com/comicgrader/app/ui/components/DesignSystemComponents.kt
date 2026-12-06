package com.comicgrader.app.ui.components

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.RowScope
import androidx.compose.foundation.layout.defaultMinSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.comicgrader.app.ui.theme.Slab
import com.comicgrader.app.ui.theme.bandFill
import com.comicgrader.app.ui.theme.bandInk
import com.comicgrader.app.ui.theme.gradeBand
import kotlin.math.cos
import kotlin.math.sin

/**
 * Severity of one defect, mirrored from the PWA DefectDot.
 * LOW = informational, MEDIUM = noteworthy, HIGH = grade-impacting.
 */
enum class DefectSeverity { LOW, MEDIUM, HIGH }

/**
 * Source/shape of a grade value, mirrored from the PWA GradeBadge.
 *   AI      - AI-graded numeric
 *   HUMAN   - human-graded numeric
 *   RAW     - raw scan, no grade yet (shows RAW)
 *   BLOCKED - blocked attempt, no value
 */
enum class GradeSource { AI, HUMAN, RAW, BLOCKED }

enum class GradeBadgeSize { SMALL, LARGE, HERO }

/**
 * GradeBadge - the Slab Night grade pill: the number on its band fill (DESIGN.md, six bands), with a
 * small "AI" tag on the raised surface when the grade is AI-graded. A raw or blocked scan has no band
 * and no fill. The number is always printed beside its colour, never colour alone.
 *
 * The band is display banding only (see gradeBand in Theme.kt); the grade itself comes from the
 * server. Teal is never used here: band colours are reserved for grades.
 */
@Composable
fun GradeBadge(
    grade: Double?,
    modifier: Modifier = Modifier,
    size: GradeBadgeSize = GradeBadgeSize.SMALL,
    source: GradeSource = GradeSource.HUMAN,
) {
    val colors = Slab.colors
    val noValue = grade == null || source == GradeSource.RAW || source == GradeSource.BLOCKED
    val value = when {
        noValue -> if (source == GradeSource.RAW) "RAW" else "—"
        else -> "%.1f".format(grade)
    }
    // The label comes from the node's served scale (never compiled in); without it the number prints alone.
    val rung = if (noValue) null else com.comicgrader.app.grade.LocalGradeScale.current?.labelFor(grade!!)
    val spoken = when (source) {
        GradeSource.BLOCKED -> ""
        GradeSource.RAW -> "RAW"
        GradeSource.AI -> listOfNotNull("AI $value", rung?.label).joinToString(", ")
        GradeSource.HUMAN -> listOfNotNull(value, rung?.label).joinToString(", ")
    }
    val band = if (noValue) null else gradeBand(grade!!)
    val fill = band?.let { colors.bandFill(it) } ?: colors.surfaceRaised
    val ink = band?.let { colors.bandInk(it) } ?: colors.textSecondary
    val dims = when (size) {
        GradeBadgeSize.SMALL -> BadgeDims(minW = 24.dp, minH = 24.dp, valueSp = 12.sp, labelSp = 9.sp, padH = 4.dp, padV = 3.dp)
        GradeBadgeSize.LARGE -> BadgeDims(48.dp, 48.dp, 32.sp, 11.sp, 7.dp, 4.dp)
        GradeBadgeSize.HERO -> BadgeDims(96.dp, 96.dp, 64.sp, 14.sp, 10.dp, 8.dp)
    }
    Row(
        modifier = modifier
            .clip(RoundedCornerShape(7.dp))
            .background(colors.surfaceRaised)
            .semantics { contentDescription = spoken.ifEmpty { value } },
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Box(
            modifier = Modifier
                .defaultMinSize(minWidth = dims.minW, minHeight = dims.minH)
                .background(fill)
                .padding(horizontal = dims.padH, vertical = dims.padV),
            contentAlignment = Alignment.Center,
        ) {
            Text(
                text = value,
                color = ink,
                fontFamily = MaterialTheme.typography.labelMedium.fontFamily,
                fontSize = dims.valueSp,
                fontWeight = FontWeight.W600,
                lineHeight = dims.valueSp,
            )
        }
        if (rung != null) {
            Text(
                text = rung.short,
                color = colors.textPrimary,
                fontFamily = MaterialTheme.typography.labelMedium.fontFamily,
                fontSize = dims.labelSp,
                fontWeight = FontWeight.W600,
                modifier = Modifier.padding(horizontal = dims.padH),
            )
        }
        if (source == GradeSource.AI && !noValue) {
            Text(
                text = "AI",
                color = colors.textSecondary,
                fontFamily = MaterialTheme.typography.bodySmall.fontFamily,
                fontSize = dims.labelSp,
                fontWeight = FontWeight.W600,
                modifier = Modifier.padding(horizontal = dims.padH),
            )
        }
    }
}

private data class BadgeDims(
    val minW: androidx.compose.ui.unit.Dp,
    val minH: androidx.compose.ui.unit.Dp,
    val valueSp: androidx.compose.ui.unit.TextUnit,
    val labelSp: androidx.compose.ui.unit.TextUnit,
    val padH: androidx.compose.ui.unit.Dp,
    val padV: androidx.compose.ui.unit.Dp,
)

/**
 * DefectDot - a single severity indicator dot.
 * Mirrors impressable-pwa/src/components/UI/DefectDot.tsx.
 *   low    = TextSecondary
 *   medium = Warning (yellow accent)
 *   high   = Danger
 *
 * Never uses a grade-scale hue.
 */
@Composable
fun DefectDot(
    severity: DefectSeverity = DefectSeverity.LOW,
    modifier: Modifier = Modifier,
    tooltip: String? = null,
) {
    val color = when (severity) {
        DefectSeverity.LOW -> Slab.colors.textSecondary
        DefectSeverity.MEDIUM -> MaterialTheme.colorScheme.secondary
        DefectSeverity.HIGH -> MaterialTheme.colorScheme.error
    }
    val m = if (tooltip != null) modifier.semantics { contentDescription = tooltip } else modifier
    Box(
        modifier = m
            .size(8.dp)
            .clip(RoundedCornerShape(50))
            .background(color),
    )
}

/**
 * SubTabPill - in-section navigation/filter chip.
 * Mirrors impressable-pwa/src/components/UI/SubTabPill.tsx.
 * Active = teal background, on-teal text. Inactive = surface-2 background,
 * secondary text.
 */
@Composable
fun SubTabPill(
    label: String,
    active: Boolean,
    modifier: Modifier = Modifier,
    enabled: Boolean = true,
    onClick: () -> Unit = {},
) {
    val bg = if (active) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.surfaceVariant
    val fg = if (active) MaterialTheme.colorScheme.onPrimary else Slab.colors.textSecondary
    TextButton(
        onClick = onClick,
        enabled = enabled,
        modifier = modifier
            .clip(RoundedCornerShape(50))
            .background(bg)
            .semantics { contentDescription = label },
        contentPadding = PaddingValues(horizontal = 14.dp, vertical = 8.dp),
    ) {
        Text(
            text = label,
            color = fg,
            fontFamily = MaterialTheme.typography.bodyMedium.fontFamily,
            fontSize = 13.sp,
            fontWeight = if (active) FontWeight.W500 else FontWeight.W400,
        )
    }
}

/**
 * SubTabPillRow - a horizontally scrollable row of SubTabPills.
 * Mirrors the PWA SubTabPillRow wrapper.
 */
@Composable
fun SubTabPillRow(
    modifier: Modifier = Modifier,
    content: @Composable RowScope.() -> Unit,
) {
    LazyRow(
        modifier = modifier,
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        item {
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp), content = content)
        }
    }
}

/**
 * ActionBar - a bottom CTA container.
 * Mirrors impressable-pwa/src/components/UI/ActionBar.tsx.
 * Children each get equal weight (flex: 1). Background is bg with a top
 * border; safe-area inset is respected by the Scaffold that hosts it.
 */
@Composable
fun ActionBar(
    modifier: Modifier = Modifier,
    content: @Composable RowScope.() -> Unit,
) {
    Row(
        modifier = modifier
            .fillMaxWidth()
            .background(MaterialTheme.colorScheme.background)
            .semantics { contentDescription = "Action bar" },
        horizontalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        content()
    }
}

/**
 * EmptyState - halftone line-art empty state with variant copy.
 * Mirrors impressable-pwa/src/components/UI/EmptyState.tsx.
 * Three variants: collection, wantlist, history. Each renders a simple
 * line-art motif (panel, bookmark, clock) in TextMuted and the default
 * heading copy.
 */
enum class EmptyStateVariant { COLLECTION, WANTLIST, HISTORY }

@Composable
fun EmptyState(
    variant: EmptyStateVariant,
    modifier: Modifier = Modifier,
    title: String? = null,
    action: (@Composable () -> Unit)? = null,
) {
    val heading = title ?: when (variant) {
        EmptyStateVariant.COLLECTION -> "Start by scanning your first comic."
        EmptyStateVariant.WANTLIST -> "Add comics you're hunting for."
        EmptyStateVariant.HISTORY -> "No scans yet. Your audit trail will appear here."
    }
    Column(
        modifier = modifier
            .fillMaxWidth()
            .padding(vertical = 40.dp, horizontal = 16.dp)
            .semantics { contentDescription = heading },
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.Center,
    ) {
        when (variant) {
            EmptyStateVariant.COLLECTION -> HalftonePanelArt()
            EmptyStateVariant.WANTLIST -> HalftoneBookmarkArt()
            EmptyStateVariant.HISTORY -> HalftoneClockArt()
        }
        Text(
            text = heading,
            color = Slab.colors.textSecondary,
            style = MaterialTheme.typography.bodyMedium,
            modifier = Modifier.padding(top = 16.dp),
        )
        if (action != null) {
            Box(modifier = Modifier.padding(top = 16.dp)) { action() }
        }
    }
}

@Composable
private fun HalftonePanelArt() {
    val stroke = Slab.colors.textMuted
    Canvas(modifier = Modifier.size(120.dp)) {
        val w = this.size.width
        val h = this.size.height
        drawRoundRect(
            color = stroke.copy(alpha = 0.55f),
            topLeft = Offset(w * 0.15f, h * 0.12f),
            size = Size(w * 0.7f, h * 0.77f),
            cornerRadius = CornerRadius(6f),
            style = Stroke(width = 1.5f),
        )
        val cx = w * 0.5f
        val cy = h * 0.45f
        val r = w * 0.18f
        val path = Path().apply { starPath(cx, cy, r, r * 0.5f, 5) }
        drawPath(path = path, color = stroke.copy(alpha = 0.75f), style = Stroke(width = 1.5f))
        drawLine(
            color = stroke.copy(alpha = 0.4f),
            start = Offset(w * 0.25f, h * 0.72f),
            end = Offset(w * 0.75f, h * 0.72f),
            strokeWidth = 1.2f,
        )
        drawLine(
            color = stroke.copy(alpha = 0.3f),
            start = Offset(w * 0.25f, h * 0.77f),
            end = Offset(w * 0.62f, h * 0.77f),
            strokeWidth = 1.2f,
        )
    }
}

@Composable
private fun HalftoneBookmarkArt() {
    val stroke = Slab.colors.textMuted
    Canvas(modifier = Modifier.size(120.dp)) {
        val w = this.size.width
        val h = this.size.height
        val path = Path().apply {
            moveTo(w * 0.33f, h * 0.13f)
            lineTo(w * 0.67f, h * 0.13f)
            lineTo(w * 0.67f, h * 0.87f)
            lineTo(w * 0.5f, h * 0.73f)
            lineTo(w * 0.33f, h * 0.87f)
            close()
        }
        drawPath(path = path, color = stroke.copy(alpha = 0.6f), style = Stroke(width = 1.5f))
        val star = Path().apply { starPath(w * 0.5f, h * 0.42f, w * 0.15f, w * 0.075f, 5) }
        drawPath(path = star, color = stroke.copy(alpha = 0.75f), style = Stroke(width = 1.5f))
    }
}

@Composable
private fun HalftoneClockArt() {
    val stroke = Slab.colors.textMuted
    Canvas(modifier = Modifier.size(120.dp)) {
        val w = this.size.width
        val h = this.size.height
        val cx = w * 0.5f
        val cy = h * 0.5f
        val r = w * 0.33f
        drawCircle(
            color = stroke.copy(alpha = 0.55f),
            radius = r,
            center = Offset(cx, cy),
            style = Stroke(width = 1.5f),
        )
        for (deg in 0..330 step 30) {
            val rad = deg * Math.PI / 180.0
            val x1 = cx + (r * 0.9f * sin(rad)).toFloat()
            val y1 = cy - (r * 0.9f * cos(rad)).toFloat()
            val x2 = cx + (r * sin(rad)).toFloat()
            val y2 = cy - (r * cos(rad)).toFloat()
            drawLine(
                color = stroke.copy(alpha = 0.4f),
                start = Offset(x1, y1),
                end = Offset(x2, y2),
                strokeWidth = 1f,
            )
        }
        drawLine(
            color = stroke.copy(alpha = 0.7f),
            start = Offset(cx, cy),
            end = Offset(cx, cy - r * 0.55f),
            strokeWidth = 1.8f,
        )
        drawLine(
            color = stroke.copy(alpha = 0.6f),
            start = Offset(cx, cy),
            end = Offset(cx + r * 0.3f, cy),
            strokeWidth = 1.5f,
        )
        drawCircle(color = stroke.copy(alpha = 0.7f), radius = 2.5f, center = Offset(cx, cy))
    }
}

/** Draws a 5-point star (10 vertices, alternating outer/inner radius) into [path]. */
private fun Path.starPath(cx: Float, cy: Float, outerR: Float, innerR: Float, points: Int) {
    for (i in 0 until points * 2) {
        val angle = (i * (180.0 / points) - 90.0) * Math.PI / 180.0
        val radius = if (i % 2 == 0) outerR else innerR
        val x = cx + (radius * cos(angle)).toFloat()
        val y = cy + (radius * sin(angle)).toFloat()
        if (i == 0) moveTo(x, y) else lineTo(x, y)
    }
    close()
}
