package com.comicgrader.app.jobs

import android.content.Context
import com.comicgrader.app.resilience.ScanRecordIdAllocator
import com.comicgrader.app.upload.PendingUploadFileStore
import com.comicgrader.app.upload.WorkManagerUploadCarrier
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock

/**
 * WO-F finding 2: THE production submit path, composing the ticket 11 pieces
 * that previously had zero production call sites:
 *
 *   1. [ScanRecordIdAllocator] mints a per-scan record id at submission
 *      start. Distinct scans get distinct ids; every retry of ONE scan
 *      reuses its id (and therefore its Idempotency-Key).
 *   2. [PendingUploadFileStore] persists the captured slot files BEFORE the
 *      work is enqueued, so WorkManager input Data never carries bytes and a
 *      process death mid-upload loses nothing.
 *   3. [WorkManagerUploadCarrier] owns the upload leg (network-constrained,
 *      backoff-capped worker). The engine uploads files then POSTs /grade.
 *
 * [GradingJobController] is NOT used to submit here; it remains appropriate
 * only for polling an already-known job id via track(). Deliberately
 * DEFERRED (stated, not faked): surfacing the WorkManager leg's live job
 * progress in JobProgressScreen needs navigation + a jobId handoff from the
 * worker, which lands with real navigation.
 */
