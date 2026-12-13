package com.comicgrader.app.ui.results

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.unit.dp
import com.comicgrader.app.results.CaptureResult
import com.comicgrader.app.results.HistoryItem
import com.comicgrader.app.results.ModelCost
import com.comicgrader.app.results.ResultCounts
import com.comicgrader.app.results.ResultDefect
import com.comicgrader.app.results.ResultState
import com.comicgrader.app.ui.components.GradeBadge
import com.comicgrader.app.ui.components.GradeBadgeSize
import com.comicgrader.app.ui.components.GradeSource
import com.comicgrader.app.ui.theme.Slab
import java.time.Instant
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.util.Locale

/** Web pages the phone links to (decision 10, Robert, 12 Nov): paths under the web app's address. */
object WebPages {
    fun audit(submissionId: String) = "audit-queue/$submissionId"
    fun result(submissionId: String) = "results/$submissionId"
    const val SETTINGS = "settings"
    const val AUDIT_QUEUE = "audit-queue"
}

private val VIEWS = listOf(
    "front_flat" to "Front cover", "back_flat" to "Back cover", "front_angled" to "Front cover, angled",
    "back_angled" to "Back cover, angled", "centerfold" to "Centerfold",
)
private val REASONS = mapOf(
    "nothing_there" to "nothing there", "artwork" to "artwork", "wrong_type" to "wrong type",
    "wrong_extent" to "wrong place or size", "photo_artifact" to "glare or photo artifact",
    "rejected_duplicate" to "duplicate", "other" to "other",
)

internal fun changes(counts: ResultCounts): String {
    val parts = listOfNotNull(
        counts.rejected.takeIf { it > 0 }?.let { "$it rejected" },
        counts.added.takeIf { it > 0 }?.let { "$it added" },
        counts.severityChanged.takeIf { it > 0 }?.let { "$it severity changed" },
        counts.typeChanged.takeIf { it > 0 }?.let { "$it type changed" },
        counts.noted.takeIf { it > 0 }?.let { "$it noted" },
    )
    return if (parts.isEmpty()) "You kept every finding as the AI proposed it." else parts.joinToString(" · ")
}

internal fun detail(row: ResultDefect): String {
    if (row.status == "rejected") return "Rejected: ${REASONS[row.rejectedBecause] ?: "no reason recorded"}"
    if (row.status == "noted") return "Your note, not graded" + (row.note?.let { ": $it" } ?: "")
    val many = row.count?.takeIf { it > 1 }?.let { " · $it in this box" } ?: ""
    if (row.status == "added") return "Added by you · ${row.state ?: row.severity ?: "no severity"}$many"
    val was = listOfNotNull(row.aiSeverity, row.aiType).joinToString(", ")
    return "${row.state ?: row.severity ?: "No severity"}$many" + if (was.isNotEmpty()) " (AI: $was)" else ""
}

internal fun usd(value: Double): String =
    if (value > 0 && value < 0.005) "less than $0.01" else "$" + String.format(Locale.US, "%.2f", value)

private fun plural(count: Int, one: String, many: String) = "$count ${if (count == 1) one else many}"

/**
 * One comic's result (alpha plan M4.2 and M4.7), as the web's result page shows it. The server decides
 * where the comic is; a grade shows only once the owner's audit is locked (decisions 14 and 16). The audit,
 * the model key and problem reports are on the web: [onOpenWeb] gets a path under the web app's address.
 */
@Composable
fun ResultScreen(
    result: CaptureResult?,
    error: String?,
    onOpenWeb: (path: String) -> Unit,
    onRetry: () -> Unit,
    onBack: () -> Unit,
) {
    Column(
        modifier = Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        TextButton(onClick = onBack) { Text("Back") }
        when {
            error != null -> {
                Text(error)
                Button(onClick = onRetry) { Text("Try again") }
            }
            result == null -> Text("Loading your result...", color = Slab.colors.textMuted)
            else -> ResultBody(result, onOpenWeb)
        }
    }
}

