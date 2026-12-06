package com.comicgrader.app.history

import kotlinx.serialization.Serializable

/**
 * Outcome of one scan attempt (PRD history scope, record-only v1). Every
 * attempt lands in History, not just the ones that deliver a grade.
 */
@Serializable
enum class ScanOutcome(val display: String) {
    DELIVERED("Delivered"),
    FAILED("Failed"),
    BLOCKED("Blocked"),
}

/**
 * One immutable local history row for a single scan attempt.
 *
 * [recordId] matches the durable idempotency record ID convention from
 * jobs/SubmissionRecordStore.kt, so a retried submission of the same logical
 * record maps to the same row and never duplicates it.
 *
 * Record-only per PRD v1 scope: no editing, no sync. Grade is present only
 * when the attempt delivered a usable result; failed and blocked attempts
 * carry no grade.
 */
@Serializable
data class HistoryRecord(
    val recordId: String,
    val timestampEpochMs: Long,
    val planName: String,
    val outcome: ScanOutcome,
    val gradeStr: String? = null,
) {
    init {
        require(!(outcome == ScanOutcome.DELIVERED && gradeStr == null)) {
            "A delivered attempt must carry its grade"
        }
    }
}
