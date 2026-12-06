package com.comicgrader.app.upload

// Typed errors for the presign upload flow. Every failure mode maps to one
// variant; nothing is swallowed into a generic Exception. Retry policy is
// deliberately absent: resilience is ticket 11.

sealed interface UploadError {
    /** POST /premium/uploads/presign answered 4xx (or any non-2xx). */
    data class PresignRejected(val code: Int, val bodySnippet: String?) : UploadError

    /** PUT to the signed URL answered non-2xx. */
    data class PutFailed(val slotId: String, val code: Int, val bodySnippet: String?) : UploadError

    /** Presign succeeded but returned no URL mapping for the requested slot. */
    data class MissingPresignedUrl(val slotId: String) : UploadError

    /** Transport-level failure on either leg (DNS, timeout, connection reset). */
    data class NetworkFailure(val step: Step, val cause: Throwable) : UploadError

    enum class Step { Presign, Put }
}

/** Result of uploading one accepted slot's bytes. */
sealed interface SlotUploadResult {
    data class Uploaded(val slotId: String, val s3Key: String, val jobId: String) : SlotUploadResult
    data class Failed(val slotId: String, val error: UploadError) : SlotUploadResult
}

/** Aggregate result across every accepted slot attempted in one pass. */
data class UploadRunResult(
    val jobId: String?,
    val perSlot: List<SlotUploadResult>,
) {
    val allSucceeded: Boolean get() = perSlot.isNotEmpty() && perSlot.all { it is SlotUploadResult.Uploaded }
}