@Composable
private fun ColumnScope.ResultBody(result: CaptureResult, onOpenWeb: (String) -> Unit) {
    val id = result.submissionId
    val name = result.name
    @Composable
    fun named() = name?.let { Text(it, style = MaterialTheme.typography.titleMedium) }

    when {
        result.state == ResultState.READY -> {
            Text("YOUR RESULT", color = Slab.colors.accent, fontFamily = FontFamily.Monospace, style = MaterialTheme.typography.labelMedium)
            Text(name ?: "Your comic", style = MaterialTheme.typography.headlineSmall)
            Row(horizontalArrangement = Arrangement.spacedBy(16.dp), verticalAlignment = Alignment.CenterVertically) {
                // The locked grade comes from the AI's findings as the owner audited them (G12: the AI badge).
                GradeBadge(grade = result.grade?.toDoubleOrNull(), size = GradeBadgeSize.HERO, source = GradeSource.AI)
                Column {
                    Text("Your grade, locked after your audit", style = MaterialTheme.typography.titleSmall)
                    result.counts?.let { Text(changes(it), style = MaterialTheme.typography.bodyMedium) }
                }
            }
            Text("What your audit found", style = MaterialTheme.typography.titleMedium)
            if (result.defects.isEmpty()) Text("Your audit kept no findings and rejected none.")
            VIEWS.filter { (view, _) -> result.defects.any { it.view == view } }.forEach { (view, label) ->
                Panel {
                    Text(label, style = MaterialTheme.typography.titleSmall)
                    result.defects.filter { it.view == view }.forEach { row ->
                        Column {
                            Text(row.label, style = MaterialTheme.typography.bodyLarge)
                            Text(detail(row), style = MaterialTheme.typography.bodySmall, color = Slab.colors.textMuted)
                        }
                    }
                }
            }
            Panel {
                Text("Check by eye", style = MaterialTheme.typography.titleSmall)
                Text("These can be easy to miss, even when the app suggests some.", style = MaterialTheme.typography.bodySmall)
                result.checkByEye.forEach { Text("· $it") }
            }
            Panel {
                Text("Not checked: ${result.notChecked.joinToString(", ")}.")
                result.disclaimer?.let { Text(it) }
            }
            result.cost?.let { Cost(it) }
            OutlinedButton(onClick = { onOpenWeb(WebPages.audit(id)) }, modifier = Modifier.fillMaxWidth()) {
                Text("See your audit on the web")
            }
        }
        result.state == ResultState.NEEDS_LOCK -> {
            Text("Working out your grade", style = MaterialTheme.typography.headlineSmall)
            named()
            Text("Your audit is complete. Your grade is being worked out from what you kept and added.")
            result.cost?.let { Cost(it) }
        }
        result.state == ResultState.NEEDS_AUDIT -> {
            Text("Your audit comes first", style = MaterialTheme.typography.headlineSmall)
            named()
            Text(
                "The app has finished looking at your photos. The grade comes from your own audit of what it " +
                    "found, so there is no grade to show yet. The audit is done on the web, where there is room for it.",
            )
            if (result.reviewed != null && result.total != null) {
                Text("${result.reviewed} of ${result.total} findings checked so far.")
            }
            Button(onClick = { onOpenWeb(WebPages.audit(id)) }, modifier = Modifier.fillMaxWidth()) {
                Text("Continue your audit on the web")
            }
            result.cost?.let { Cost(it) }
        }
        result.state == ResultState.PROCESSING -> {
            Text("Your comic is being assessed", style = MaterialTheme.typography.headlineSmall)
            Text(
                if (result.emailWhenReady) {
                    "This screen checks again by itself. You can also leave it: we will email you when your comic is " +
                        "ready to check, and your audit will be waiting."
                } else {
                    "This screen checks again by itself. You can leave it and come back; your audit will be waiting."
                },
            )
        }
        result.state == ResultState.FAILED && result.paused -> {
            Text("This comic is paused", style = MaterialTheme.typography.headlineSmall)
            named()
            result.failure?.message?.takeIf { it.isNotBlank() }?.let { Text(it) }
            Text("Resuming grades the comic again from the start, so model calls already made for it are paid for again.")
            Button(onClick = { onOpenWeb(WebPages.SETTINGS) }, modifier = Modifier.fillMaxWidth()) {
                Text("Set up your key on the web")
            }
            OutlinedButton(onClick = { onOpenWeb(WebPages.AUDIT_QUEUE) }, modifier = Modifier.fillMaxWidth()) {
                Text("Resume it on the web")
            }
        }
        result.state == ResultState.FAILED -> {
            Text("This comic could not be assessed", style = MaterialTheme.typography.headlineSmall)
            named()
            Text(result.failure?.message?.takeIf { it.isNotBlank() }
                ?: "Something went wrong while your photos were being assessed. Your originals are saved.")
            OutlinedButton(onClick = { onOpenWeb(WebPages.AUDIT_QUEUE) }, modifier = Modifier.fillMaxWidth()) {
                Text("See what to do on the web")
            }
        }
        result.state == ResultState.UPLOADING -> {
            Text("This comic is not fully uploaded", style = MaterialTheme.typography.headlineSmall)
            Text("Some photos are still missing, so nothing has been assessed yet.")
        }
        else -> Text("This comic is in a state this version of the app does not know. Open it on the web.")
    }
    // On every result, wherever the comic is: a stuck or failed comic is the likeliest to report (M2.11).
    TextButton(onClick = { onOpenWeb(WebPages.result(id)) }) { Text("Report a problem on the web") }
}

