package com.comicgrader.app.ui.collection

import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.LocalContentColor
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.comicgrader.app.collection.CollectionItem
import com.comicgrader.app.collection.CollectionSort
import com.comicgrader.app.collection.displayName
import com.comicgrader.app.collection.sortedFor
import com.comicgrader.app.ui.theme.Slab
import com.comicgrader.app.ui.components.EmptyState
import com.comicgrader.app.ui.components.EmptyStateVariant
import com.comicgrader.app.ui.components.SlabCard
import com.comicgrader.app.ui.components.SlabCardState

/**
 * CollectionListScreen - the SlabCard grid of collection items.
 *
 * Mirrors impressable-pwa/src/routes/CollectionListPage.tsx's grid surface:
 * a 2-column SlabCard grid (mobile) backed by the local CollectionStore.
 * Each item maps to a SlabCard with its grade badge and provenance date.
 *
 * Deleting (DESIGN.md, Recently deleted): long-press a card to start selecting, tap to add or
 * remove, then Delete. One comic is deleted at once; two or more ask first. Either way there is a
 * 10-second Undo Snackbar, then 30 days in Recently deleted, reached from the top-right overflow
 * menu with its count.
 *
 * The items are the node's collection synced to this phone (or the device's own old list when the
 * node turns sync off for the account). Wanted comics are not books you have, so the caller passes
 * them to the Wantlist instead. Export, typed grades and prices stay off the phone.
 */
