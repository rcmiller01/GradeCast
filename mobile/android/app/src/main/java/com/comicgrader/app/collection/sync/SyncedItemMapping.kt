package com.comicgrader.app.collection.sync

import com.comicgrader.app.collection.CollectionItem
import java.time.OffsetDateTime

/**
 * A cached server row as the existing collection screens understand it. The grade, its provenance
 * wording and the value are the node's, carried over as served; nothing is computed here.
 */
fun SyncedItem.toCollectionItem(): CollectionItem = CollectionItem(
    id = id,
    comicId = jobId?.takeIf { it.isNotBlank() } ?: captureSubmissionId?.takeIf { it.isNotBlank() } ?: id,
    gradeStr = grade?.let { "%.1f".format(java.util.Locale.US, it) } ?: if (previousGrade != null) "In review" else "Not graded",
    provenanceDisplay = if (grade == null && previousGrade != null) {
        "Previous grade %.1f".format(java.util.Locale.US, previousGrade)
    } else provenanceWording(grade, gradeSource),
    totalDeduction = 0.0,
    owned = state == "owned",
    acceptedAtEpochMs = epochMillis(createdAt) ?: 0L,
    title = title,
    issueNumber = issueNumber,
    publisher = publisher,
    year = year,
    deletedAtEpochMs = epochMillis(deletedAt),
    fmvValue = fmvValue,
    fmvUpdated = fmvLastUpdated,
    primaryCharacter = primaryCharacter,
    notes = notes,
    purchasePrice = purchasePrice,
    location = location,
    tags = tags,
    fromServer = true,
    wanted = state == WISHLIST_STATE,
)

/** The collection state of a wanted comic (the wantlist is part of the collection, alpha plan decision 2.5). */
const val WISHLIST_STATE = "wishlist"

/** The shared provenance wording (mobile/CLAUDE.md): it travels with the grade. */
internal fun provenanceWording(grade: Double?, source: String?): String = when {
    grade == null -> "Not graded yet"
    source == "certified" -> "Certified"
    source == "manual" -> "Graded, user-adjusted"
    else -> "Graded"
}

private fun epochMillis(value: String?): Long? =
    value?.let { runCatching { OffsetDateTime.parse(it).toInstant().toEpochMilli() }.getOrNull() }