/** What the comic's model calls cost (alpha plan M2.10): a figure only on the owner's own key. */
@Composable
private fun Cost(cost: ModelCost) {
    val own = cost.paidBy == "you"
    val calls = plural(cost.calls, "model call", "model calls")
    val figure = own && (cost.costUsd ?: 0.0) > 0
    Panel {
        Text("What this comic cost", style = MaterialTheme.typography.titleSmall)
        when {
            !own -> Text("This comic was graded on GradeCast's key, at no cost to you, across $calls.")
            figure -> {
                val atLeast = if (cost.costComplete == false) "at least " else ""
                Text("This comic cost $atLeast${usd(cost.costUsd ?: 0.0)} on your own model key, paid to OpenRouter, across $calls.")
                if (cost.costComplete == false) {
                    Text(
                        "OpenRouter did not report the cost of every call, so the true figure may be higher. Your " +
                            "OpenRouter activity page has the full amount.",
                        style = MaterialTheme.typography.bodySmall,
                    )
                }
            }
            else -> Text(
                "This comic was graded on your own model key, across $calls. OpenRouter did not report what they " +
                    "cost; your OpenRouter activity page has the amount.",
            )
        }
        if (cost.models.isNotEmpty()) {
            Text("GradeCast chooses the models. These ran for this comic:", style = MaterialTheme.typography.bodySmall)
            cost.models.forEach { use ->
                val providers = if (use.providers.isNotEmpty()) " (${use.providers.joinToString(", ")})" else ""
                val money = if (own && (use.costUsd ?: 0.0) > 0) " · ${usd(use.costUsd ?: 0.0)}" else ""
                Text("${use.model}$providers · ${plural(use.calls, "call", "calls")}$money",
                    style = MaterialTheme.typography.bodySmall, fontFamily = FontFamily.Monospace)
            }
        }
    }
}

@Composable
private fun Panel(content: @Composable ColumnScope.() -> Unit) {
    Column(
        modifier = Modifier.fillMaxWidth().clip(RoundedCornerShape(12.dp)).background(Slab.colors.surface).padding(12.dp),
        verticalArrangement = Arrangement.spacedBy(6.dp),
        content = content,
    )
}

private val DAY = DateTimeFormatter.ofPattern("d MMM yyyy", Locale.UK)

internal fun day(createdAt: String?): String? = createdAt?.let {
    runCatching { DAY.format(Instant.parse(it).atZone(ZoneId.systemDefault())) }.getOrNull()
}

/** Where a comic in History is, in words; a locked grade is shown beside it as a badge instead. */
internal fun where(item: HistoryItem): String = when (item.stateCode) {
    "completed" -> if (item.grade != null) "Graded after your audit" else "Audit complete"
    "in_review" -> "Audit in progress: ${item.reviewed} of ${item.total} checked"
    "ready" -> "Waiting for your audit"
    "processing" -> "Being assessed"
    "needs_attention" -> item.failure?.message?.takeIf { it.isNotBlank() } ?: "Needs attention"
    "uploading" -> "Not fully uploaded"
    else -> "Open it to see where it is"
}

/**
 * History (alpha plan M4.2, gap G2): every comic of the account, from this phone or the web, newest first.
 * Each row opens its result.
 */
@Composable
fun PastResultsScreen(
    items: List<HistoryItem>,
    hasMore: Boolean,
    loading: Boolean,
    error: String?,
    onOpen: (submissionId: String) -> Unit,
    onMore: () -> Unit,
    onRetry: () -> Unit,
) {
    Column(
        modifier = Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Text("History", style = MaterialTheme.typography.headlineMedium)
        Text("Every comic you capture here or upload on the web, newest first.",
            style = MaterialTheme.typography.bodySmall, color = Slab.colors.textMuted)
        if (items.isEmpty() && !loading && error == null) Text("No comics yet.")
        items.forEach { item ->
            Row(
                modifier = Modifier.fillMaxWidth().clip(RoundedCornerShape(10.dp)).background(Slab.colors.surface)
                    .clickable { onOpen(item.submissionId) }.padding(12.dp),
                horizontalArrangement = Arrangement.spacedBy(12.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Column(modifier = Modifier.weight(1f)) {
                    Text(item.title?.takeIf { it.isNotBlank() } ?: "Unidentified comic", style = MaterialTheme.typography.titleMedium)
                    Text(where(item), style = MaterialTheme.typography.bodySmall)
                    day(item.createdAt)?.let { Text(it, style = MaterialTheme.typography.bodySmall, color = Slab.colors.textMuted) }
                }
                item.grade?.toDoubleOrNull()?.let { GradeBadge(grade = it, size = GradeBadgeSize.SMALL, source = GradeSource.AI) }
            }
        }
        if (loading) Text("Loading...", color = Slab.colors.textMuted)
        error?.let {
            Text(it)
            Button(onClick = onRetry) { Text("Try again") }
        }
        if (hasMore && !loading) OutlinedButton(onClick = onMore, modifier = Modifier.fillMaxWidth()) { Text("Show older comics") }
    }
}
