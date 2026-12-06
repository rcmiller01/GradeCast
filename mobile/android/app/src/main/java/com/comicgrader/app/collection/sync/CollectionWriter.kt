package com.comicgrader.app.collection.sync

import com.comicgrader.app.network.comicGraderJson
import java.time.Instant
import java.util.UUID
import kotlinx.coroutines.CancellationException
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive

/**
 * Changes made on the phone (docs/PLAN_20261009_one_collection_android_sync.md, phase 3). Each change is applied to
 * the cache at once and queued in the outbox in the same transaction, so the screens answer instantly and offline.
 * [flush] sends the queue to the node in order; the node is the judge: it may confirm, say a newer edit made elsewhere
 * won, or refuse, and a refused change is undone here and explained. Every op carries a fixed op id, so a retry
 * after a timeout is recognised by the node and never applied twice.
 */
class CollectionWriter(
    private val db: SyncedCollectionDb,
    private val api: CollectionOpsApi,
    private val clock: () -> Long = System::currentTimeMillis,
    private val newOpId: () -> String = { UUID.randomUUID().toString() },
    /** A change still waiting after this long is dropped (and undone) rather than sent: the user may have forgotten it. */
    private val staleAfterMs: Long = DEFAULT_STALE_AFTER_MS,
) {
    fun pending(): List<PendingOp> = db.pending()

    fun pendingCount(): Int = db.pendingCount()

    // ------------------------------------------------------------------------------------- local changes

    /**
     * Moves each live comic to Recently deleted. Comics that are missing or already deleted queue nothing.
     * [deletedAtEpochMs] keeps the time the user really deleted it (the move from the old local list), so its 30 days do not restart.
     */
    fun delete(ids: List<String>, deletedAtEpochMs: Long? = null) {
        for (id in ids.distinct()) {
            val item = db.get(id) ?: continue
            if (item.isDeleted) continue
            val fields = deletedAtEpochMs?.let { JsonObject(mapOf("deleted_at" to JsonPrimitive(Instant.ofEpochMilli(it).toString()))) }
            queue("delete", itemId = id, fields = fields, before = JsonObject(mapOf("deleted_at" to JsonNull)))
        }
    }

    /**
     * Adds a comic saved on the phone before sync existed, under an id the phone chose so a repeated upload cannot make a
     * second copy. Returns false (queues nothing) if that id is already here.
     */
    fun create(id: String, fields: CreateFields): Boolean {
        if (db.get(id) != null) return false
        val json = LinkedHashMap<String, JsonElement>()
        json["title"] = JsonPrimitive(fields.title)
        fields.issueNumber?.let { json["issue_number"] = JsonPrimitive(it) }
        fields.publisher?.let { json["publisher"] = JsonPrimitive(it) }
        fields.year?.let { json["year"] = JsonPrimitive(it) }
        json["state"] = JsonPrimitive(fields.state)
        if (fields.grade != null && fields.gradeSource != null) {
            json["grade"] = JsonPrimitive(fields.grade)
            json["grade_source"] = JsonPrimitive(fields.gradeSource)
        }
        fields.comicId?.let { json["comic_id"] = JsonPrimitive(it) }
        fields.createdAtEpochMs?.let { json["created_at"] = JsonPrimitive(Instant.ofEpochMilli(it).toString()) }
        fields.deletedAtEpochMs?.let { json["deleted_at"] = JsonPrimitive(Instant.ofEpochMilli(it).toString()) }
        queue("create", itemId = id, fields = JsonObject(json))
        return true
    }

    /** Brings deleted comics back. Live or missing ones queue nothing. */
    fun restore(ids: List<String>) {
        for (id in ids.distinct()) {
            val item = db.get(id) ?: continue
            val deletedAt = item.deletedAt ?: continue
            queue("restore", itemId = id, before = JsonObject(mapOf("deleted_at" to JsonPrimitive(deletedAt))))
        }
    }

    /** Delete forever, for comics already in Recently deleted. One op for the whole set. */
    fun purge(ids: List<String>) {
        val targets = ids.distinct().mapNotNull { db.get(it) }.filter { it.isDeleted }
        if (targets.isEmpty()) return
        queue("purge", ids = targets.map { it.id }, before = snapshot(targets))
    }

    /** Empties Recently deleted. */
    fun empty() {
        val targets = db.deleted()
        if (targets.isEmpty()) return
        queue("empty", before = snapshot(targets))
    }

    /**
     * Changes the user's own fields on one comic. Returns false when nothing was queued: the comic is missing or in
     * Recently deleted (restore it first), or the values equal what is already there.
     */
    fun edit(id: String, fields: EditFields): Boolean {
        val item = db.get(id) ?: return false
        if (item.isDeleted) return false
        val changes = LinkedHashMap<String, JsonElement>()
        val before = LinkedHashMap<String, JsonElement>()
        fun note(name: String, new: JsonElement, old: JsonElement) {
            if (new != old) {
                changes[name] = new
                before[name] = old
            }
        }
        fields.notes?.let { note("notes", it.blankToNull(), item.notes.toJson()) }
        fields.location?.let { note("location", it.blankToNull(), item.location.toJson()) }
        fields.purchasePrice?.let { note("purchase_price", JsonPrimitive(it), item.purchasePrice?.let(::JsonPrimitive) ?: JsonNull) }
        fields.state?.let { note("state", JsonPrimitive(it), JsonPrimitive(item.state)) }
        fields.tags?.let { note("tags", JsonArray(it.map(::JsonPrimitive)), JsonArray(item.tags.map(::JsonPrimitive))) }
        if (changes.isEmpty()) return false
        queue("edit", itemId = id, fields = JsonObject(changes), before = JsonObject(before))
        return true
    }

    private fun queue(
        type: String,
        itemId: String? = null,
        ids: List<String> = emptyList(),
        fields: JsonObject? = null,
        before: JsonElement? = null,
    ) {
        val now = clock()
        val op = PendingOp(
            seq = 0, opId = newOpId(), type = type, itemId = itemId, ids = ids, fields = fields,
            editedAt = Instant.ofEpochMilli(now).toString(), before = before, attempts = 0, createdAtEpochMs = now,
        )
        db.transaction { sql ->
            db.insertPending(sql, op)
            db.applyLocally(sql, op)
        }
    }

    private fun snapshot(items: List<SyncedItem>): JsonArray =
        JsonArray(items.map { comicGraderJson.encodeToJsonElement(SyncedItem.serializer(), it) })

    private fun String?.toJson(): JsonElement = this?.let(::JsonPrimitive) ?: JsonNull

    private fun String.blankToNull(): JsonElement = if (isBlank()) JsonNull else JsonPrimitive(this)

    // ------------------------------------------------------------------------------------------ sending

    /**
     * Sends the queue, at most 100 ops per request, oldest first. Stops at the first request that fails and leaves the
     * rest queued (the attempt is counted and the same op ids are used next time).
     */
    suspend fun flush(): FlushResult {
        val notices = ArrayList<WriteNotice>()
        dropStale()?.let { notices += it }
        var sent = 0
        while (true) {
            val batch = db.pending().take(CollectionOpsApi.MAX_OPS)
            if (batch.isEmpty()) return FlushResult.Done(sent, notices)
            val response = try {
                api.ops(OpsRequest(batch.map { it.toWire() }))
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                db.bumpAttempts(batch.map { it.opId })
                val failure = e.toSyncFailure()
                return FlushResult.Failed(failure.reason, failure.message)
            }
            val byId = response.results.associateBy { it.opId }
            var settled = 0
            for (op in batch) {
                val result = byId[op.opId] ?: continue // not answered: stays queued
                // Off the queue first, so the node's answer is not rebased under the very change it answers.
                db.removePending(op.opId)
                settle(op, result, notices)
                settled++
            }
            sent += settled
            if (settled < batch.size) {
                db.bumpAttempts(batch.filter { it.opId !in byId }.map { it.opId })
                return FlushResult.Done(sent, notices)
            }
        }
    }

    /** Drops, and undoes, changes that have waited longer than [staleAfterMs]; says how many. */
    private fun dropStale(): WriteNotice? {
        val cutoff = clock() - staleAfterMs
        val stale = db.pending().filter { it.createdAtEpochMs < cutoff }
        if (stale.isEmpty()) return null
        // Newest first, so a chain of changes to one comic unwinds in the right order.
        stale.sortedByDescending { it.seq }.forEach {
            db.removePending(it.opId)
            db.revert(it)
        }
        val days = staleAfterMs / DAY_MS
        return WriteNotice(null, "${stale.size} older ${if (stale.size == 1) "change was" else "changes were"} not sent because ${if (stale.size == 1) "it was" else "they were"} more than $days days old")
    }

    private fun settle(op: PendingOp, result: OpResult, notices: MutableList<WriteNotice>) {
        when (result.status) {
            "applied", "duplicate" -> {
                result.item?.let { db.replaceFromServer(it) }
                if (!result.ignoredFields.isNullOrEmpty()) {
                    notices += WriteNotice(
                        op.itemId,
                        "Updated elsewhere: kept the newer ${result.ignoredFields.joinToString(", ")} from the other device",
                    )
                }
            }
            "not_found" -> {
                // Already gone or already deleted on the node: a delete stays as it is, anything else is undone.
                if (op.type != "delete" && op.type != "purge" && op.type != "empty") {
                    db.revert(op)
                    notices += WriteNotice(op.itemId, "Not saved: that comic changed elsewhere")
                }
            }
            else -> {
                db.revert(op)
                notices += WriteNotice(op.itemId, rejectedMessage(result.reason))
            }
        }
    }

    private fun rejectedMessage(reason: String?): String = when (reason) {
        "deleted" -> "Not saved: that comic was deleted"
        "field_not_editable" -> "Not saved: that field cannot be changed from the phone"
        "invalid_value" -> "Not saved: the value was not accepted"
        else -> "Not saved (${reason ?: "the node refused it"})"
    }

    private fun PendingOp.toWire() = OpIn(
        opId = opId, type = type, itemId = itemId, ids = ids.takeIf { type == "purge" },
        fields = fields.takeIf { type == "edit" || type == "create" },
        editedAt = editedAt.takeIf { type == "edit" },
        deletedAt = (fields?.get("deleted_at") as? JsonPrimitive)?.content.takeIf { type == "delete" },
    )

    companion object {
        private const val DAY_MS = 24L * 3600 * 1000

        /** Fourteen days (Robert, 2026-10-09). */
        const val DEFAULT_STALE_AFTER_MS = 14 * DAY_MS
    }
}

/** What one round of "send what is waiting, then pull what changed" did. */
data class SyncAllResult(
    val sent: FlushResult,
    val pull: SyncResult?,
) {
    val sendFailure: SyncFailure? get() = (sent as? FlushResult.Failed)?.reason
    val notices: List<WriteNotice> get() = (sent as? FlushResult.Done)?.notices.orEmpty()
}

/** Sends first, then pulls. If sending failed the pull is skipped: the same connection problem would repeat. */
class CollectionSyncCoordinator(
    private val writer: CollectionWriter,
    private val syncer: CollectionSyncer,
) {
    suspend fun syncAll(): SyncAllResult {
        val sent = writer.flush()
        if (sent is FlushResult.Failed) return SyncAllResult(sent, null)
        return SyncAllResult(sent, syncer.sync())
    }
}
