package com.comicgrader.app.ui.collection

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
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
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import com.comicgrader.app.collection.CollectionItem
import com.comicgrader.app.collection.displayName
import com.comicgrader.app.collection.sync.WantedComicInput
import com.comicgrader.app.collection.sync.WantedComicLimits
import com.comicgrader.app.collection.sync.WantlistAddResult
import com.comicgrader.app.ui.components.EmptyState
import com.comicgrader.app.ui.components.EmptyStateVariant
import com.comicgrader.app.ui.theme.Slab
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import kotlinx.coroutines.launch

/** What this phone may do with the wantlist, from the account's collection sync mode. */
enum class WantlistAccess {
    /** Full sync: add, remove and "I have it now". */
    CHANGE,

    /** Read-only sync: the list is shown, changes are made on the web. */
    VIEW_ONLY,

    /** Sync is off for this account: the phone has no copy of the server collection, so no wantlist to show. */
    SYNC_OFF,
}

/**
 * The wantlist (alpha plan M4.5, gap G5; Robert, 14 Oct: add, save and sync). A wanted comic is a comic of the
 * account's own collection marked as wanted (plan decision 2.5), so the list is the synced collection's wanted rows.
 * Adding goes to the server at once and needs a connection: a failed add is shown, keeps what was typed and can be
 * pressed again, but is not queued (as on the web). Removing is immediate, with 10 seconds to Undo, then 30 days in
 * Recently deleted. "I have it now" moves the comic into the collection. No prices: they are off for the alpha.
 */
