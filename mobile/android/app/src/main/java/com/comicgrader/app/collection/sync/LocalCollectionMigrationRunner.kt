package com.comicgrader.app.collection.sync

import com.comicgrader.app.collection.CollectionItem
import com.comicgrader.app.collection.CollectionStore
import com.comicgrader.app.network.comicGraderJson
import java.io.File
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive

sealed class MigrationOutcome {
    /** Nothing to move (nothing saved locally, or already done). */
    object NotNeeded : MigrationOutcome()

    data class Done(val matched: Int, val uploaded: Int, val review: List<LocalCollectionMigrator.Review>) : MigrationOutcome()

    /** Not finished and nothing wrong: offline, signed out, or the node was unreachable. It resumes on the next run. */
    data class Waiting(val reason: SyncFailure?) : MigrationOutcome()

    /** The node refused something, or the counts did not reconcile. The old collection and its backup are untouched. */
    data class Failed(val message: String) : MigrationOutcome()
}

/** One lookalike for the person to settle: the saved comic and the collection rows it looks like. */
data class ReviewEntry(val local: CollectionItem, val candidates: List<SyncedItem>)

/**
 * The one-time move of the phone's old local collection onto the synced one (plan section 6c). It backs the old file up first,
 * pulls the node's collection, matches each local record to a node row (by job id or capture id), uploads the rest once with a
 * deterministic id, carries each locally deleted comic's original delete date, and sends a title-only lookalike to a review
 * list instead of merging it. It is safe to run again at any point: ids are deterministic, a comic already in the cache is not
 * queued twice, and a finished migration never runs again. The old collection is never removed here.
 */