class ScanSubmissionCoordinator(
    private val recordStore: SubmissionRecordStore,
    private val fileStore: PendingUploadFileStore,
    private val captureLinkStore: CaptureSubmissionLinkStore,
    // Enqueue seam: production wires the WorkManagerUploadCarrier call;
    // tests substitute an observer. Receives the allocated record name.
    private val enqueueBlock: suspend (recordName: String, request: Request) -> Unit,
) {
    /**
     * Facts after attempting the local durable handoff.  Neither uncertain
     * variant authorizes a retry, a new record id, or a server request.
     */
    sealed interface EnqueueResult {
        /** Empty only for [RecoveryUnavailable], where no record was read or allocated. */
        val recordName: String

        /** Carrier transaction and local ENQUEUED marker both completed. */
        data class Queued(override val recordName: String) : EnqueueResult

        /** The exact persisted payload was already carrier-confirmed. */
        data class AlreadyQueued(override val recordName: String) : EnqueueResult

        /** PREPARED or contradictory local state: review-only, no reenqueue. */
        data class Uncertain(
            override val recordName: String,
            val detail: String,
        ) : EnqueueResult

        /** Carrier confirmed, but recording ENQUEUED locally failed. */
        data class QueuedNeedsLocalReview(override val recordName: String) : EnqueueResult

        /** Ledger unreadable: do not allocate an identity or enqueue. */
        data class RecoveryUnavailable(val detail: String) : EnqueueResult {
            override val recordName: String = ""
        }
    }
    /** One logical submission's payload (no bytes: paths only). */
    data class Request(
        val comicId: String,
        val comicTitle: String = "",
        val issueNumber: String = "",
        val slotPlan: String? = null,
        val acceptedSlotIds: List<String>,
        val filesBySlot: Map<String, String> = emptyMap(),
        /** B5: pre-minted capture identity. Never sent as a separate wire field. */
        val recordName: String? = null,
    )

    private val allocator = ScanRecordIdAllocator(recordStore)
    // Serialize identity allocation, manifest persistence and durable enqueue;
    // upload and per-record observation remain outside this critical section.
    private val enqueueMutex = Mutex()

    /** Record name of the scan currently being submitted or retried. */
    var currentRecordName: String? = null
        private set

    /**
     * Called when the user starts CAPTURING a new scan. The next submitScan
     * then mints a fresh per-scan id instead of retrying the previous one.
     */
    fun beginNewScan() {
        currentRecordName = null
    }

    /**
     * Submits (or retries) the logical scan. Returns the durable record
     * name under which the files manifest and work are keyed.
     *
     * A successful enqueue transfers ownership to WorkManager, so the
     * coordinator releases the identity before another capture can submit.
     * An enqueue exception deliberately leaves the identity pinned: retrying
     * the same saved photos must keep the same idempotency key.
     */
    suspend fun submitScan(
        request: Request,
        onFilesSecured: suspend () -> Unit = {},
    ): EnqueueResult = enqueueMutex.withLock {
        captureLinkStore.withOwnershipLock { submitLocked(request, onFilesSecured) }
    }

    private suspend fun submitLocked(
        request: Request,
        onFilesSecured: suspend () -> Unit,
    ): EnqueueResult {
        // A recreated coordinator has no currentRecordName.  Find the exact
        // durable payload first so a PREPARED crash window cannot mint a new
        // identity or resend the same originals.
        val payload = try {
            captureLinkStore.payloadFor(request)
        } catch (cancelled: kotlinx.coroutines.CancellationException) {
            throw cancelled
        } catch (_: Exception) {
            return recoveryUnavailable()
        }
        val existing = try {
            captureLinkStore.findByPayload(payload)
        } catch (cancelled: kotlinx.coroutines.CancellationException) {
            throw cancelled
        } catch (_: Exception) {
            return recoveryUnavailable()
        }
        existing?.let { existingLink ->
            if (request.recordName != null && request.recordName != existingLink.recordName) {
                return EnqueueResult.Uncertain(
                    existingLink.recordName,
                    "These saved photos belong to a different capture record. Review it; do not reuse its identity.",
                )
            }
            val manifest = fileStore.load(existingLink.recordName)
            if (manifest != request.filesBySlot) {
                return EnqueueResult.Uncertain(
                    existingLink.recordName,
                    "Saved photo manifest does not match the original capture record.",
                )
            }
            try {
                // A prior process can die after the immutable link and exact
                // manifest are durable but before the capture UI was told to
                // relinquish ownership. Re-run that local terminal handoff
                // only after both facts match exactly; never enqueue here.
                onFilesSecured()
            } catch (cancelled: kotlinx.coroutines.CancellationException) {
                throw cancelled
            } catch (_: Exception) {
                return EnqueueResult.Uncertain(
                    existingLink.recordName,
                    "Saved submission ownership could not be reconciled locally. Keep these photos; do not submit them again.",
                )
            }
            return when (existingLink.phase) {
                CaptureSubmissionLinkStore.Phase.ENQUEUED ->
                    EnqueueResult.AlreadyQueued(existingLink.recordName)
                CaptureSubmissionLinkStore.Phase.PREPARED -> EnqueueResult.Uncertain(
                    existingLink.recordName,
                    "The prior enqueue was interrupted before local confirmation.",
                )
            }
        }

        // A changed title, hash, or plan cannot take over a canonical path
        // already owned by an older record. Exact matches returned above are
        // the only case allowed to reuse those originals.
        val overlapping = try {
            captureLinkStore.findOverlappingPath(payload)
        } catch (cancelled: kotlinx.coroutines.CancellationException) {
            throw cancelled
        } catch (_: Exception) {
            return recoveryUnavailable()
        }
        if (overlapping != null) {
            return EnqueueResult.Uncertain(
                overlapping.recordName,
                "These saved photos already belong to another capture record. Review that submission; do not submit them again.",
            )
        }

        // A previous PREPARED record can only be reused for its exact
        // fingerprint.  A genuinely different later capture must obtain its
        // own identity rather than attempting to overwrite the old link.
        currentRecordName?.let { current ->
            val owned = try {
                captureLinkStore.findByRecord(current)
            } catch (cancelled: kotlinx.coroutines.CancellationException) {
                throw cancelled
            } catch (_: Exception) {
                return recoveryUnavailable()
            }
            if (owned != null && owned.payload.fingerprint != payload.fingerprint) {
                currentRecordName = null
            }
        }

        // Reuse on retry of the same scan; mint fresh after beginNewScan().
        val requestedRecord = request.recordName ?: currentRecordName
        val recordName = allocator.allocate(requestedRecord)
        currentRecordName = recordName
        try {
            // This PREPARED intent deliberately precedes the file manifest and
            // PendingSubmissionStore marker.  It is independently discoverable
            // if the process dies in either later step.
            captureLinkStore.prepare(recordName, payload)
            if (request.filesBySlot.isNotEmpty()) {
                fileStore.save(recordName, request.filesBySlot)
            }
            if (fileStore.load(recordName) != request.filesBySlot) {
                return EnqueueResult.Uncertain(
                    recordName,
                    "Saved photo manifest could not be verified locally.",
                )
            }
            onFilesSecured()
            enqueueBlock(recordName, request)
        } catch (cancelled: kotlinx.coroutines.CancellationException) {
            throw cancelled
        } catch (_: Exception) {
            return EnqueueResult.Uncertain(
                recordName,
                "The local enqueue state is uncertain. Review the saved submission; do not submit these photos again.",
            )
        }

        // Carrier returned only after its WorkManager transaction.  If this
        // marker write fails, PREPARED remains an intentional no-reenqueue
        // stop on the next launch; the confirmed carrier fact is still typed.
        currentRecordName = null
        return try {
            captureLinkStore.markEnqueued(recordName, payload)
            EnqueueResult.Queued(recordName)
        } catch (cancelled: kotlinx.coroutines.CancellationException) {
            throw cancelled
        } catch (_: Exception) {
            EnqueueResult.QueuedNeedsLocalReview(recordName)
        }
    }

    private fun recoveryUnavailable() = EnqueueResult.RecoveryUnavailable(
        "Capture recovery evidence is unreadable. Keep your app data and saved photos; do not submit them again.",
    )

    companion object {
        /** Production wiring: enqueue through the WorkManager upload carrier. */
        fun production(
            context: Context,
            carrier: WorkManagerUploadCarrier,
        ): ScanSubmissionCoordinator =
            ScanSubmissionCoordinator(
                recordStore = SubmissionRecordStore.fromContext(context),
                fileStore = PendingUploadFileStore.fromContext(context),
                captureLinkStore = CaptureSubmissionLinkStore.fromContext(context),
            ) { recordName, request ->
                carrier.enqueueSubmission(
                    comicId = request.comicId,
                    comicTitle = request.comicTitle,
                    issueNumber = request.issueNumber,
                    slotPlan = request.slotPlan,
                    acceptedSlotIds = request.acceptedSlotIds,
                    // Retry path: pass the already-allocated name so the
                    // carrier reuses it rather than minting another.
                    recordName = recordName,
                    filesBySlot = request.filesBySlot,
                )
            }
    }
}
