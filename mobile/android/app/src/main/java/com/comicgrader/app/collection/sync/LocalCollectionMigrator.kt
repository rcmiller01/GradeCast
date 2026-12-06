package com.comicgrader.app.collection.sync

import com.comicgrader.app.collection.CollectionItem
import java.util.UUID

/**
 * One-time move of the phone's old local collection onto the synced one (plan section 6c).
 * This is only the matching: it decides, per local record, whether it already exists on the
 * server (matched), must be uploaded once (upload), or needs a human look (review). It never
 * merges on a title alone and is deterministic, so running it twice gives the same answer.
 */
object LocalCollectionMigrator {
    data class Upload(val localId: String, val serverId: String, val deletedAtEpochMs: Long?, val item: CollectionItem)
    data class Review(val localId: String, val candidateServerIds: List<String>)

    data class Plan(
        /** local id -> server id, matched by job id or capture submission id. */
        val matched: Map<String, String>,
        val upload: List<Upload>,
        val review: List<Review>,
        /** server id -> original delete time, for matched local records that sit in Recently deleted. */
        val deleteDates: Map<String, Long>,
    ) {
        fun reconciles(localCount: Int): Boolean = matched.size + upload.size + review.size == localCount
    }

    fun plan(locals: List<CollectionItem>, servers: List<SyncedItem>): Plan {
        val byJob = HashMap<String, SyncedItem>()
        val byCapture = HashMap<String, SyncedItem>()
        for (s in servers) {
            s.jobId?.takeIf { it.isNotBlank() }?.let { byJob.putIfAbsent(it, s) }
            s.captureSubmissionId?.takeIf { it.isNotBlank() }?.let { byCapture.putIfAbsent(it, s) }
        }

        // Pass 1: exact keys. A server row is claimed by at most one local record.
        val claimed = HashSet<String>()
        val matched = LinkedHashMap<String, String>()
        val deleteDates = LinkedHashMap<String, Long>()
        val rest = ArrayList<CollectionItem>()
        val byId = servers.associateBy { it.id }
        for (local in locals) {
            // A row this migration already created (the deterministic upload id) is the same comic: matched, never a lookalike.
            val hit = (byId[uploadId(local)] ?: byJob[local.comicId] ?: byCapture[local.comicId])?.takeIf { it.id !in claimed }
            if (hit == null) {
                rest += local
            } else {
                claimed += hit.id
                matched[local.id] = hit.id
                local.deletedAtEpochMs?.let { deleteDates[hit.id] = it }
            }
        }

        // Pass 2: the rest are reviewed if an unclaimed server row has the same identity, else uploaded.
        val upload = ArrayList<Upload>()
        val review = ArrayList<Review>()
        for (local in rest) {
            val candidates = if (hasIdentity(local)) {
                servers.filter { it.id !in claimed && sameIdentity(local, it) }.map { it.id }
            } else {
                emptyList()
            }
            if (candidates.isNotEmpty()) {
                review += Review(local.id, candidates)
            } else {
                upload += Upload(local.id, uploadId(local), local.deletedAtEpochMs, local)
            }
        }
        return Plan(matched, upload, review, deleteDates)
    }

    /** Stable per local record, so an interrupted or repeated upload cannot create a second copy. */
    fun uploadId(local: CollectionItem): String =
        UUID.nameUUIDFromBytes("comic-grader:phone-local:${local.id}".toByteArray()).toString()

    private fun norm(value: String?) = value?.trim()?.lowercase().orEmpty()

    private fun hasIdentity(local: CollectionItem) = norm(local.title).isNotEmpty()

    private fun sameIdentity(local: CollectionItem, server: SyncedItem): Boolean {
        if (norm(local.title) != norm(server.title)) return false
        if (norm(local.issueNumber) != norm(server.issueNumber)) return false
        if (norm(local.publisher).isNotEmpty() && norm(server.publisher).isNotEmpty() &&
            norm(local.publisher) != norm(server.publisher)
        ) return false
        if (local.year != null && server.year != null && local.year != server.year) return false
        return true
    }
}
