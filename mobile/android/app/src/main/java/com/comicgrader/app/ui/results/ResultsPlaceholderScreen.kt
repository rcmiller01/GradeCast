package com.comicgrader.app.ui.results

import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import com.comicgrader.app.collection.CollectionStore
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonPrimitive

/**
 * Terminal routing target of a completed grading job (ticket 08). Since
 * ticket 09 this renders the real Audit screen when the served job result is
 * present; without a result (or with an unparseable one) it degrades to the
 * job-landing placeholder rather than inventing any grade content.
 *
 * WO-D finding 7: this composable no longer creates a disposable in-memory
 * CollectionStore. The application-scoped, file-backed store is created once
 * at activity level and passed down; a null store disables Accept rather than
 * silently dropping records.
 */
@Composable
fun ResultsPlaceholderScreen(
    jobId: String,
    result: JsonObject? = null,
    collection: CollectionStore?,
    modifier: Modifier = Modifier,
) {
    val audit = AuditResult.fromJson(result)
    if (audit == null) {
        androidx.compose.foundation.layout.Column(modifier = modifier) {
            androidx.compose.material3.Text("Results")
            androidx.compose.material3.Text("job: $jobId")
        }
    } else {
        AuditScreen(
            result = audit,
            jobId = jobId,
            collection = collection,
            comicId = result?.obj("metadata")?.str("comic_id")
                ?: result?.str("comic_id")
                ?: "",
            modifier = modifier,
        )
    }
}

/** Read helpers local to this file's payload access. */
private fun JsonObject.obj(key: String): JsonObject? = this[key] as? JsonObject

private fun JsonObject.str(key: String): String? =
    runCatching { this[key]?.jsonPrimitive?.content }.getOrNull()