@Composable
fun WantlistScreen(
    items: List<CollectionItem>,
    modifier: Modifier = Modifier,
    access: WantlistAccess = WantlistAccess.CHANGE,
    /** One line under the count when the list may be out of date (offline, signed out, a change not accepted). */
    syncNote: String? = null,
    onAdd: suspend (WantedComicInput) -> WantlistAddResult = { WantlistAddResult.NotAdded("Adding is not available here.") },
    /** Searches the comics catalogue (GCD) for the add form (Robert, 13 Nov: as the web's does). */
    onSearch: suspend (String) -> com.comicgrader.app.collection.sync.CatalogSearch = {
        com.comicgrader.app.collection.sync.CatalogSearch.Failed("The catalogue search is not available here.")
    },
    onRemove: (String) -> Unit = {},
    onUndoRemove: (String) -> Unit = {},
    /** Null hides "I have it now". */
    onHaveIt: ((String) -> Unit)? = null,
) {
    val snackbar = remember { SnackbarHostState() }
    val scope = rememberCoroutineScope()
    val canChange = access == WantlistAccess.CHANGE
    var formOpen by rememberSaveable { mutableStateOf(false) }
    var title by rememberSaveable { mutableStateOf("") }
    var issue by rememberSaveable { mutableStateOf("") }
    var publisher by rememberSaveable { mutableStateOf("") }
    var year by rememberSaveable { mutableStateOf("") }
    var notes by rememberSaveable { mutableStateOf("") }
    var busy by remember { mutableStateOf(false) }
    var query by rememberSaveable { mutableStateOf("") }
    var searching by remember { mutableStateOf(false) }
    var found by remember { mutableStateOf<List<com.comicgrader.app.collection.sync.CatalogIssue>?>(null) }
    var searchNote by remember { mutableStateOf<String?>(null) }
    // The outcome of the last add: a sentence, and whether it is a failure.
    var outcome by remember { mutableStateOf<Pair<String, Boolean>?>(null) }
    val yearValue = year.toIntOrNull()
    val yearOk = year.isEmpty() || (yearValue != null && yearValue in WantedComicLimits.YEARS)
    val addedFormat = remember { SimpleDateFormat("MMM d, yyyy", Locale.US) }

    fun search() {
        if (searching) return
        searching = true
        searchNote = null
        found = null
        scope.launch {
            when (val result = try { onSearch(query) } finally { searching = false }) {
                is com.comicgrader.app.collection.sync.CatalogSearch.Found -> {
                    found = result.issues
                    if (result.issues.isEmpty()) searchNote = "Nothing found. Try fewer words, or add it by hand."
                }
                is com.comicgrader.app.collection.sync.CatalogSearch.Failed -> searchNote = result.message
            }
        }
    }

    fun add(picked: WantedComicInput? = null) {
        if (busy) return
        busy = true
        outcome = null
        val input = picked ?: WantedComicInput(title.trim(), issue.trim(), publisher.trim(), yearValue, notes.trim())
        scope.launch {
            val result = try {
                onAdd(input)
            } finally {
                busy = false
            }
            outcome = result.message to (result is WantlistAddResult.NotAdded)
            if (result is WantlistAddResult.Added) {
                title = ""; issue = ""; publisher = ""; year = ""; notes = ""
                query = ""; found = null; searchNote = null
                formOpen = false
            }
        }
    }

    Box(modifier = modifier.fillMaxSize()) {
        Column(
            modifier = Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(bottom = 80.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Column(
                modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 12.dp),
                verticalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                Text(
                    text = "COLLECTION / WANTLIST",
                    color = Slab.colors.accent,
                    fontFamily = FontFamily.Monospace,
                    fontWeight = FontWeight.W500,
                    style = MaterialTheme.typography.labelMedium,
                )
                Text(text = "Wantlist", style = MaterialTheme.typography.headlineLarge)
                if (access != WantlistAccess.SYNC_OFF) {
                    Text(
                        text = if (items.isEmpty()) "No comics on your wantlist yet." else "${items.size} wanted",
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
                if (syncNote != null) {
                    Text(text = syncNote, style = MaterialTheme.typography.bodySmall, color = Slab.colors.textMuted)
                }
            }

            when (access) {
                WantlistAccess.SYNC_OFF -> Notice(
                    "Your wantlist is kept with your collection on the server. Collection sync is off for this account, " +
                        "so this phone has no copy of it. You can see and change it on the web.",
                )
                WantlistAccess.VIEW_ONLY -> Notice("This phone can show your wantlist but not change it. Add or remove comics on the web.")
                WantlistAccess.CHANGE -> Unit
            }

            if (canChange) {
                if (!formOpen) {
                    OutlinedButton(onClick = { formOpen = true; outcome = null }, modifier = Modifier.padding(horizontal = 16.dp)) {
                        Text("Add a comic", color = Slab.colors.accent)
                    }
                } else {
                    Column(
                        modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp),
                        verticalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        Text("Add a wanted comic", style = MaterialTheme.typography.titleMedium)
                        // Find it in the catalogue first, as on the web: the server then knows exactly which issue.
                        OutlinedTextField(
                            value = query,
                            onValueChange = { query = it.take(200) },
                            label = { Text("Search the catalogue") },
                            placeholder = { Text("Title #issue") },
                            singleLine = true,
                            modifier = Modifier.fillMaxWidth(),
                        )
                        Button(onClick = ::search, enabled = query.trim().length >= 2 && !searching && !busy) {
                            Text(if (searching) "Searching..." else "Search")
                        }
                        searchNote?.let { Text(it, style = MaterialTheme.typography.bodySmall, color = Slab.colors.textMuted) }
                        found?.forEach { match ->
                            Row(
                                modifier = Modifier.fillMaxWidth(),
                                verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.spacedBy(8.dp),
                            ) {
                                Column(modifier = Modifier.weight(1f)) {
                                    Text("${match.title} #${match.issueNumber}", style = MaterialTheme.typography.bodyLarge)
                                    Text(
                                        listOfNotNull(
                                            match.publisher.takeIf { it.isNotBlank() },
                                            match.publicationDate?.takeIf { it.isNotBlank() }
                                                ?: match.year?.let { "Series began $it" } ?: "Date unknown",
                                            match.variant?.takeIf { it.isNotBlank() },
                                        ).joinToString(" · "),
                                        style = MaterialTheme.typography.bodySmall,
                                        color = Slab.colors.textMuted,
                                    )
                                }
                                TextButton(
                                    onClick = { add(com.comicgrader.app.collection.sync.WantlistRepository.inputFor(match)) },
                                    enabled = !busy,
                                ) { Text("Want this") }
                            }
                        }
                        Text("Or add it by hand", style = MaterialTheme.typography.titleSmall)
                        Field("Title", title, WantedComicLimits.TITLE) { title = it }
                        Field("Issue", issue, WantedComicLimits.ISSUE) { issue = it }
                        Field("Publisher", publisher, WantedComicLimits.PUBLISHER) { publisher = it }
                        OutlinedTextField(
                            value = year,
                            onValueChange = { typed -> year = typed.filter(Char::isDigit).take(4) },
                            label = { Text("Year") },
                            singleLine = true,
                            isError = !yearOk,
                            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                            modifier = Modifier.fillMaxWidth(),
                        )
                        if (!yearOk) {
                            Text(
                                "Year must be between ${WantedComicLimits.YEARS.first} and ${WantedComicLimits.YEARS.last}",
                                color = Slab.colors.danger,
                                style = MaterialTheme.typography.bodySmall,
                            )
                        }
                        OutlinedTextField(
                            value = notes,
                            onValueChange = { notes = it.take(WantedComicLimits.NOTES) },
                            label = { Text("Notes") },
                            modifier = Modifier.fillMaxWidth(),
                        )
                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
                            Button(onClick = { add() }, enabled = title.isNotBlank() && yearOk && !busy) { Text("Add to wantlist") }
                            TextButton(onClick = { formOpen = false; outcome = null }, enabled = !busy) { Text("Cancel") }
                        }
                    }
                }
                outcome?.let { (message, failed) ->
                    Text(
                        text = message,
                        color = if (failed) Slab.colors.danger else MaterialTheme.colorScheme.onSurface,
                        style = MaterialTheme.typography.bodyMedium,
                        modifier = Modifier
                            .padding(horizontal = 16.dp)
                            .semantics { liveRegion = if (failed) LiveRegionMode.Assertive else LiveRegionMode.Polite },
                    )
                }
            }

            if (access != WantlistAccess.SYNC_OFF) {
                if (items.isEmpty()) {
                    EmptyState(
                        variant = EmptyStateVariant.WANTLIST,
                        title = if (canChange) "No wanted comics yet. Add one to start your list." else "No wanted comics yet.",
                        modifier = Modifier.fillMaxWidth(),
                    )
                } else {
                    items.forEach { item ->
                        WantedRow(
                            item = item,
                            added = item.acceptedAtEpochMs.takeIf { it > 0 }?.let { "Added ${addedFormat.format(Date(it))}" },
                            onHaveIt = if (canChange && onHaveIt != null) {
                                {
                                    onHaveIt(item.id)
                                    scope.showPlainSnackbar(snackbar, "${item.displayName} is in your collection now")
                                }
                            } else null,
                            onRemove = if (canChange) {
                                {
                                    onRemove(item.id)
                                    scope.showUndoSnackbar(snackbar, "${item.displayName} removed from your wantlist") { onUndoRemove(item.id) }
                                }
                            } else null,
                        )
                    }
                }
            }
        }
        SnackbarHost(hostState = snackbar, modifier = Modifier.align(Alignment.BottomCenter).padding(16.dp))
    }
}

