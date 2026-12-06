package com.comicgrader.app.upload

import com.comicgrader.app.network.ComicGraderApi
import com.comicgrader.app.session.ScanSessionRepository

/**
 * Work order A: adapts [GradingPipelineUploader] (POST
 * /grading-pipeline/upload multipart flow) to the [UploadUseCase] seam for
 * the WorkManager carrier. This replaced the deprecated presign-based
 * adapter; uploads register views into the same session that
 * /grading-pipeline/grade grades, so grade no longer 422s with missing views.
 * It is itself no longer wired for a tester's comic: production uses
 * [CaptureUploadUseCase] (WorkManagerUploadCarrier.capture).
 */
class GradingPipelineUploadUseCase private constructor(
    private val delegate: GradingPipelineUploader,
) : UploadUseCase {

    override suspend fun upload(
        acceptedSlotIds: List<String>,
        bytesBySlot: Map<String, ByteArray>,
        comicTitle: String,
        issueNumber: String,
        slotPlan: String?,
    ): UploadSeamResult {
        // Byte-array callers have no canonical surface to target: the
        // canonical endpoint is file-based. Surface this loudly rather than
        // silently uploading nothing.
        throw IllegalStateException(
            "GradingPipelineUploadUseCase is file-based; call uploadFiles with local image paths",
        )
    }

    override suspend fun uploadFiles(
        acceptedSlotIds: List<String>,
        filesBySlot: Map<String, String>,
        comicId: String,
        comicTitle: String,
        issueNumber: String,
        slotPlan: String?,
    ): UploadSeamResult {
        val run = delegate.uploadAcceptedSlots(
            acceptedSlotIds = acceptedSlotIds,
            filesBySlot = filesBySlot,
            comicId = comicId,
            issueNumber = issueNumber,
            slotPlan = slotPlan,
        )
        val failure = run.perSlot.filterIsInstance<PipelineSlotResult.Failed>().firstOrNull()
        if (failure == null) {
            return UploadSeamResult(
                jobId = null,
                allSucceeded = true,
                failureKind = null,
                effectivePlanName = run.effectivePlanName,
                intakeClassificationBlocked = run.intakeClassificationBlocked,
                pendingViewId = run.pendingViewId,
            )
        }
        return UploadSeamResult(
            jobId = null,
            allSucceeded = false,
            failureKind = when (val e = failure.error) {
                // Structured 4xx rejections are terminal: identical forever.
                is PipelineUploadError.QualityBlocked -> GradeFailureKind.Terminal
                is PipelineUploadError.ViewNotInSlotPlan -> GradeFailureKind.Terminal
                is PipelineUploadError.SlotPlanConflict -> GradeFailureKind.Terminal
                is PipelineUploadError.InvalidFile -> GradeFailureKind.Terminal
                is PipelineUploadError.HttpRejected ->
                    if (e.code in 400..499) GradeFailureKind.Terminal else GradeFailureKind.Transient

                is PipelineUploadError.NetworkFailure -> GradeFailureKind.Transient
            },
            // Pins observed BEFORE the failure still travel out for durability.
            effectivePlanName = run.effectivePlanName,
            intakeClassificationBlocked = run.intakeClassificationBlocked,
            pendingViewId = run.pendingViewId,
        )
    }

    companion object {
        fun create(
            baseUrl: String,
            identityClient: okhttp3.OkHttpClient,
            sessionRepository: ScanSessionRepository? = null,
        ): GradingPipelineUploadUseCase {
            val api = com.comicgrader.app.network.NetworkModule.retrofit(baseUrl, identityClient)
                .create(ComicGraderApi::class.java)
            return GradingPipelineUploadUseCase(GradingPipelineUploader(api, sessionRepository))
        }

        fun wrap(uploader: GradingPipelineUploader): GradingPipelineUploadUseCase =
            GradingPipelineUploadUseCase(uploader)
    }
}
