package com.comicgrader.app.upload

/**
 * The upload seam the resilience carrier is generic over. Deliberately
 * minimal: accepted slot ids plus either bytes or file paths in, per-slot
 * outcomes out.
 *
 * The production implementation is [CaptureUploadUseCase]: one capture
 * submission per comic on /capture-submissions, one archived photo per slot
 * with a byte-count and SHA-256 receipt, and the grading job started by the
 * submission's complete call. [GradingPipelineUploadUseCase] (POST
 * /grading-pipeline/upload, work order A) is the earlier per-view path, kept
 * for its tests but not wired for a tester's comic. The older
 * /premium/uploads/presign path never registered views into that session and
 * made /grade 422; PresignedUploadClient and its adapter are deprecated.
 *
 * File paths are the preferred transport into the engine: image bytes never
 * ride WorkManager input Data. The byte-array method remains for in-process
 * callers that already hold the bytes.
 */
fun interface UploadUseCase {

    /**
     * Uploads [bytesBySlot] for the accepted slots of one logical scan.
     * Returns the job id the server associated with the run when known.
     */
    suspend fun upload(
        acceptedSlotIds: List<String>,
        bytesBySlot: Map<String, ByteArray>,
        comicTitle: String,
        issueNumber: String,
        slotPlan: String?,
    ): UploadSeamResult

    /**
     * Preferred entry: uploads the files at [filesBySlot] (slot id to local
     * image path) for the accepted slots. Default bridges to [upload] with no
     * bytes so legacy adapters keep compiling until removed.
     */
    suspend fun uploadFiles(
        acceptedSlotIds: List<String>,
        filesBySlot: Map<String, String>,
        comicId: String,
        comicTitle: String,
        issueNumber: String,
        slotPlan: String?,
    ): UploadSeamResult = upload(acceptedSlotIds, emptyMap(), comicTitle, issueNumber, slotPlan)
}

/** Result of one pass over the upload seam. */
data class UploadSeamResult(
    val jobId: String?,
    val allSucceeded: Boolean,
    val failureKind: GradeFailureKind?,
    // WO-H P1-5: server-pins observed during the pass so the engine can
    // persist a plan switch (slab auto-switch) durably.
    val effectivePlanName: String? = null,
    val intakeClassificationBlocked: Boolean = false,
    val pendingViewId: String? = null,
    val archiveReceiptsVerified: Boolean = false,
    val failureDetail: String? = null,
) {
    companion object {
        fun success(jobId: String?): UploadSeamResult =
            UploadSeamResult(jobId = jobId, allSucceeded = true, failureKind = null)
    }
}

/** Failure classes the retry layering decision needs. Kept seam-local. */
enum class GradeFailureKind { Transient, Terminal }