@Composable
private fun Notice(text: String) {
    Text(
        text = text,
        style = MaterialTheme.typography.bodyMedium,
        modifier = Modifier
            .fillMaxWidth()
            .padding(horizontal = 16.dp)
            .clip(RoundedCornerShape(8.dp))
            .background(Slab.colors.infoSubtle)
            .padding(12.dp),
    )
}

@Composable
private fun Field(label: String, value: String, max: Int, onChange: (String) -> Unit) {
    OutlinedTextField(
        value = value,
        onValueChange = { onChange(it.take(max)) },
        label = { Text(label) },
        singleLine = true,
        modifier = Modifier.fillMaxWidth(),
    )
}

@Composable
private fun WantedRow(item: CollectionItem, added: String?, onHaveIt: (() -> Unit)?, onRemove: (() -> Unit)?) {
    Column(
        modifier = Modifier
            .fillMaxWidth()
            .padding(horizontal = 16.dp)
            .clip(RoundedCornerShape(10.dp))
            .background(Slab.colors.surface)
            .padding(horizontal = 12.dp, vertical = 10.dp),
        verticalArrangement = Arrangement.spacedBy(2.dp),
    ) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text(
                text = item.displayName,
                color = MaterialTheme.colorScheme.onSurface,
                style = MaterialTheme.typography.bodyLarge,
                fontWeight = FontWeight.W500,
                modifier = Modifier.weight(1f),
            )
            Text(
                text = "WANTED",
                color = Slab.colors.textMuted,
                fontFamily = FontFamily.Monospace,
                fontWeight = FontWeight.W500,
                style = MaterialTheme.typography.labelSmall,
            )
        }
        listOfNotNull(item.publisher?.takeIf { it.isNotBlank() }, item.year?.toString()).takeIf { it.isNotEmpty() }?.let {
            Text(it.joinToString(" · "), color = Slab.colors.textMuted, style = MaterialTheme.typography.bodySmall)
        }
        item.notes?.takeIf { it.isNotBlank() }?.let {
            Text(it, color = MaterialTheme.colorScheme.onSurfaceVariant, style = MaterialTheme.typography.bodySmall)
        }
        added?.let { Text(it, color = Slab.colors.textMuted, style = MaterialTheme.typography.bodySmall) }
        if (onHaveIt != null || onRemove != null) {
            Row {
                onHaveIt?.let { TextButton(onClick = it) { Text("I have it now", color = Slab.colors.accent) } }
                onRemove?.let { TextButton(onClick = it) { Text("Remove", color = Slab.colors.danger) } }
            }
        }
    }
}