@OptIn(ExperimentalFoundationApi::class)
@Composable
fun CollectionListScreen(
    items: List<CollectionItem>,
    modifier: Modifier = Modifier,
    deletedCount: Int = 0,
    onDelete: (List<String>) -> Unit = {},
    onUndoDelete: (List<String>) -> Unit = {},
    onOpenRecentlyDeleted: () -> Unit = {},
    sort: CollectionSort = CollectionSort.DEFAULT,
    onSortChange: (CollectionSort) -> Unit = {},
    onOpenItem: (String) -> Unit = {},
    /** True when the node lets this phone read the collection but not change it (read-only sync). */
    readOnly: Boolean = false,
    sortOptions: List<CollectionSort> = CollectionSort.LOCAL_OPTIONS,
    /** One line under the count when the synced list may be out of date (for example offline). */
    syncNote: String? = null,
    /** When set, tapping the note dismisses it (used for things the user should read, such as "updated elsewhere"). */
    onDismissNote: (() -> Unit)? = null,
    /** Saved comics the migration set aside as lookalikes; the menu offers the review while there are any. */
    reviewCount: Int = 0,
    onOpenReview: () -> Unit = {},
) {
    // The screen's own text colour, so the glyph buttons below read the same in both themes.
    val glyphColor = LocalContentColor.current
    val ordered = remember(items, sort) { items.sortedFor(sort) }
    var selected by remember { mutableStateOf(emptyList<String>()) }
    var confirmDelete by remember { mutableStateOf(false) }
    var menuOpen by remember { mutableStateOf(false) }
    val snackbar = remember { SnackbarHostState() }
    val scope = rememberCoroutineScope()
    // Ids that vanished (deleted elsewhere, or undone away) must not stay selected.
    val liveSelected = selected.filter { id -> items.any { it.id == id } }
    val selecting = liveSelected.isNotEmpty()

    fun performDelete(ids: List<String>) {
        val names = items.filter { it.id in ids }.map { it.displayName }
        selected = emptyList()
        confirmDelete = false
        onDelete(ids)
        val message = if (names.size == 1) "${names.first()} deleted" else "${ids.size} comics deleted"
        scope.showUndoSnackbar(snackbar, message) { onUndoDelete(ids) }
    }

    Box(modifier = modifier.fillMaxSize()) {
        Column(
            modifier = Modifier.fillMaxSize(),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            if (selecting) {
                SelectionBar(
                    count = liveSelected.size,
                    glyph = glyphColor,
                    onDelete = {
                        if (liveSelected.size == 1) performDelete(liveSelected) else confirmDelete = true
                    },
                    onCancel = { selected = emptyList() },
                )
            } else {
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(start = 16.dp, end = 4.dp, top = 12.dp, bottom = 12.dp),
                    verticalAlignment = Alignment.Top,
                ) {
                    Column(
                        modifier = Modifier.weight(1f),
                        verticalArrangement = Arrangement.spacedBy(4.dp),
                    ) {
                        Text(
                            text = "COLLECTION / LIST",
                            color = Slab.colors.accent,
                            fontFamily = FontFamily.Monospace,
                            fontWeight = FontWeight.W500,
                            style = MaterialTheme.typography.labelMedium,
                        )
                        Text(
                            text = "Collection",
                            style = MaterialTheme.typography.headlineLarge,
                        )
                        Text(
                            text = if (items.isEmpty()) "No comics yet." else "${items.size} comics",
                            style = MaterialTheme.typography.bodyMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                        if (syncNote != null) {
                            Text(
                                text = if (onDismissNote != null) "$syncNote · Tap to dismiss" else syncNote,
                                style = MaterialTheme.typography.bodySmall,
                                color = Slab.colors.textMuted,
                                modifier = if (onDismissNote != null) Modifier.clickable(onClickLabel = "Dismiss", onClick = onDismissNote) else Modifier,
                            )
                        }
                    }
                    Box {
                        TextButton(
                            onClick = { menuOpen = true },
                            modifier = Modifier.semantics { contentDescription = "More options" },
                        ) { Text("⋮", style = MaterialTheme.typography.titleLarge, color = glyphColor) }
                        DropdownMenu(expanded = menuOpen, onDismissRequest = { menuOpen = false }) {
                            Text(
                                text = "SORT BY",
                                style = MaterialTheme.typography.labelSmall,
                                color = Slab.colors.textMuted,
                                modifier = Modifier.padding(horizontal = 16.dp, vertical = 8.dp),
                            )
                            sortOptions.forEach { option ->
                                DropdownMenuItem(
                                    text = { Text(option.label) },
                                    leadingIcon = { Text(if (option == sort) "✓" else " ", color = Slab.colors.accent) },
                                    modifier = Modifier.semantics { this.selected = option == sort },
                                    onClick = { menuOpen = false; onSortChange(option) },
                                )
                            }
                            HorizontalDivider(color = Slab.colors.borderSubtle)
                            if (reviewCount > 0) {
                                DropdownMenuItem(
                                    text = { Text("Saved comics to review · $reviewCount") },
                                    onClick = { menuOpen = false; onOpenReview() },
                                )
                            }
                            DropdownMenuItem(
                                text = { Text(if (deletedCount > 0) "Recently deleted · $deletedCount" else "Recently deleted") },
                                onClick = { menuOpen = false; onOpenRecentlyDeleted() },
                            )
                        }
                    }
                }
            }

            if (items.isEmpty()) {
                EmptyState(
                    variant = EmptyStateVariant.COLLECTION,
                    modifier = Modifier.fillMaxWidth(),
                )
            } else {
                LazyVerticalGrid(
                    columns = GridCells.Fixed(2),
                    modifier = Modifier.fillMaxSize(),
                    contentPadding = PaddingValues(16.dp),
                    horizontalArrangement = Arrangement.spacedBy(12.dp),
                    verticalArrangement = Arrangement.spacedBy(12.dp),
                ) {
                    items(ordered, key = { it.id }) { item ->
                        val isSelected = item.id in liveSelected
                        Box(
                            modifier = Modifier
                                .semantics {
                                    this.selected = isSelected
                                    contentDescription = if (isSelected) "${item.displayName}, selected" else item.displayName
                                }
                                .then(
                                    if (isSelected) Modifier.border(2.dp, Slab.colors.accent, RoundedCornerShape(12.dp)) else Modifier,
                                )
                                .combinedClickable(
                                    onClick = {
                                        if (selecting) {
                                            selected = if (isSelected) liveSelected - item.id else liveSelected + item.id
                                        } else {
                                            onOpenItem(item.id)
                                        }
                                    },
                                    onLongClick = {
                                        if (!readOnly) selected = if (isSelected) liveSelected - item.id else liveSelected + item.id
                                    },
                                ),
                        ) {
                            SlabCard(
                                title = item.displayName,
                                grade = item.gradeStr.toDoubleOrNull(),
                                state = SlabCardState.HUMAN,
                                notes = item.cardNotes(),
                                date = java.text.SimpleDateFormat("yyyy-MM-dd", java.util.Locale.US)
                                    .format(java.util.Date(item.acceptedAtEpochMs)),
                            )
                        }
                    }
                }
            }
        }
        SnackbarHost(hostState = snackbar, modifier = Modifier.align(Alignment.BottomCenter).padding(16.dp))
    }

    if (confirmDelete) {
        val picked = items.filter { it.id in liveSelected }
        AlertDialog(
            onDismissRequest = { confirmDelete = false },
            title = { Text("Delete ${picked.size} comics?") },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text("You can undo for 10 seconds, or restore from Recently deleted for 30 days.")
                    picked.take(5).forEach { Text(it.displayName, color = MaterialTheme.colorScheme.onSurfaceVariant) }
                    if (picked.size > 5) Text("+ ${picked.size - 5} more", color = MaterialTheme.colorScheme.onSurfaceVariant)
                }
            },
            confirmButton = {
                TextButton(onClick = { performDelete(picked.map { it.id }) }) {
                    Text("Delete ${picked.size} comics", color = Slab.colors.danger)
                }
            },
            dismissButton = { TextButton(onClick = { confirmDelete = false }) { Text("Cancel") } },
        )
    }
}

/** Contextual bar shown while comics are selected: count, Delete (danger text), and close. */
@Composable
private fun SelectionBar(count: Int, glyph: androidx.compose.ui.graphics.Color, onDelete: () -> Unit, onCancel: () -> Unit) {
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .padding(horizontal = 8.dp, vertical = 12.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        TextButton(onClick = onCancel, modifier = Modifier.semantics { contentDescription = "Cancel selection" }) {
            Text("✕", color = glyph)
        }
        Text(
            text = "$count selected",
            style = MaterialTheme.typography.titleMedium,
            modifier = Modifier.weight(1f),
        )
        TextButton(onClick = onDelete) { Text(if (count > 1) "Delete…" else "Delete", color = Slab.colors.danger) }
    }
}

/** The node's value first (the line is one ellipsised line, so the money must not be the part that is cut), then the provenance wording. */
internal fun CollectionItem.cardNotes(): String =
    if (fmvValue == null) provenanceDisplay else "${formatDollars(fmvValue)} · $provenanceDisplay"

internal fun formatDollars(value: Double): String = java.text.NumberFormat.getCurrencyInstance(java.util.Locale.US).format(value)
