package com.comicgrader.app.upload

import com.comicgrader.app.upload.UploadError.NetworkFailure
import com.comicgrader.app.upload.UploadError.PresignRejected
import com.comicgrader.app.upload.UploadError.PutFailed

/**
 * Adapts the ticket 05 in-process client to the [UploadUseCase] seam for the
 * WorkManager carrier.
 *
 * Nothing in the app constructs this any more. A tester's photos go through
 * [CaptureUploadUseCase] on /capture-submissions (WorkManagerUploadCarrier.capture,
 * wired in MainActivity and SubmissionWorkerFactory). This legacy
 * /premium/uploads/presign adapter never registered views into the
 * /grading-pipeline session (see UploadUseCase) and is kept compiling only
 * until it is deleted.
 *
 * Gate 1: the presigned PUT leg must NOT carry X-User-Id, so this factory
 * builds its own stripped PUT client via
 * NetworkModule.presignPutClient instead of reusing the shared identity-
 * stamped one. The Retrofit (presign) leg keeps the shared client.
 *
 * @deprecated Work order A: the canonical adapter is
 * [GradingPipelineUploadUseCase]. This presign adapter targets the legacy
 * /premium/uploads/presign flow which never registers views into the
 * /grading-pipeline session, so /grading-pipeline/grade 422s after upload
 * (external-review blocking finding 1). Kept compiling for removal in a
 * follow-up work order.
 */
@Deprecated(
    message = "Presign flow never registers views in the /grading-pipeline session; use GradingPipelineUploadUseCase.",
    replaceWith = ReplaceWith("GradingPipelineUploadUseCase"),
)
class PresignedUploadUseCase private constructor(
    private val delegate: PresignedUploadClient,
) : UploadUseCase {

    override suspend fun upload(
        acceptedSlotIds: List<String>,
        bytesBySlot: Map<String, ByteArray>,
        comicTitle: String,
        issueNumber: String,
        slotPlan: String?,
    ): UploadSeamResult {
        val run = delegate.uploadAcceptedSlots(
            acceptedSlotIds = acceptedSlotIds,
            bytesBySlot = bytesBySlot,
            comicTitle = comicTitle,
            issueNumber = issueNumber,
            slotPlan = slotPlan,
            jobId = null,
        )
        val failure = run.perSlot.filterIsInstance<SlotUploadResult.Failed>().firstOrNull()
            ?: return UploadSeamResult.success(run.jobId)
        return UploadSeamResult(
            jobId = run.jobId,
            allSucceeded = false,
            failureKind = when (failure.error) {
                // 4xx on presign or PUT is terminal: identical forever.
                is PresignRejected -> GradeFailureKind.Terminal
                is PutFailed -> if (failure.error.code in 400..499) {
                    GradeFailureKind.Terminal
                } else {
                    GradeFailureKind.Transient
                }

                is NetworkFailure -> GradeFailureKind.Transient
                else -> GradeFailureKind.Transient
            },
        )
    }

    companion object {
        fun create(
            baseUrl: String,
            identityClient: okhttp3.OkHttpClient,
            putClient: okhttp3.OkHttpClient,
        ): PresignedUploadUseCase {
            val api = com.comicgrader.app.network.NetworkModule.retrofit(baseUrl, identityClient)
                .create(com.comicgrader.app.network.ComicGraderApi::class.java)
            return PresignedUploadUseCase(
                PresignedUploadClient(
                    api = api,
                    httpClient = identityClient,
                    sessionRepository = null,
                    putHttpClient = putClient,
                ),
            )
        }
    }
}