class LocalCollectionMigrationRunner(
    private val local: CollectionStore,
    private val localFile: File?,
    private val db: SyncedCollectionDb,
    private val writer: CollectionWriter,
) {
    suspend fun run(pull: suspend () -> SyncResult, flush: suspend () -> FlushResult): MigrationOutcome {
        if (db.migrationState() == "done") return MigrationOutcome.NotNeeded
        val everything = local.items() + local.deleted()
        if (everything.isEmpty()) {
            db.setMigrationState("done")
            return MigrationOutcome.NotNeeded
        }
        if (!backUp()) return MigrationOutcome.Failed("Could not back up your saved comics, so nothing was moved")

        (pull() as? SyncResult.Failed)?.let { return MigrationOutcome.Waiting(it.reason) }
        db.setMigrationState("running")

        val servers = db.items(SyncedSort.NEWEST) + db.deleted()
        val plan = LocalCollectionMigrator.plan(everything, servers)

        // Comics the user had deleted on the phone keep their original delete date on the node.
        for ((serverId, deletedAt) in plan.deleteDates) {
            val row = db.get(serverId) ?: continue
            if (!row.isDeleted) writer.delete(listOf(serverId), deletedAtEpochMs = deletedAt)
        }
        // Everything else is uploaded once; a comic already in the cache (an interrupted earlier run) is not queued again.
        for (u in plan.upload) writer.create(u.serverId, u.item.toCreateFields())

        when (val sent = flush()) {
            is FlushResult.Failed -> return MigrationOutcome.Waiting(sent.reason)
            is FlushResult.Done -> Unit
        }
        if (writer.pendingCount() > 0) return MigrationOutcome.Waiting(null)

        // Reconcile: every upload is on the node and every matched deleted comic is deleted there.
        val missing = plan.upload.count { db.get(it.serverId) == null }
        val undeleted = plan.deleteDates.keys.count { db.get(it)?.isDeleted == false }
        if (missing > 0 || undeleted > 0) {
            db.setMigrationState("failed")
            return MigrationOutcome.Failed("The node did not accept ${missing + undeleted} of your saved comics. Your old collection and its backup are untouched")
        }
        db.setMigrationReviewJson(encodeReview(plan.review))
        db.setMigrationState("done")
        return MigrationOutcome.Done(matched = plan.matched.size, uploaded = plan.upload.size, review = plan.review)
    }

    /** Title-only lookalikes that were not merged and not uploaded, for the person to look at. */
    fun reviewList(): List<LocalCollectionMigrator.Review> = db.migrationReviewJson()?.let(::decodeReview).orEmpty()

    fun reviewCount(): Int = reviewList().size

    /** Each lookalike with the saved comic and the collection rows it resembles (rows that are gone are left out). */
    fun reviewEntries(): List<ReviewEntry> = reviewList().mapNotNull { review ->
        val saved = savedComic(review.localId) ?: return@mapNotNull null
        ReviewEntry(saved, review.candidateServerIds.mapNotNull { db.get(it) })
    }

    /**
     * "Same comic": the saved comic is [serverId]. Nothing is uploaded. If it had been deleted on the phone, the collection's
     * copy is deleted too, with the original date.
     */
    fun resolveSame(localId: String, serverId: String) {
        if (reviewList().none { it.localId == localId }) return
        val saved = savedComic(localId) ?: return
        val deletedAt = saved.deletedAtEpochMs
        if (deletedAt != null) {
            val row = db.get(serverId)
            if (row != null && !row.isDeleted) writer.delete(listOf(serverId), deletedAtEpochMs = deletedAt)
        }
        settle(localId)
    }

    /** "Separate copy": upload the saved comic as its own comic (once, under its deterministic id). */
    fun resolveSeparate(localId: String) {
        if (reviewList().none { it.localId == localId }) return
        val saved = savedComic(localId) ?: return
        writer.create(LocalCollectionMigrator.uploadId(saved), saved.toCreateFields())
        settle(localId)
    }

    private fun settle(localId: String) {
        db.setMigrationReviewJson(encodeReview(reviewList().filterNot { it.localId == localId }))
    }

    private fun savedComic(localId: String): CollectionItem? = (local.items() + local.deleted()).firstOrNull { it.id == localId }

    /** Copies the old file once, byte for byte; an existing backup is never overwritten. */
    private fun backUp(): Boolean {
        val source = localFile ?: return true
        if (!source.exists()) return true
        val backup = File(source.path + ".pre_sync")
        if (backup.exists()) return true
        return runCatching { source.copyTo(backup, overwrite = false) }.isSuccess
    }

    private fun encodeReview(review: List<LocalCollectionMigrator.Review>): String =
        JsonArray(review.map { JsonObject(mapOf("local" to JsonPrimitive(it.localId), "candidates" to JsonArray(it.candidateServerIds.map(::JsonPrimitive)))) }).toString()

    private fun decodeReview(text: String): List<LocalCollectionMigrator.Review> =
        runCatching {
            comicGraderJson.parseToJsonElement(text).jsonArray.map {
                val o = it.jsonObject
                LocalCollectionMigrator.Review(o["local"]!!.jsonPrimitive.content, o["candidates"]!!.jsonArray.map { c -> c.jsonPrimitive.content })
            }
        }.getOrDefault(emptyList())
}

/** How the old local record maps to the node's create op. The provenance wording decides the grade source; unknown wording sends no grade. */
internal fun CollectionItem.toCreateFields(): CreateFields {
    val grade = gradeStr.toDoubleOrNull()?.takeIf { it in 0.0..10.0 }
    val source = when (provenanceDisplay) {
        "Certified" -> "certified"
        "Graded, user-adjusted" -> "manual"
        "Graded" -> "ai_premium"
        else -> null
    }
    return CreateFields(
        title = title?.takeIf { it.isNotBlank() } ?: comicId,
        issueNumber = issueNumber?.takeIf { it.isNotBlank() },
        publisher = publisher?.takeIf { it.isNotBlank() },
        year = year,
        state = "owned",
        grade = grade?.takeIf { source != null },
        gradeSource = source?.takeIf { grade != null },
        comicId = comicId,
        createdAtEpochMs = acceptedAtEpochMs,
        deletedAtEpochMs = deletedAtEpochMs,
    )
}
