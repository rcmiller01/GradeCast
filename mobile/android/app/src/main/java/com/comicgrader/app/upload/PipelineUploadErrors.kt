package com.comicgrader.app.upload

// Typed errors for the canonical /grading-pipeline/upload multipart flow.
// Every failure mode maps to one variant; nothing is swallowed into a generic
// Exception. Retry policy is deliberately absent here: resilience is the
// WorkManager carrier's job (one layer per failure mode).

sealed interface PipelineUploadError {
    /** POST answered a non-2xx that is not one of the structured cases below. */
    data class HttpRejected(val code: Int, val bodySnippet: String?) : PipelineUploadError

    /**
     * 422 with structured detail code "upload_quality_blocked". Carries the
     * server's failing checks and retake guidance verbatim for display.
     */
    data class QualityBlocked(
        val view: String?,
        val verdict: String?,
        val failingChecks: List<kotlinx.serialization.json.JsonElement>,
        val retakeGuidance: List<String>,
    ) : PipelineUploadError

    /**
     * 422 with structured detail code "view_not_in_slot_plan": the uploaded
     * view is not part of the session's governing plan.
     */
    data class ViewNotInSlotPlan(
        val message: String?,
        val slotPlan: String?,
        val allowedSlots: List<String>,
    ) : PipelineUploadError

    /** 409 with structured detail code "conflict_slot_plan". */
    data class SlotPlanConflict(
        val message: String?,
        val declared: String?,
        val session: String?,
    ) : PipelineUploadError

    /** 400: non-image or empty file. */
    data class InvalidFile(val bodySnippet: String?) : PipelineUploadError

    /** Transport-level failure (DNS, timeout, connection reset). */
    data class NetworkFailure(val cause: Throwable) : PipelineUploadError
}

/** Result of uploading exactly one accepted slot's file. */
sealed interface PipelineSlotResult {
    val slotId: String

    data class Uploaded(override val slotId: String, val status: ViewUploadStatus) : PipelineSlotResult
    data class Failed(override val slotId: String, val error: PipelineUploadError) : PipelineSlotResult
}

/** Aggregate result across every accepted slot attempted in one pass. */
data class PipelineUploadRunResult(
    val perSlot: List<PipelineSlotResult>,
    /**
     * WO-H P1-3: the accepted slot set this pass was asked to upload. Success
     * requires EXACT equality between what was attempted and what succeeded;
     * a partial set never reports success.
     */
    val expectedSlotIds: List<String> = emptyList(),
    // WO-H P1-5: server-pins observed during the pass, persisted by the
    // engine into the durable pending record (slab auto-switch survives
    // process death).
    val effectivePlanName: String? = null,
    val intakeClassificationBlocked: Boolean = false,
    val pendingViewId: String? = null,
) {
    val allSucceeded: Boolean
        get() =
            perSlot.isNotEmpty() &&
                perSlot.size == expectedSlotIds.size &&
                perSlot.map { it.slotId }.toSet() == expectedSlotIds.toSet() &&
                perSlot.all { it is PipelineSlotResult.Uploaded }
}
