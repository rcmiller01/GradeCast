package com.comicgrader.app.ui.collection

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
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.LocalContentColor
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.runtime.getValue
import androidx.compose.runtime.setValue
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.comicgrader.app.collection.CollectionItem
import com.comicgrader.app.collection.RecentlyDeletedRules
import com.comicgrader.app.collection.displayName
import com.comicgrader.app.ui.components.GradeBadge
import com.comicgrader.app.ui.components.GradeBadgeSize
import com.comicgrader.app.ui.components.GradeSource
import com.comicgrader.app.ui.theme.Slab
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/**
 * The book page: one comic from the Collection (opened from a Collection card or a Dashboard row).
 *
 * Everything shown is what this device recorded when the grade was accepted. Nothing is recomputed:
 * the grade, its provenance wording and the total deduction are the served values, verbatim.
 * Deleting here is the same recoverable delete as everywhere: the page then says so and offers Undo.
 */
@Composable
fun CollectionDetailScreen(
    item: CollectionItem,
    onBack: () -> Unit,
    onDelete: () -> Unit,
    onUndoDelete: () -> Unit,
    modifier: Modifier = Modifier,
    /** True while the collection comes from the node and this build cannot yet change it. */
    readOnly: Boolean = false,
    /** Saves the user's own details (notes, price paid, location). Null hides the Edit button. */
    onEdit: ((com.comicgrader.app.collection.sync.EditFields) -> Unit)? = null,
    /** PriceCharting's value for comics from the node, by their collection id. Null shows no market value card. */
    marketValues: com.comicgrader.app.collection.sync.MarketValueRepository? = null,
) {
    var editing by androidx.compose.runtime.remember { androidx.compose.runtime.mutableStateOf(false) }
    val colors = Slab.colors
    val glyphColor = LocalContentColor.current
    val deleted = item.deletedAtEpochMs != null
    Column(modifier = modifier.fillMaxSize().verticalScroll(rememberScrollState())) {
        Row(
            modifier = Modifier.fillMaxWidth().padding(horizontal = 4.dp, vertical = 8.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            TextButton(onClick = onBack, modifier = Modifier.semantics { contentDescription = "Back" }) {
                Text("←", color = glyphColor)
            }
            Text(
                text = item.displayName,
                style = MaterialTheme.typography.titleLarge,
                modifier = Modifier.weight(1f),
            )
        }

        if (deleted && !readOnly) {
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(horizontal = 16.dp)
                    .clip(RoundedCornerShape(8.dp))
                    .background(colors.infoSubtle)
                    .padding(start = 12.dp, top = 4.dp, bottom = 4.dp, end = 4.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(
                    text = "Deleted. It stays in Recently deleted for ${RecentlyDeletedRules.RETENTION_DAYS} days.",
                    style = MaterialTheme.typography.bodyMedium,
                    modifier = Modifier.weight(1f),
                )
                TextButton(onClick = onUndoDelete) { Text("Undo", color = colors.accent) }
            }
        }

        Column(
            modifier = Modifier.fillMaxWidth().padding(16.dp),
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            GradeBadge(grade = item.gradeStr.toDoubleOrNull(), source = GradeSource.HUMAN, size = GradeBadgeSize.HERO)
            Text(
                text = item.provenanceDisplay,
                style = MaterialTheme.typography.bodyMedium,
                color = colors.textSecondary,
            )
        }

        Column(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = 16.dp)
                .clip(RoundedCornerShape(12.dp))
                .background(colors.surface)
                .padding(horizontal = 16.dp),
        ) {
            val rows = listOfNotNull(
                item.publisher?.let { "Publisher" to it },
                item.year?.let { "Year" to it.toString() },
                item.primaryCharacter?.takeIf { it.isNotBlank() }?.let { "Character" to it },
                item.location?.takeIf { it.isNotBlank() }?.let { "Location" to it },
                item.purchasePrice?.let { "Price paid" to formatDollars(it) },
                item.notes?.takeIf { it.isNotBlank() }?.let { "Notes" to it },
                // The PriceCharting card below shows the value (15 Nov); the old row only said "No value yet" beside it.
                if (item.fromServer && marketValues == null) "Value" to valueWording(item) else null,
                if (item.fromServer) null else "Total deduction" to "%.2f".format(item.totalDeduction),
                "Added" to SimpleDateFormat("MMM d, yyyy", Locale.US).format(Date(item.acceptedAtEpochMs)),
                "Comic ID" to item.comicId,
            )
            rows.forEachIndexed { index, (label, value) ->
                if (index > 0) HorizontalDivider(color = colors.borderSubtle)
                Row(
                    modifier = Modifier.fillMaxWidth().padding(vertical = 12.dp),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.Top,
                ) {
                    Text(label, color = colors.textMuted, style = MaterialTheme.typography.bodyMedium)
                    Text(
                        text = value,
                        style = MaterialTheme.typography.bodyMedium.copy(
                            fontFamily = if (label == "Total deduction" || label == "Comic ID") FontFamily.Monospace else null,
                            fontWeight = FontWeight.W500,
                        ),
                        modifier = Modifier.padding(start = 16.dp).weight(1f, fill = false),
                    )
                }
            }
        }

        if (!deleted && item.fromServer && marketValues != null) {
            MarketValueCard(itemId = item.id, repository = marketValues, modifier = Modifier.padding(top = 16.dp))
        }

        if (!deleted && onEdit != null) {
            TextButton(onClick = { editing = true }, modifier = Modifier.padding(horizontal = 8.dp)) {
                Text("Edit", color = colors.accent)
            }
        }
        if (!deleted && !readOnly) {
            TextButton(onClick = onDelete, modifier = Modifier.padding(horizontal = 8.dp, vertical = 8.dp)) {
                Text("Delete", color = colors.danger)
            }
        }
    }
    if (editing && onEdit != null) {
        EditDetailsDialog(item = item, onDismiss = { editing = false }, onSave = { fields -> editing = false; onEdit(fields) })
    }
}

