package com.comicgrader.app.ui.collection

import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.LocalContentColor
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.comicgrader.app.collection.CollectionItem
import com.comicgrader.app.collection.RecentlyDeletedRules
import com.comicgrader.app.collection.displayName
import com.comicgrader.app.collection.naturalCompare
import com.comicgrader.app.collection.sync.SyncFailure
import com.comicgrader.app.ui.components.GradeBadge
import com.comicgrader.app.ui.components.GradeBadgeSize
import com.comicgrader.app.ui.components.GradeSource
import com.comicgrader.app.ui.theme.Slab
import java.text.SimpleDateFormat
import java.time.ZoneId
import java.util.Date
import java.util.Locale
import java.util.TimeZone

/** Whether the list on screen is current, from the last sync with the node (DESIGN.md, Recently deleted, States). */
sealed interface DeletedListStatus {
    /** The last sync worked (or the list is this device's own, which needs none). */
    data object Current : DeletedListStatus

    /** The node could not be reached: the cached rows are shown. */
    data class Offline(val lastSyncedEpochMs: Long?) : DeletedListStatus

    /** The node answered but the list could not be refreshed: [message] is the real error, the cached rows stay. */
    data class Failed(val message: String, val lastSyncedEpochMs: Long?) : DeletedListStatus
}

/**
 * The screen's status from the last sync's failure ([detail] is the syncer's own text, such as "HTTP 503") and when
 * the cache last synced ([SyncedCollectionDb.lastSyncedEpochMs][com.comicgrader.app.collection.sync.SyncedCollectionDb.lastSyncedEpochMs]).
 */
fun recentlyDeletedStatus(failure: SyncFailure?, detail: String?, lastSyncedEpochMs: Long?): DeletedListStatus = when (failure) {
    null -> DeletedListStatus.Current
    SyncFailure.OFFLINE -> DeletedListStatus.Offline(lastSyncedEpochMs)
    SyncFailure.UNAUTHORIZED -> DeletedListStatus.Failed("Your sign-in has run out. Sign in again to refresh.", lastSyncedEpochMs)
    SyncFailure.DISABLED -> DeletedListStatus.Failed("Collection sync is turned off for this account.", lastSyncedEpochMs)
    SyncFailure.SERVER -> DeletedListStatus.Failed(
        "The grading node answered with an error${detail?.takeIf { it.isNotBlank() }?.let { " ($it)" } ?: ""}.",
        lastSyncedEpochMs,
    )
    SyncFailure.BAD_RESPONSE -> DeletedListStatus.Failed("The grading node's answer could not be read.", lastSyncedEpochMs)
}

/** The orders Recently deleted offers. No value order: prices are off for the alpha (M2.8). */
enum class DeletedSort(val label: String) {
    /** The default: the comics about to be lost are on top. */
    EXPIRES("Expires soonest"),
    DELETED("Deleted most recently"),
    TITLE("Title, A to Z"),
}

/** The confirm-dialog and retention copy (DESIGN.md, without "price history" while no price reaches an account). */
object RecentlyDeletedCopy {
    const val RETENTION = "Comics you delete stay here for ${RecentlyDeletedRules.RETENTION_DAYS} days. " +
        "After that they're deleted forever, along with their grades and defect photos."
    const val DELETE_FOREVER_BODY = "This can't be undone. Their grades and defect photos will be erased."
    const val OFFLINE = "Offline · Delete forever and Empty need the grading node. A restore is sent when you reconnect."
    const val READ_ONLY = "This phone can show Recently deleted but not change it. Restore or delete comics on the web."
}

/**
 * Recently deleted: a full screen (not a sheet) reached from the Collection overflow menu. Comics stay here for 30
 * days, then they are removed for good. Restore needs no confirm; Delete forever and Empty always do.
 *
 * The rows are whichever collection the screens read: the node's, synced into this phone's cache (the default since
 * M4.3), or this device's own old list when sync is off. In the synced collection a restore is a queued change, so it
 * works offline; Delete forever and Empty wait for the node (sync plan section 3.6), and [status] says when the list
 * may be out of date. Search and sort survive rotation and process death (the design's SavedStateHandle keys).
 */
