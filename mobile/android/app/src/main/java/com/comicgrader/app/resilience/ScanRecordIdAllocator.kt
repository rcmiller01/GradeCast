package com.comicgrader.app.resilience

import com.comicgrader.app.jobs.SubmissionRecordStore
import java.util.UUID

/**
 * Owns the per-scan durable record name that keys idempotency (external
 * review fix: MainActivity previously hardcoded one recordName, so every scan
 * shared a single Idempotency-Key).
 *
 * A NEW logical submission mints a fresh record name the first time submit is
 * called; every retry of THAT submission reuses the same name, and
 * [SubmissionRecordStore.getOrCreateRecordId] then yields the same stable
 * key across retries and process death. Different scans get different names,
 * hence different keys. The name is minted exactly once at the ReadyToSubmit
 * boundary and handed to the WorkManager payload, so the call site never
 * regenerates it per attempt.
 */
class ScanRecordIdAllocator(private val recordStore: SubmissionRecordStore) {

    /**
     * Returns the durable record name for this logical submission: [existing]
     * when retrying a known submission, otherwise a freshly minted one.
     * Minting goes through the record store so the idempotency key is
     * persisted on the very first attempt.
     */
    suspend fun allocate(existing: String?): String {
        if (existing != null) {
            // A B5 capture ledger may mint this identity before submission.
            // Persist its idempotency key before it enters any outbox path.
            recordStore.getOrCreateRecordId(existing)
            return existing
        }
        val fresh = "scan_${UUID.randomUUID()}"
        // Persist immediately so even a crash between mint and enqueue keeps
        // the same key for the next attempt.
        recordStore.getOrCreateRecordId(fresh)
        return fresh
    }
}