/** Notes, price paid and location. Save reports only what changed; nothing changed sends nothing. */
@Composable
private fun EditDetailsDialog(
    item: CollectionItem,
    onDismiss: () -> Unit,
    onSave: (com.comicgrader.app.collection.sync.EditFields) -> Unit,
) {
    var notes by androidx.compose.runtime.remember { androidx.compose.runtime.mutableStateOf(item.notes.orEmpty()) }
    var price by androidx.compose.runtime.remember {
        androidx.compose.runtime.mutableStateOf(item.purchasePrice?.let { "%.2f".format(java.util.Locale.US, it) }.orEmpty())
    }
    var location by androidx.compose.runtime.remember { androidx.compose.runtime.mutableStateOf(item.location.orEmpty()) }
    var priceError by androidx.compose.runtime.remember { androidx.compose.runtime.mutableStateOf(false) }
    androidx.compose.material3.AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("Edit details") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                androidx.compose.material3.OutlinedTextField(
                    value = notes, onValueChange = { notes = it }, label = { Text("Notes") },
                    modifier = Modifier.fillMaxWidth().testTag("edit-notes"),
                )
                androidx.compose.material3.OutlinedTextField(
                    value = price, onValueChange = { price = it; priceError = false }, label = { Text("Price paid") },
                    isError = priceError, singleLine = true,
                    supportingText = if (priceError) ({ Text("Enter a price like 12.50") }) else null,
                    modifier = Modifier.fillMaxWidth().testTag("edit-price"),
                )
                androidx.compose.material3.OutlinedTextField(
                    value = location, onValueChange = { location = it }, label = { Text("Location") }, singleLine = true,
                    modifier = Modifier.fillMaxWidth().testTag("edit-location"),
                )
            }
        },
        confirmButton = {
            TextButton(onClick = {
                val parsed = price.trim().takeIf { it.isNotEmpty() }?.let { text -> text.toDoubleOrNull()?.takeIf { it >= 0 } ?: Double.NaN }
                if (parsed != null && parsed.isNaN()) {
                    priceError = true
                    return@TextButton
                }
                val fields = com.comicgrader.app.collection.sync.EditFields(
                    notes = notes.takeIf { it != item.notes.orEmpty() },
                    purchasePrice = parsed?.takeIf { it != item.purchasePrice },
                    location = location.takeIf { it != item.location.orEmpty() },
                )
                if (fields == com.comicgrader.app.collection.sync.EditFields()) onDismiss() else onSave(fields)
            }) { Text("Save", color = Slab.colors.accent) }
        },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } },
    )
}

/** "$120.00 as of Oct 1, 2026", or "No value yet". The date is always shown with the value. */
private fun valueWording(item: CollectionItem): String {
    val value = item.fmvValue ?: return "No value yet"
    val money = formatDollars(value)
    val at = item.fmvUpdated?.let {
        runCatching {
            java.time.OffsetDateTime.parse(it).format(java.time.format.DateTimeFormatter.ofPattern("MMM d, yyyy", Locale.US))
        }.getOrNull()
    }
    return if (at == null) money else "$money as of $at"
}
