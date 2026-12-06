package com.comicgrader.app.resilience

import com.comicgrader.app.history.HistoryStore
import com.comicgrader.app.history.ScanOutcome
import com.comicgrader.app.network.ComicGraderApi
import com.comicgrader.app.network.SlotPlansResponse
import com.comicgrader.app.jobs.SubmissionRecordStore
import com.comicgrader.app.upload.UploadUseCase
import retrofit2.HttpException
import java.io.IOException

/**
 * The submission core behind the WorkManager worker. One call drives one
 * logical submission end to end:
 *
 *   1. Mark the persistent not-yet-submitted state FIRST, so even a process
 *      death mid-run leaves a user-visible trail.
 *   2. Run the upload seam. Transient upload trouble is NOT retried here:
 *      the worker hands it to WorkManager's backoff (one layer per failure
 *      mode).
 *   3. Resolve the idempotency key ONCE from the stable per-scan record name,
 *      then POST /grading-pipeline/grade with bounded application-level
 *      retries per GradeResubmissionPolicy (transient only). WorkManager
 *      backoff is never applied on top of this loop.
 *   4. Success clears the pending marker but retains the durable file manifest
 *      until the capture API supplies matching archive receipts.
 *
 * WO-H P1-5: server-pinned plan switches observed during upload (the slab
 * auto-switch) are persisted into the record's durable manifest. A retry of
 * this record, even after process death, adopts the PERSISTED effective plan
 * and updates the remaining slot contract from it instead of re-declaring a
 * stale plan.
 *
 * WO-H P2: failed and blocked attempts land in [HistoryStore] here; the
 * delivered row is recorded where the served grade actually arrives.
 */
