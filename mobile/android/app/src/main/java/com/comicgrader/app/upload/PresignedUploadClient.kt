package com.comicgrader.app.upload

import com.comicgrader.app.network.ComicGraderApi
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.Json
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import retrofit2.HttpException
import java.io.IOException

/**
 * In-process presigned upload client (ticket 05). Implements the wire contract
 * presign flow per accepted slot:
 *
 *   1. POST /premium/uploads/presign for the slot (job_id carried across slots
 *      so one scan stays one job).
 *   2. PUT the raw bytes straight to the returned signed URL.
 *   3. Report completion into the ScanSessionRepository via its existing
 *      onUploadOutcome command.
 *
 * No WorkManager and no retries here: that is ticket 11 by design. Every
 * failure surfaces as a typed [UploadError].
 *
 * @deprecated Work order A: this presign flow feeds the legacy premium-jobs
 * object store and never registers views in the /grading-pipeline session, so
 * a subsequent /grading-pipeline/grade returns 422 missing views
 * (external-review blocking finding 1). Replaced first by
 * [GradingPipelineUploader] (POST /grading-pipeline/upload), and in production
 * now by [CaptureUploadUseCase] on /capture-submissions. Nothing constructs it;
 * kept compiling for removal in a follow-up work order.
 */
@Deprecated(
    message = "Presign flow never registers views in the /grading-pipeline session; use GradingPipelineUploader.",
    replaceWith = ReplaceWith("GradingPipelineUploader"),
)
class PresignedUploadClient(
    private val api: ComicGraderApi,
    private val httpClient: OkHttpClient,
    // Null in tests that only exercise wire behavior without a session.
    private val sessionRepository: com.comicgrader.app.session.ScanSessionRepository? = null,
    // Ticket 11 gate 1: the presigned PUT must NOT ride the shared
    // identity-stamped client. When null the legacy behavior (shared client)
    // is preserved so existing call sites and their contracts do not move;
    // the WorkManager carrier always passes a stripped client explicitly.
    private val putHttpClient: OkHttpClient? = null,
) {

    /**
     * Uploads every accepted slot's bytes in order. [bytesBySlot] maps slot id
     * to captured JPEG bytes; slots without an entry are skipped silently so a
     * partially filled optional plan still uploads what exists.
     */
    suspend fun uploadAcceptedSlots(
        acceptedSlotIds: List<String>,
        bytesBySlot: Map<String, ByteArray>,
        comicTitle: String,
        issueNumber: String,
        slotPlan: String?,
        jobId: String?,
    ): UploadRunResult {
        var runningJobId = jobId
        val results = mutableListOf<SlotUploadResult>()
        for (slotId in acceptedSlotIds) {
            val bytes = bytesBySlot[slotId] ?: continue
            when (val r = uploadSlot(slotId, bytes, comicTitle, issueNumber, slotPlan, runningJobId)) {
                is SlotUploadResult.Uploaded -> {
                    runningJobId = r.jobId
                    results.add(r)
                }
                is SlotUploadResult.Failed -> {
                    results.add(r)
                    // First hard failure ends the pass. Retry policy belongs to ticket 11.
                    break
                }
            }
        }
        return UploadRunResult(jobId = runningJobId, perSlot = results)
    }

    /** Presigns and uploads exactly one slot's bytes. */
    suspend fun uploadSlot(
        slotId: String,
        bytes: ByteArray,
        comicTitle: String,
        issueNumber: String,
        slotPlan: String?,
        jobId: String?,
    ): SlotUploadResult {
        val presign = try {
            api.presignUploads(
                PresignRequest(
                    jobId = jobId,
                    comicTitle = comicTitle,
                    issueNumber = issueNumber,
                    slotPlan = slotPlan,
                    slots = listOf(slotId),
                ),
            )
        } catch (e: HttpException) {
            return SlotUploadResult.Failed(
                slotId,
                UploadError.PresignRejected(e.code(), e.errorBodySnippet()),
            )
        } catch (e: IOException) {
            return SlotUploadResult.Failed(slotId, UploadError.NetworkFailure(UploadError.Step.Presign, e))
        }

        val info = presign.presignedUrls[slotId]
            ?: return SlotUploadResult.Failed(slotId, UploadError.MissingPresignedUrl(slotId))

        val putOk = withContext(Dispatchers.IO) { putBytes(info.url, info.contentType, bytes) }
        return when {
            putOk.exceptionOrNull() != null -> SlotUploadResult.Failed(
                slotId,
                UploadError.NetworkFailure(UploadError.Step.Put, putOk.exceptionOrNull()!!),
            )
            !putOk.getOrThrow().isSuccessful -> SlotUploadResult.Failed(
                slotId,
                UploadError.PutFailed(slotId, putOk.getOrThrow().code, putOk.getOrThrow().bodySnippet),
            )
            else -> {
                // Record upload completion in session state through the
                // repository's existing command. effectivePlan=null means the
                // governing plan is unchanged; presign carries no intake pin.
                sessionRepository?.onUploadOutcome(
                    com.comicgrader.app.session.UploadOutcome(
                        effectivePlan = null,
                        intakeClassificationBlocked = false,
                    ),
                )
                SlotUploadResult.Uploaded(slotId, info.s3Key, presign.jobId)
            }
        }
    }

    private fun putBytes(url: String, contentType: String, bytes: ByteArray): Result<PutReply> = runCatching {
        val request = Request.Builder()
            .url(url)
            .put(bytes.toRequestBody(contentType.toMediaType()))
            .build()
        (putHttpClient ?: httpClient).newCall(request).execute().use { response ->
            PutReply(
                isSuccessful = response.isSuccessful,
                code = response.code,
                bodySnippet = response.body?.string()?.take(200),
            )
        }
    }

    private fun HttpException.errorBodySnippet(): String? =
        try { response()?.errorBody()?.string()?.take(200) } catch (_: Exception) { null }

    private data class PutReply(
        val isSuccessful: Boolean,
        val code: Int,
        val bodySnippet: String?,
    )

    companion object {
        /** Convenience factory mirroring NetworkModule defaults. */
        fun create(baseUrl: String, httpClient: OkHttpClient): PresignedUploadClient =
            create(baseUrl, httpClient, null)

        fun create(
            baseUrl: String,
            httpClient: OkHttpClient,
            sessionRepository: com.comicgrader.app.session.ScanSessionRepository?,
        ): PresignedUploadClient {
            val json = Json { ignoreUnknownKeys = true; encodeDefaults = true }
            val api = com.comicgrader.app.network.NetworkModule.retrofit(baseUrl, httpClient).create(
                ComicGraderApi::class.java,
            )
            return PresignedUploadClient(api, httpClient, sessionRepository)
        }
    }
}
