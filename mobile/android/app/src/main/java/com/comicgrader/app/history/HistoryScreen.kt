package com.comicgrader.app.history

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.comicgrader.app.ui.components.EmptyState
import com.comicgrader.app.ui.theme.Slab
import com.comicgrader.app.ui.components.EmptyStateVariant
import com.comicgrader.app.ui.components.GradeBadge
import com.comicgrader.app.ui.components.GradeBadgeSize
import com.comicgrader.app.ui.components.GradeSource
import com.comicgrader.app.ui.components.SubTabPill

/**
 * The History screen, restyled to the comic-noir design system.
 *
 * Mirrors the PWA HistoryPage restyle (commit e57f65b3e):
 *   - row layout with border + surface-1 background (not a flat list)
 *   - SubTabPill filter chips (All / Delivered / Failed / Blocked)
 *   - blocked attempts de-emphasised (TextSecondary, no grade badge)
 *   - EmptyState when no rows match
 *
 * Record-only per PRD v1 scope: no editing, no sync. Grades render in mono.
 */
@Composable
fun HistoryScreen(
    store: HistoryStore,
    modifier: Modifier = Modifier,
) {
    val rows by store.updates.collectAsState()
    var filter by rememberSaveable { mutableStateOf(HistoryFilter.ALL) }
    val filtered = remember(rows, filter) {
        when (filter) {
            HistoryFilter.ALL -> rows
            HistoryFilter.DELIVERED -> rows.filter { it.outcome == ScanOutcome.DELIVERED }
            HistoryFilter.FAILED -> rows.filter { it.outcome == ScanOutcome.FAILED }
            HistoryFilter.BLOCKED -> rows.filter { it.outcome == ScanOutcome.BLOCKED }
        }
    }

    Column(
        modifier = modifier
            .fillMaxSize()
            .padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Text("History", style = MaterialTheme.typography.headlineLarge)

        // Filter chips
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            HistoryFilter.entries.forEach { f ->
                SubTabPill(
                    label = f.label,
                    active = filter == f,
                    onClick = { filter = f },
                )
            }
        }

        if (filtered.isEmpty()) {
            EmptyState(
                variant = EmptyStateVariant.HISTORY,
                modifier = Modifier.fillMaxWidth(),
            )
        } else {
            LazyColumn(
                modifier = Modifier.fillMaxSize(),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                items(filtered, key = { it.recordId }) { row ->
                    HistoryRow(row)
                }
            }
        }
    }
}

@Composable
private fun HistoryRow(row: HistoryRecord) {
    val blocked = row.outcome == ScanOutcome.BLOCKED
    val titleColor = if (blocked) Slab.colors.textSecondary else MaterialTheme.colorScheme.onSurface

    Row(
        modifier = Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(10.dp))
            .background(Slab.colors.surface)
            .padding(horizontal = 12.dp, vertical = 10.dp),
        horizontalArrangement = Arrangement.SpaceBetween,
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Column(
            modifier = Modifier.weight(1f),
            verticalArrangement = Arrangement.spacedBy(2.dp),
        ) {
            Text(
                text = row.planName,
                color = titleColor,
                style = MaterialTheme.typography.bodyMedium,
                fontWeight = FontWeight.W500,
            )
            Text(
                text = java.text.SimpleDateFormat("yyyy-MM-dd HH:mm", java.util.Locale.US)
                    .format(java.util.Date(row.timestampEpochMs)),
                color = Slab.colors.textMuted,
                style = MaterialTheme.typography.labelMedium,
            )
        }
        Column(
            horizontalAlignment = Alignment.End,
            verticalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            // Outcome pill
            val (pillColor, pillText) = when (row.outcome) {
                ScanOutcome.DELIVERED -> MaterialTheme.colorScheme.secondary to "DELIVERED"
                ScanOutcome.FAILED -> MaterialTheme.colorScheme.error to "FAILED"
                ScanOutcome.BLOCKED -> Slab.colors.textSecondary to "BLOCKED"
            }
            Text(
                text = pillText,
                color = pillColor,
                fontFamily = FontFamily.Monospace,
                fontWeight = FontWeight.W500,
                style = MaterialTheme.typography.labelSmall,
                modifier = Modifier
                    .clip(RoundedCornerShape(50))
                    .background(pillColor.copy(alpha = 0.12f))
                    .padding(horizontal = 8.dp, vertical = 2.dp),
            )
            // Grade badge (only for delivered rows; blocked/failed show none)
            if (row.outcome == ScanOutcome.DELIVERED && row.gradeStr != null) {
                GradeBadge(
                    grade = row.gradeStr.toDoubleOrNull(),
                    source = GradeSource.HUMAN,
                    size = GradeBadgeSize.SMALL,
                )
            }
        }
    }
}

enum class HistoryFilter(val label: String) {
    ALL("All"),
    DELIVERED("Delivered"),
    FAILED("Failed"),
    BLOCKED("Blocked"),
}