class SubmissionEngine(
    private val recordStore: SubmissionRecordStore,
    private val pendingStore: PendingSubmissionStore,
    private val uploadUseCase: UploadUseCase?,
    private val api: ComicGraderApi,
    // Work order A: when set, the engine resolves real slot files from this
    // durable manifest (written by the carrier before enqueue) whenever the
    // run carries no explicit bytes/paths, so WorkManager input Data never
    // needs image bytes.
    private val uploadFileStore: com.comicgrader.app.upload.PendingUploadFileStore? = null,
    // WO-H P2: production History wiring. Null in tests that do not care.
    private val history: HistoryStore? = null,
) {

    sealed interface Outcome {
        /** Backend accepted the job. Pending state cleared. */
        data class Submitted(val jobId: String, val idempotencyKey: String) : Outcome

        /** Upload hit transient trouble; WorkManager should back off and retry. */
        data class UploadRetryWithBackoff(val detail: String) : Outcome

        /** Bounded retries exhausted or terminal rejection. User must act. */
        data class NotYetSubmitted(val detail: String) : Outcome
    }

    suspend fun run(
        recordName: String,
        comicId: String,
        comicTitle: String,
        issueNumber: String,
        slotPlan: String?,
        acceptedSlotIds: List<String>,
        bytesBySlot: Map<String, ByteArray> = emptyMap(),
        // Work order A: preferred transport. Local image file paths per slot,
        // handed straight to the canonical multipart uploader.
        filesBySlot: Map<String, String> = emptyMap(),
    ): Outcome {
        // A process can die after the backend has accepted the capture job but
        // before receipt cleanup finishes.  Submitted + job id is the durable
        // completion marker: do not upload again, and make cleanup replayable.
        val persistedState = pendingStore.stateOf(recordName)
        val persistedJobId = pendingStore.jobIdOf(recordName)
        if (persistedState == PendingSubmissionState.Submitted &&
            !persistedJobId.isNullOrBlank()
        ) {
            val idempotencyKey = recordStore.getOrCreateRecordId(recordName)
            cleanupReceiptVerifiedFiles(recordName)
            return Outcome.Submitted(persistedJobId, idempotencyKey)
        }

        pendingStore.markNotYetSubmitted(recordName)
        var archivedJobId: String? = null
        var archiveReceiptsVerified = false

        if (uploadUseCase != null && acceptedSlotIds.isNotEmpty()) {
            // WO-H P1-5: adopt any durably persisted plan switch BEFORE
            // declaring the contract again. This is what keeps the slab
            // auto-switch alive across process death and WorkManager retries.
            var declaredPlan = slotPlan
            var slots = acceptedSlotIds
            if (uploadFileStore != null) {
                val (persistedPlan, intakeBlocked, _) = uploadFileStore.loadOutcome(recordName)
                when {
                    intakeBlocked -> {
                        recordBlocked(recordName, declaredPlan)
                        return Outcome.NotYetSubmitted(
                            "intake classification blocked for $recordName; user confirmation required",
                        )
                    }

                    persistedPlan != null && persistedPlan != declaredPlan -> {
                        declaredPlan = persistedPlan
                        // Remaining slot contract comes FROM the persisted
                        // switch: resolve the effective plan's full slot set
                        // from the server catalog. Catalog trouble fails
                        // closed into the transient retry lane rather than
                        // uploading against a stale contract.
                        slots = contractFor(persistedPlan) ?: run {
                            return Outcome.UploadRetryWithBackoff(
                                "effective plan $persistedPlan not resolvable for $recordName",
                            )
                        }
                    }
                }
            }

            val resolvedFiles = when {
                filesBySlot.isNotEmpty() -> filesBySlot
                uploadFileStore != null -> uploadFileStore.load(recordName)
                else -> emptyMap()
            }
            val upload = when {
                resolvedFiles.isNotEmpty() -> uploadUseCase.uploadFiles(
                    acceptedSlotIds = slots,
                    filesBySlot = resolvedFiles.filterKeys { it in slots.toSet() },
                    comicId = comicId,
                    comicTitle = comicTitle,
                    issueNumber = issueNumber,
                    slotPlan = declaredPlan,
                )

                else -> uploadUseCase.upload(
                    acceptedSlotIds = slots,
                    bytesBySlot = bytesBySlot,
                    comicTitle = comicTitle,
                    issueNumber = issueNumber,
                    slotPlan = declaredPlan,
                )
            }
            // Persist observed pins FIRST: a crash right here still leaves
            // the switch recorded for the next attempt.
            if (uploadFileStore != null &&
                (upload.effectivePlanName != null || upload.intakeClassificationBlocked)
            ) {
                uploadFileStore.recordOutcome(
                    recordName = recordName,
                    effectivePlanName = upload.effectivePlanName,
                    intakeClassificationBlocked = upload.intakeClassificationBlocked,
                    pendingViewId = upload.pendingViewId,
                )
                if (upload.intakeClassificationBlocked) {
                    recordBlocked(recordName, declaredPlan)
                    return Outcome.NotYetSubmitted(
                        "intake classification blocked for $recordName during upload",
                    )
                }
                if (!upload.allSucceeded &&
                    upload.failureKind == com.comicgrader.app.upload.GradeFailureKind.Transient
                ) {
                    // Adopt the persisted switch immediately for THIS retry
                    // cycle too: the next run will find it in the manifest.
                    return Outcome.UploadRetryWithBackoff(
                        upload.failureDetail ?: "upload transient failure for $recordName",
                    )
                }
            }
            when {
                upload.allSucceeded -> {
                    archivedJobId = upload.jobId
                    archiveReceiptsVerified = upload.archiveReceiptsVerified
                }

                upload.failureKind == com.comicgrader.app.upload.GradeFailureKind.Terminal -> {
                    recordBlocked(recordName, declaredPlan)
                    return Outcome.NotYetSubmitted(
                        upload.failureDetail ?: "upload rejected (terminal): ${upload.jobId}",
                    )
                }

                else -> return Outcome.UploadRetryWithBackoff(
                    upload.failureDetail ?: "upload transient failure for $recordName",
                )
            }
        }

        if (archivedJobId != null && archiveReceiptsVerified) {
            val idempotencyKey = recordStore.getOrCreateRecordId(recordName)
            // The job id must be durable before the submitted marker.  If
            // either write fails, leave the files and manifest for recovery;
            // cleanup is only safe after both writes have succeeded.
            pendingStore.recordJobId(recordName, archivedJobId)
            pendingStore.markSubmitted(recordName)
            cleanupReceiptVerifiedFiles(recordName)
            return Outcome.Submitted(archivedJobId, idempotencyKey)
        }

        // Resolved BEFORE any attempt so every automatic resubmission of this
        // logical submission carries an identical Idempotency-Key.
        val idempotencyKey = recordStore.getOrCreateRecordId(recordName)

        var attempt = 1
        while (true) {
            try {
                val status = api.submitGrade(comicId = comicId, idempotencyKey = idempotencyKey)
                // WO-G P1-3: persist the backend job id alongside the pending
                // record so polling survives process death. Owned HERE (not by
                // the worker) so every path through the engine, including a
                // WorkManager test driver or headless slice, persists it.
                pendingStore.recordJobId(recordName, status.jobId)
                pendingStore.markSubmitted(recordName)
                // Keep exact local JPEGs and their manifest until the durable
                // capture API returns matching byte-count and SHA-256 archive
                // receipts. The legacy grading endpoint cannot supply that
                // proof, so success here is not an eviction signal.
                return Outcome.Submitted(status.jobId, idempotencyKey)
            } catch (e: HttpException) {
                val kind = if (e.code() in 500..599) {
                    GradeResubmissionPolicy.FailureKind.Transient
                } else {
                    GradeResubmissionPolicy.FailureKind.Terminal
                }
                if (GradeResubmissionPolicy.decide(attempt, kind) == GradeResubmissionPolicy.Decision.GiveUpToUser) {
                    // Deliberately NO Result.retry() path: this failure mode's
                    // retry layer is the bounded application loop above, and
                    // stacking WorkManager backoff on top is forbidden.
                    recordFailed(recordName, slotPlan, "grade submit HTTP ${e.code()}")
                    return Outcome.NotYetSubmitted("grade submit HTTP ${e.code()} after $attempt attempt(s)")
                }
            } catch (e: IOException) {
                if (GradeResubmissionPolicy.decide(attempt, GradeResubmissionPolicy.FailureKind.Transient) ==
                    GradeResubmissionPolicy.Decision.GiveUpToUser
                ) {
                    recordFailed(recordName, slotPlan, e.message ?: "network failure")
                    return Outcome.NotYetSubmitted("grade submit network failure after $attempt attempt(s)")
                }
            }
            attempt++
        }
    }

    /**
     * WO-H P1-5: the full remaining slot contract of [planName], resolved
     * from the server catalog. Null when the catalog cannot be fetched or
     * does not name the plan.
     */
    private suspend fun contractFor(planName: String): List<String>? =
        try {
            val plans: SlotPlansResponse = api.slotPlans()
            plans.plans.firstOrNull { it.name == planName }?.slots?.map { it.id }
        } catch (_: Exception) {
            null
        }

    private fun recordFailed(recordName: String, planName: String?, detail: String) {
        history?.record(
            recordId = recordName,
            planName = planName ?: "unknown",
            outcome = ScanOutcome.FAILED,
        )
        // detail is surfaced through the engine's typed outcome by callers.
    }

    private fun recordBlocked(recordName: String, planName: String?) {
        history?.record(
            recordId = recordName,
            planName = planName ?: "unknown",
            outcome = ScanOutcome.BLOCKED,
        )
    }

    private fun cleanupReceiptVerifiedFiles(recordName: String) {
        val store = uploadFileStore ?: return
        val paths = store.load(recordName).values
        paths.forEach { path ->
            val file = java.io.File(path)
            if (file.exists() && !file.delete()) {
                throw IOException("unable to delete receipt-verified evidence: $path")
            }
        }
        paths.forEach { path ->
            check(!java.io.File(path).exists()) {
                "receipt-verified evidence remains after cleanup: $path"
            }
        }
        store.clear(recordName)
        check(store.load(recordName).isEmpty()) {
            "receipt-verified evidence manifest remains after cleanup: $recordName"
        }
    }
}
