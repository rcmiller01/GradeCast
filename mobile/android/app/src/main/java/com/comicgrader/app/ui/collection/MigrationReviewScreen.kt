package com.comicgrader.app.ui.collection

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
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.LocalContentColor
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import com.comicgrader.app.collection.CollectionItem
import com.comicgrader.app.collection.displayName
import com.comicgrader.app.collection.sync.ReviewEntry
import com.comicgrader.app.collection.sync.SyncedItem
import com.comicgrader.app.ui.theme.Slab
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/**
 * Saved comics that look like ones already in the collection (same title, issue, publisher and year) but have a different id,
 * so the move did not merge them or upload them. For each, say whether it is the same comic (nothing is added) or a separate copy
 * (it is added). Nothing here is decided for the person, and nothing is lost in the meantime.
 */
@Composable
fun MigrationReviewScreen(
    entries: List<ReviewEntry>,
    onSame: (localId: String, serverId: String) -> Unit,
    onSeparate: (localId: String) -> Unit,
    onBack: () -> Unit,
    modifier: Modifier = Modifier,
) {
    val colors = Slab.colors
    val glyphColor = LocalContentColor.current
    Column(modifier = modifier.fillMaxSize()) {
        Row(
            modifier = Modifier.fillMaxWidth().padding(horizontal = 4.dp, vertical = 8.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            TextButton(onClick = onBack, modifier = Modifier.semantics { contentDescription = "Back" }) { Text("←", color = glyphColor) }
            Text("Saved comics to review", style = MaterialTheme.typography.titleLarge, modifier = Modifier.weight(1f))
        }
        if (entries.isEmpty()) {
            Column(
                modifier = Modifier.fillMaxSize().padding(32.dp),
                horizontalAlignment = Alignment.CenterHorizontally,
                verticalArrangement = Arrangement.Center,
            ) {
                Text("Nothing left to review", style = MaterialTheme.typography.titleMedium)
                TextButton(onClick = onBack, modifier = Modifier.padding(top = 8.dp)) { Text("Back to collection", color = colors.accent) }
            }
            return@Column
        }
        Text(
            text = "These comics were saved on this phone before it synced. Each looks like one already in your collection. Say whether it is the same comic, or a separate copy to add.",
            style = MaterialTheme.typography.bodyMedium,
            color = colors.textSecondary,
            modifier = Modifier.padding(horizontal = 16.dp, vertical = 8.dp),
        )
        LazyColumn(modifier = Modifier.fillMaxSize(), verticalArrangement = Arrangement.spacedBy(12.dp)) {
            items(entries, key = { it.local.id }) { entry ->
                Column(
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(horizontal = 16.dp)
                        .clip(RoundedCornerShape(12.dp))
                        .background(colors.surface)
                        .padding(16.dp),
                    verticalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    SavedSide(entry.local)
                    HorizontalDivider(color = colors.borderSubtle)
                    if (entry.candidates.isEmpty()) {
                        Text("The comic it looked like is no longer in your collection.", style = MaterialTheme.typography.bodySmall, color = colors.textMuted)
                    }
                    entry.candidates.forEach { candidate ->
                        CandidateSide(candidate)
                        TextButton(onClick = { onSame(entry.local.id, candidate.id) }) { Text("Same comic", color = colors.accent) }
                    }
                    TextButton(onClick = { onSeparate(entry.local.id) }) { Text("Separate copy", color = colors.accent) }
                }
            }
        }
    }
}

@Composable
private fun SavedSide(item: CollectionItem) {
    val colors = Slab.colors
    Text("Saved on this phone", style = MaterialTheme.typography.labelSmall, color = colors.textMuted)
    Text(item.displayName, style = MaterialTheme.typography.titleMedium)
    val added = SimpleDateFormat("MMM d, yyyy", Locale.US).format(Date(item.acceptedAtEpochMs))
    Text(
        "${item.gradeStr} · ${item.provenanceDisplay} · Added $added",
        style = MaterialTheme.typography.bodySmall,
        color = colors.textSecondary,
    )
    if (item.deletedAtEpochMs != null) {
        Text("Was deleted on this phone (it will be deleted in your collection too if it is the same comic)", style = MaterialTheme.typography.bodySmall, color = colors.warning)
    }
}

@Composable
private fun CandidateSide(item: SyncedItem) {
    val colors = Slab.colors
    Text("In your collection", style = MaterialTheme.typography.labelSmall, color = colors.textMuted)
    Text(item.displayName, style = MaterialTheme.typography.titleMedium)
    val grade = item.grade?.let { "%.1f".format(Locale.US, it) } ?: "Not graded"
    val value = item.fmvValue?.let { " · " + java.text.NumberFormat.getCurrencyInstance(Locale.US).format(it) }.orEmpty()
    Text(grade + value, style = MaterialTheme.typography.bodySmall, color = colors.textSecondary)
}
