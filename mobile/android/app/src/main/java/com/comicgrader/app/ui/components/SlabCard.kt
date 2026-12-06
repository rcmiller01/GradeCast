package com.comicgrader.app.ui.components

import com.comicgrader.app.ui.theme.Slab
import androidx.compose.animation.core.RepeatMode
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

/**
 * SlabCard state, mirrored from the PWA SlabCard.
 *   RAW     - scanned but ungraded
 *   AI      - AI-graded
 *   HUMAN   - human-graded
 *   BLOCKED - blocked attempt (de-emphasised, berry border)
 *   LOADING - skeleton placeholder
 */
enum class SlabCardState { RAW, AI, HUMAN, BLOCKED, LOADING }

enum class Pressability { HIGH, MEDIUM, LOW }

/**
 * SlabCard - the primary collection grid tile.
 *
 * Mirrors impressable-pwa/src/components/UI/SlabCard.tsx:
 *   - cover (2:3 aspect) with GradeBadge overlay top-right
 *   - title (max 2 lines)
 *   - defect dot row
 *   - optional notes (1 line, ellipsised)
 *   - footer: date/source + pressability pill
 *
 * High-grade (>=9) gets a gold-tinted border. Blocked gets a berry border and
 * de-emphasised text. Loading renders a pulsing skeleton.
 *
 * All colours come from design tokens; no magic numbers except the token
 * definitions in Theme.kt.
 */
@Composable
fun SlabCard(
    modifier: Modifier = Modifier,
    title: String? = null,
    issue: String? = null,
    coverUrl: String? = null,
    grade: Double? = null,
    state: SlabCardState = SlabCardState.RAW,
    defects: List<DefectSeverity> = emptyList(),
    notes: String? = null,
    date: String? = null,
    pressability: Pressability? = null,
) {
    if (state == SlabCardState.LOADING) {
        SlabCardSkeleton(modifier)
        return
    }
    val isHighGrade = grade != null && grade >= 9
    val source = when (state) {
        SlabCardState.RAW -> GradeSource.RAW
        SlabCardState.AI -> GradeSource.AI
        SlabCardState.HUMAN -> GradeSource.HUMAN
        SlabCardState.BLOCKED -> GradeSource.BLOCKED
        SlabCardState.LOADING -> GradeSource.RAW
    }
    val displayGrade = if (state == SlabCardState.BLOCKED) null else grade
    val displayTitle = listOfNotNull(title, issue).joinToString(" ").ifEmpty { "Untitled comic" }
    val borderColor = when {
        state == SlabCardState.BLOCKED -> MaterialTheme.colorScheme.error
        isHighGrade -> Slab.colors.warning.copy(alpha = 0.5f)
        else -> Slab.colors.border
    }
    val titleColor = if (state == SlabCardState.BLOCKED) Slab.colors.textSecondary else MaterialTheme.colorScheme.onSurface

    Column(
        modifier = modifier
            .clip(RoundedCornerShape(12.dp))
            .background(Slab.colors.surface)
            .border(width = 1.dp, color = borderColor, shape = RoundedCornerShape(12.dp))
            .padding(12.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        // Cover
        Box(
            modifier = Modifier
                .fillMaxWidth()
                .aspectRatio(2f / 3f)
                .clip(RoundedCornerShape(6.dp))
                .background(Slab.colors.surfaceRaised),
            contentAlignment = Alignment.TopEnd,
        ) {
            // Real cover image rendering would use Coil; this port leaves a
            // surface placeholder when no URL is available. A later ticket
            // wires CoilAsyncImage once the image-loading dep is added.
            if (coverUrl == null) {
                Box(Modifier.fillMaxSize())
            }
            GradeBadge(
                grade = displayGrade,
                source = source,
                size = GradeBadgeSize.LARGE,
                modifier = Modifier.padding(8.dp),
            )
        }
        // Title
        Text(
            text = displayTitle,
            color = titleColor,
            style = MaterialTheme.typography.bodyMedium,
            fontWeight = FontWeight.W500,
            maxLines = 2,
            overflow = TextOverflow.Ellipsis,
        )
        // Defect dots
        if (defects.isNotEmpty()) {
            Row(
                horizontalArrangement = Arrangement.spacedBy(5.dp),
                modifier = Modifier.semanticsDefects(defects.size),
            ) {
                defects.forEach { DefectDot(severity = it) }
            }
        }
        // Notes
        if (notes != null) {
            Text(
                text = notes,
                color = Slab.colors.textSecondary,
                style = MaterialTheme.typography.bodySmall,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
        }
        // Footer
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(
                text = date ?: "",
                color = Slab.colors.textMuted,
                fontFamily = MaterialTheme.typography.labelSmall.fontFamily,
                fontSize = 10.sp,
            )
            pressability?.let { p ->
                val (pColor, pLabel) = when (p) {
                    Pressability.HIGH -> MaterialTheme.colorScheme.secondary to "High"
                    Pressability.MEDIUM -> Slab.colors.warning to "Medium"
                    Pressability.LOW -> Slab.colors.textMuted to "Low"
                }
                Text(
                    text = pLabel,
                    color = pColor,
                    fontFamily = MaterialTheme.typography.labelSmall.fontFamily,
                    fontSize = 10.sp,
                    modifier = Modifier
                        .clip(RoundedCornerShape(50))
                        .border(width = 1.dp, color = pColor, shape = RoundedCornerShape(50))
                        .padding(horizontal = 6.dp, vertical = 3.dp),
                )
            }
        }
    }
}

@Composable
private fun SlabCardSkeleton(modifier: Modifier) {
    val transition = rememberInfiniteTransition(label = "slab-pulse")
    val alpha by transition.animateFloat(
        initialValue = 0.55f,
        targetValue = 1f,
        animationSpec = infiniteRepeatable(tween(1600), RepeatMode.Reverse),
        label = "slab-alpha",
    )
    Column(
        modifier = modifier
            .clip(RoundedCornerShape(12.dp))
            .background(Slab.colors.surface)
            .border(width = 1.dp, color = Slab.colors.border, shape = RoundedCornerShape(12.dp))
            .padding(12.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        Box(
            Modifier
                .fillMaxWidth()
                .aspectRatio(2f / 3f)
                .clip(RoundedCornerShape(6.dp))
                .background(Slab.colors.surfaceRaised)
                .alpha(alpha),
        )
        Box(
            Modifier
                .fillMaxWidth(0.8f)
                .size(14.dp)
                .clip(RoundedCornerShape(4.dp))
                .background(Slab.colors.surfaceRaised)
                .alpha(alpha),
        )
        Box(
            Modifier
                .fillMaxWidth(0.6f)
                .size(12.dp)
                .clip(RoundedCornerShape(4.dp))
                .background(Slab.colors.surfaceRaised)
                .alpha(alpha),
        )
    }
}

private fun Modifier.semanticsDefects(count: Int): Modifier =
    this.then(androidx.compose.ui.Modifier.semantics {
        contentDescription = "$count defects"
    })