@OptIn(ExperimentalFoundationApi::class)
@Composable
fun RecentlyDeletedScreen(
    items: List<CollectionItem>,
    nowEpochMs: Long,
    onBack: () -> Unit,
    onRestore: (List<String>) -> Unit,
    onPurge: (List<String>) -> Unit,
    onEmpty: () -> Unit,
    modifier: Modifier = Modifier,
    zone: ZoneId = ZoneId.systemDefault(),
    /** True when the node lets this phone read the collection but not change it. */
    readOnly: Boolean = false,
    status: DeletedListStatus = DeletedListStatus.Current,
    /** Shown on the error panel as Retry; null hides it. */
    onRetry: (() -> Unit)? = null,
    /** Something the user should read, such as a change the node did not accept. */
    note: String? = null,
    /** When set, tapping the note dismisses it. */
    onDismissNote: (() -> Unit)? = null,
) {
    // The screen's own text colour, so the glyph buttons below read the same in both themes.
    val glyphColor = LocalContentColor.current
    var selected by remember { mutableStateOf(emptyList<String>()) }
    var confirm by remember { mutableStateOf<Confirm?>(null) }
    var menuOpen by remember { mutableStateOf(false) }
    var query by rememberSaveable { mutableStateOf("") }
    var sortName by rememberSaveable { mutableStateOf(DeletedSort.EXPIRES.name) }
    val sort = DeletedSort.entries.firstOrNull { it.name == sortName } ?: DeletedSort.EXPIRES
    val snackbar = remember { SnackbarHostState() }
    val scope = rememberCoroutineScope()
    val offline = status is DeletedListStatus.Offline
    // Permanent removals need the node at the time they are made; a restore can wait in the queue.
    val canPurge = !readOnly && !offline
    val liveSelected = selected.filter { id -> items.any { it.id == id } }
    val selecting = liveSelected.isNotEmpty()
    val dateFormat = remember(zone) {
        SimpleDateFormat("MMM d", Locale.US).apply { timeZone = TimeZone.getTimeZone(zone) }
    }
    val syncedFormat = remember(zone) {
        SimpleDateFormat("MMM d, h:mm a", Locale.US).apply { timeZone = TimeZone.getTimeZone(zone) }
    }
    val needle = query.trim().lowercase(Locale.ROOT)
    val visible = remember(items, needle, sort, nowEpochMs) {
        val deletedAt = { item: CollectionItem -> item.deletedAtEpochMs ?: nowEpochMs }
        val matching = if (needle.isEmpty()) items else items.filter { it.displayName.lowercase(Locale.ROOT).contains(needle) }
        when (sort) {
            DeletedSort.EXPIRES -> matching.sortedWith(compareBy<CollectionItem>(deletedAt).thenBy { it.id })
            DeletedSort.DELETED -> matching.sortedWith(compareByDescending<CollectionItem>(deletedAt).thenBy { it.id })
            DeletedSort.TITLE -> matching.sortedWith(Comparator<CollectionItem> { a, b -> naturalCompare(a.displayName, b.displayName) }.thenBy { it.id })
        }
    }

    fun restore(ids: List<String>) {
        val names = items.filter { it.id in ids }.map { it.displayName }
        selected = emptyList()
        onRestore(ids)
        scope.showPlainSnackbar(snackbar, if (names.size == 1) "Restored ${names.first()}" else "Restored ${ids.size} comics")
    }

    Box(modifier = modifier.fillMaxSize()) {
        Column(modifier = Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(bottom = 80.dp)) {
            Row(
                modifier = Modifier.fillMaxWidth().padding(horizontal = 4.dp, vertical = 8.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                TextButton(
                    onClick = if (selecting) ({ selected = emptyList() }) else onBack,
                    modifier = Modifier.semantics { contentDescription = if (selecting) "Cancel selection" else "Back" },
                ) { Text(if (selecting) "✕" else "←", color = glyphColor) }
                Text(
                    text = if (selecting) "${liveSelected.size} selected" else "Recently deleted",
                    style = MaterialTheme.typography.titleLarge,
                    modifier = Modifier.weight(1f),
                )
                if (selecting) {
                    TextButton(onClick = { restore(liveSelected) }) { Text("Restore", color = Slab.colors.accent) }
                    TextButton(onClick = { confirm = Confirm.Forever(liveSelected) }, enabled = canPurge) {
                        Text("Delete forever…", color = if (canPurge) Slab.colors.danger else Slab.colors.textDisabled)
                    }
                } else {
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
                            DeletedSort.entries.forEach { option ->
                                DropdownMenuItem(
                                    text = { Text(option.label) },
                                    leadingIcon = { Text(if (option == sort) "✓" else " ", color = Slab.colors.accent) },
                                    modifier = Modifier.semantics { this.selected = option == sort },
                                    onClick = { menuOpen = false; sortName = option.name; selected = emptyList() },
                                )
                            }
                            // Read-only: the node does not let this phone empty the list, so the item is not offered.
                            if (!readOnly) {
                                HorizontalDivider(color = Slab.colors.borderSubtle)
                                val canEmpty = canPurge && items.isNotEmpty()
                                DropdownMenuItem(
                                    text = { Text("Empty Recently deleted…", color = if (canEmpty) Slab.colors.danger else Slab.colors.textDisabled) },
                                    enabled = canEmpty,
                                    onClick = { menuOpen = false; confirm = Confirm.Empty },
                                )
                            }
                        }
                    }
                }
            }

            when (status) {
                DeletedListStatus.Current -> Unit
                is DeletedListStatus.Offline -> Banner(
                    lines = listOfNotNull(RecentlyDeletedCopy.OFFLINE, status.lastSyncedEpochMs?.let { "Last synced ${syncedFormat.format(Date(it))}" }),
                    background = Slab.colors.offlineSubtle,
                    edge = Slab.colors.offlineBorder,
                    polite = true,
                )
                is DeletedListStatus.Failed -> Banner(
                    title = "Couldn't load Recently deleted",
                    lines = listOfNotNull(status.message, status.lastSyncedEpochMs?.let { "Last synced ${syncedFormat.format(Date(it))}" }),
                    background = Slab.colors.dangerSubtle,
                    edge = Slab.colors.dangerBorder,
                    polite = false,
                    onRetry = onRetry,
                )
            }
            if (note != null) {
                Text(
                    text = if (onDismissNote != null) "$note · Tap to dismiss" else note,
                    style = MaterialTheme.typography.bodySmall,
                    color = Slab.colors.textMuted,
                    modifier = Modifier
                        .padding(horizontal = 16.dp, vertical = 4.dp)
                        .then(if (onDismissNote != null) Modifier.clickable(onClickLabel = "Dismiss", onClick = onDismissNote) else Modifier),
                )
            }

            if (items.isEmpty()) {
                Column(
                    modifier = Modifier.fillMaxWidth().padding(32.dp),
                    horizontalAlignment = Alignment.CenterHorizontally,
                    verticalArrangement = Arrangement.Center,
                ) {
                    Text("Nothing in Recently deleted", style = MaterialTheme.typography.titleMedium)
                    Text(
                        "Comics you delete stay here for ${RecentlyDeletedRules.RETENTION_DAYS} days, then they're removed for good.",
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.padding(top = 8.dp),
                    )
                    TextButton(onClick = onBack, modifier = Modifier.padding(top = 8.dp)) { Text("Back to collection", color = Slab.colors.accent) }
                }
            } else {
                Text(
                    text = "${items.size} ${if (items.size == 1) "comic" else "comics"}",
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    style = MaterialTheme.typography.bodyMedium,
                    modifier = Modifier.padding(horizontal = 16.dp),
                )
                if (readOnly) {
                    Text(
                        text = RecentlyDeletedCopy.READ_ONLY,
                        style = MaterialTheme.typography.bodyMedium,
                        modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 4.dp),
                    )
                }
                Text(
                    text = RecentlyDeletedCopy.RETENTION,
                    style = MaterialTheme.typography.bodyMedium,
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(16.dp)
                        .clip(RoundedCornerShape(8.dp))
                        .background(Slab.colors.infoSubtle)
                        .padding(12.dp),
                )
                OutlinedTextField(
                    value = query,
                    onValueChange = { query = it.take(200); selected = emptyList() },
                    label = { Text("Search deleted comics") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp),
                )
                if (visible.isEmpty()) {
                    Column(modifier = Modifier.fillMaxWidth().padding(24.dp), horizontalAlignment = Alignment.CenterHorizontally) {
                        Text("No deleted comics match “${query.trim()}”", style = MaterialTheme.typography.titleMedium)
                        TextButton(onClick = { query = "" }) { Text("Clear search", color = Slab.colors.accent) }
                    }
                }
                visible.forEach { item ->
                    val deletedAt = item.deletedAtEpochMs ?: nowEpochMs
                    val left = RecentlyDeletedRules.daysLeft(deletedAt, nowEpochMs, zone)
                    val soon = RecentlyDeletedRules.isExpiringSoon(left)
                    val isSelected = item.id in liveSelected
                    Column(
                        modifier = Modifier
                            .semantics {
                                this.selected = isSelected
                                contentDescription = if (isSelected) "${item.displayName}, selected" else item.displayName
                            }
                            .then(if (isSelected) Modifier.background(Slab.colors.surfaceSelected) else Modifier)
                            .combinedClickable(
                                onClick = {
                                    if (selecting) selected = if (isSelected) liveSelected - item.id else liveSelected + item.id
                                },
                                onLongClick = {
                                    if (!readOnly) selected = if (isSelected) liveSelected - item.id else liveSelected + item.id
                                },
                            )
                            .padding(horizontal = 16.dp, vertical = 12.dp),
                    ) {
                        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                            Column(modifier = Modifier.weight(1f)) {
                                Text(item.displayName, style = MaterialTheme.typography.bodyLarge, fontWeight = FontWeight.W500)
                                Text(
                                    if (item.wanted) "From your wantlist" else item.provenanceDisplay,
                                    style = MaterialTheme.typography.bodySmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                )
                            }
                            if (!item.wanted) {
                                GradeBadge(
                                    grade = item.gradeStr.toDoubleOrNull(),
                                    source = GradeSource.HUMAN,
                                    size = GradeBadgeSize.SMALL,
                                )
                            }
                        }
                        // Deleted date and the countdown. At 3 days or fewer the words say so and the
                        // warning colour is only added on top (never colour alone).
                        Text(
                            text = "Deleted ${dateFormat.format(Date(deletedAt))} · ${RecentlyDeletedRules.expiryLabel(left)}",
                            style = MaterialTheme.typography.bodySmall,
                            color = if (soon) Slab.colors.warning else MaterialTheme.colorScheme.onSurfaceVariant,
                            modifier = Modifier.padding(top = 4.dp),
                        )
                        if (!selecting && !readOnly) {
                            Row {
                                TextButton(onClick = { restore(listOf(item.id)) }) { Text("Restore", color = Slab.colors.accent) }
                                TextButton(onClick = { confirm = Confirm.Forever(listOf(item.id)) }, enabled = canPurge) {
                                    Text("Delete forever", color = if (canPurge) Slab.colors.danger else Slab.colors.textDisabled)
                                }
                            }
                        }
                    }
                    HorizontalDivider()
                }
            }
        }
        SnackbarHost(hostState = snackbar, modifier = Modifier.align(Alignment.BottomCenter).padding(16.dp))
    }

    when (val action = confirm) {
        null -> Unit
        is Confirm.Forever -> {
            val picked = items.filter { it.id in action.ids }
            AlertDialog(
                onDismissRequest = { confirm = null },
                title = {
                    Text(if (picked.size == 1) "Delete ${picked.first().displayName} forever?" else "Delete ${picked.size} comics forever?")
                },
                text = {
                    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        Text(RecentlyDeletedCopy.DELETE_FOREVER_BODY)
                        picked.take(5).forEach { Text(it.displayName, color = MaterialTheme.colorScheme.onSurfaceVariant) }
                        if (picked.size > 5) Text("+ ${picked.size - 5} more", color = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                },
                confirmButton = {
                    TextButton(onClick = {
                        val ids = picked.map { it.id }
                        confirm = null
                        selected = emptyList()
                        onPurge(ids)
                        scope.showPlainSnackbar(snackbar, if (ids.size == 1) "Deleted forever" else "${ids.size} comics deleted forever")
                    }) { Text(if (picked.size == 1) "Delete forever" else "Delete ${picked.size} forever", color = Slab.colors.danger) }
                },
                // Cancel is the safe default.
                dismissButton = { TextButton(onClick = { confirm = null }) { Text("Cancel") } },
            )
        }
        Confirm.Empty -> AlertDialog(
            onDismissRequest = { confirm = null },
            title = { Text("Empty Recently deleted?") },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text(
                        "${if (items.size == 1) "The comic" else "All ${items.size} comics"} will be deleted forever. This can't be undone.",
                    )
                    items.take(5).forEach { Text(it.displayName, color = MaterialTheme.colorScheme.onSurfaceVariant) }
                    if (items.size > 5) Text("+ ${items.size - 5} more", color = MaterialTheme.colorScheme.onSurfaceVariant)
                }
            },
            confirmButton = {
                TextButton(onClick = {
                    confirm = null
                    selected = emptyList()
                    onEmpty()
                    scope.showPlainSnackbar(snackbar, "Recently deleted emptied")
                }) { Text("Empty Recently deleted", color = Slab.colors.danger) }
            },
            dismissButton = { TextButton(onClick = { confirm = null }) { Text("Cancel") } },
        )
    }
}

/** The offline banner and the error panel: in the page flow, above the cached rows. */
@Composable
private fun Banner(
    lines: List<String>,
    background: androidx.compose.ui.graphics.Color,
    edge: androidx.compose.ui.graphics.Color,
    polite: Boolean,
    title: String? = null,
    onRetry: (() -> Unit)? = null,
) {
    Column(
        modifier = Modifier
            .fillMaxWidth()
            .padding(horizontal = 16.dp, vertical = 4.dp)
            .clip(RoundedCornerShape(8.dp))
            .background(background)
            .border(1.dp, edge, RoundedCornerShape(8.dp))
            .padding(12.dp)
            .semantics { liveRegion = if (polite) LiveRegionMode.Polite else LiveRegionMode.Assertive },
        verticalArrangement = Arrangement.spacedBy(4.dp),
    ) {
        title?.let { Text(it, style = MaterialTheme.typography.titleSmall, color = Slab.colors.danger) }
        lines.forEach { Text(it, style = MaterialTheme.typography.bodyMedium) }
        onRetry?.let { TextButton(onClick = it) { Text("Retry", color = Slab.colors.accent) } }
    }
}

private sealed interface Confirm {
    data class Forever(val ids: List<String>) : Confirm
    data object Empty : Confirm
}
