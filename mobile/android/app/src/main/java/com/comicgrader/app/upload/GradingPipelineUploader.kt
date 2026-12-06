package com.comicgrader.app.upload

import com.comicgrader.app.network.ComicGraderApi
import com.comicgrader.app.network.comicGraderJson
import com.comicgrader.app.session.ScanSessionRepository
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.MultipartBody
import okhttp3.RequestBody.Companion.asRequestBody
import retrofit2.HttpException
import java.io.File
import java.io.IOException

/**
 * Per-view upload client (work order A). Not wired for a tester's comic since
 * the capture archive: production uploads go through [CaptureUploadUseCase] on
 * /capture-submissions. Implements the wire contract multipart flow per
 * accepted slot against POST /grading-pipeline/upload:
 *
 *   1. One multipart/form-data POST per view with required fields `file`,
 *      `comic_id`, `view`; optional `slot_plan` (first declaration locks the
 *      session; a mismatching later declaration gets 409 conflict_slot_plan),
 *      identity fields, and `quality_acknowledged`.
 *   2. The FIRST upload creates the session bound to this caller's X-User-Id,
 *      so uploads and the subsequent /grading-pipeline/grade share one server
 *      session (external-review blocking finding 1).
 *   3. Reports each accepted outcome to the ScanSessionRepository via its
 *      existing onUploadOutcome command: effectivePlan (resolved from the
 *      server plan catalog when the response names one) and
 *      intakeClassificationBlocked.
 *
 * Bytes are read from FILE PATHS at upload time, never carried through
 * WorkManager input Data as byte arrays.
 *
 * No retries here by design: transient trouble goes back to the carrier's
 * WorkManager backoff. Every failure surfaces as a typed
 * [PipelineUploadError].
 */
class GradingPipelineUploader(
    private val api: ComicGraderApi,
    // Null in tests that only exercise wire behavior without a session.
    private val sessionRepository: ScanSessionRepository? = null,
) {

    /**
     * Uploads every accepted slot's file in order. [filesBySlot] maps slot id
     * to a local image file path. WO-H P1-3: every accepted slot maps to an
     * outcome; a slot without a nonempty existing file is a typed
     * InvalidFile failure, never a silent skip, and the pass reports success
     * only when exactly the accepted set uploaded.
     */
    suspend fun uploadAcceptedSlots(
        acceptedSlotIds: List<String>,
        filesBySlot: Map<String, String>,
        comicId: String,
        seriesName: String? = null,
        issueNumber: String? = null,
        publisher: String? = null,
        year: Int? = null,
        slotPlan: String?,
        qualityAcknowledged: Boolean = false,
    ): PipelineUploadRunResult {
        val results = mutableListOf<PipelineSlotResult>()
        var effectivePlanName: String? = null
        var intakeBlocked = false
        var pendingViewId: String? = null
        // WO-H P1-3: a hard failure ends the network pass (retry policy
        // belongs to the resilience layer), but EVERY accepted slot still
        // maps to an outcome. A slot whose file is missing or empty is a
        // typed InvalidFile failure, never a silent skip.
        var aborted = false
        for (slotId in acceptedSlotIds) {
            val path = filesBySlot[slotId]
            val file = path?.let { java.io.File(it) }
            if (file == null || !file.exists() || file.length() == 0L) {
                results.add(
                    PipelineSlotResult.Failed(slotId, PipelineUploadError.InvalidFile(path)),
                )
                continue
            }
            if (aborted) continue
            when (
                val r = uploadSlot(
                    slotId = slotId,
                    filePath = path,
                    comicId = comicId,
                    seriesName = seriesName,
                    issueNumber = issueNumber,
                    publisher = publisher,
                    year = year,
                    slotPlan = slotPlan,
                    qualityAcknowledged = qualityAcknowledged,
                )
            ) {
                is PipelineSlotResult.Uploaded -> {
                    results.add(r)
                    // WO-H P1-5: carry the served pins out of the pass.
                    r.status.effectivePlan?.takeIf { it != slotPlan }?.let { effectivePlanName = it }
                    if (r.status.intakeClassificationBlocked) {
                        intakeBlocked = true
                        pendingViewId = r.status.view
                    }
                }
                is PipelineSlotResult.Failed -> {
                    results.add(r)
                    aborted = true
                }
            }
        }
        return PipelineUploadRunResult(
            perSlot = results,
            expectedSlotIds = acceptedSlotIds,
            effectivePlanName = effectivePlanName,
            intakeClassificationBlocked = intakeBlocked,
            pendingViewId = pendingViewId,
        )
    }

    /** Uploads exactly one slot's file as one canonical multipart POST. */
    suspend fun uploadSlot(
        slotId: String,
        filePath: String,
        comicId: String,
        seriesName: String? = null,
        issueNumber: String? = null,
        publisher: String? = null,
        year: Int? = null,
        slotPlan: String?,
        qualityAcknowledged: Boolean = false,
    ): PipelineSlotResult {
        val file = File(filePath)
        if (!file.exists() || file.length() == 0L) {
            return PipelineSlotResult.Failed(slotId, PipelineUploadError.InvalidFile(filePath))
        }

        val parts = buildList {
            add(
                MultipartBody.Part.createFormData(
                    "file",
                    file.name,
                    file.asRequestBody("image/jpeg".toMediaType()),
                ),
            )
            add(MultipartBody.Part.createFormData("comic_id", comicId))
            add(MultipartBody.Part.createFormData("view", slotId))
            slotPlan?.let { add(MultipartBody.Part.createFormData("slot_plan", it)) }
            seriesName?.let { add(MultipartBody.Part.createFormData("series_name", it)) }
            issueNumber?.let { add(MultipartBody.Part.createFormData("issue_number", it)) }
            publisher?.let { add(MultipartBody.Part.createFormData("publisher", it)) }
            year?.let { add(MultipartBody.Part.createFormData("year", it.toString())) }
            if (qualityAcknowledged) {
                add(MultipartBody.Part.createFormData("quality_acknowledged", "true"))
            }
        }

        val status = try {
            api.uploadPipelineView(parts)
        } catch (e: HttpException) {
            return PipelineSlotResult.Failed(slotId, classifyHttpError(e))
        } catch (e: IOException) {
            return PipelineSlotResult.Failed(slotId, PipelineUploadError.NetworkFailure(e))
        }

        // Record the accepted outcome in session state through the existing
        // repository command. effective_plan names the plan governing the
        // session after any slab auto-switch; resolve it against the server
        // catalog so the repository can remap slots. A response naming the
        // plan we already declared means no switch happened and the catalog
        // fetch is skipped.
        reportOutcome(status, declaredPlan = slotPlan)

        return PipelineSlotResult.Uploaded(slotId, status)
    }

    private suspend fun reportOutcome(status: ViewUploadStatus, declaredPlan: String?) {
        val repository = sessionRepository ?: return
        val effectivePlan = status.effectivePlan
            ?.takeIf { it != declaredPlan }
            ?.let { resolvePlan(it) }
        repository.onUploadOutcome(
            com.comicgrader.app.session.UploadOutcome(
                effectivePlan = effectivePlan,
                intakeClassificationBlocked = status.intakeClassificationBlocked,
                pendingViewId = if (status.intakeClassificationBlocked) status.view else null,
            ),
        )
    }

    private suspend fun resolvePlan(name: String): com.comicgrader.app.network.SlotPlan? =
        try {
            api.slotPlans().plans.firstOrNull { it.name == name }
        } catch (_: Exception) {
            // Plan resolution is best-effort enrichment of the repository
            // transition; the upload itself already succeeded.
            null
        }

    private fun classifyHttpError(e: HttpException): PipelineUploadError {
        val body = try {
            e.response()?.errorBody()?.string()
        } catch (_: Exception) {
            null
        }
        val snippet = body?.take(500)
        val detail = body?.let { parseDetail(it) }

        return when {
            detail != null && detail.code == "upload_quality_blocked" ->
                PipelineUploadError.QualityBlocked(
                    view = detail.view,
                    verdict = detail.verdict,
                    failingChecks = detail.failingChecks,
                    retakeGuidance = detail.retakeGuidance,
                )

            detail != null && detail.code == "upload_quality_acknowledgment_required" ->
                PipelineUploadError.QualityBlocked(
                    view = detail.view,
                    verdict = detail.verdict,
                    failingChecks = detail.failingChecks,
                    retakeGuidance = detail.retakeGuidance,
                )

            detail != null && detail.code == "view_not_in_slot_plan" ->
                PipelineUploadError.ViewNotInSlotPlan(
                    message = detail.message,
                    slotPlan = detail.slotPlan,
                    allowedSlots = detail.allowedSlots,
                )

            e.code() == 409 && detail != null && detail.code == "conflict_slot_plan" ->
                PipelineUploadError.SlotPlanConflict(
                    message = detail.message,
                    declared = detail.declared,
                    session = detail.session,
                )

            e.code() == 400 -> PipelineUploadError.InvalidFile(snippet)

            else -> PipelineUploadError.HttpRejected(e.code(), snippet)
        }
    }

    private fun parseDetail(body: String): ErrorDetail? = runCatching {
        val root = comicGraderJson.parseToJsonElement(body)
        val detail = root.jsonObject["detail"] ?: return@runCatching null
        val obj = detail.jsonObject
        val code = (obj["code"] ?: return@runCatching null).jsonPrimitiveContent()
        ErrorDetail(
            code = code,
            message = obj["message"]?.jsonPrimitiveContent(),
            view = obj["view"]?.jsonPrimitiveContent(),
            verdict = obj["verdict"]?.jsonPrimitiveContent(),
            failingChecks = (obj["failing_checks"] as? kotlinx.serialization.json.JsonArray)
                ?.toList().orEmpty(),
            retakeGuidance = (obj["retake_guidance"] as? kotlinx.serialization.json.JsonArray)
                ?.mapNotNull { it.jsonPrimitiveContentOrNull() }.orEmpty(),
            slotPlan = obj["slot_plan"]?.jsonPrimitiveContent(),
            allowedSlots = (obj["allowed_slots"] as? kotlinx.serialization.json.JsonArray)
                ?.mapNotNull { it.jsonPrimitiveContentOrNull() }.orEmpty(),
            declared = obj["declared"]?.jsonPrimitiveContent(),
            session = obj["session"]?.jsonPrimitiveContent(),
        )
    }.getOrNull()

    private data class ErrorDetail(
        val code: String,
        val message: String?,
        val view: String?,
        val verdict: String?,
        val failingChecks: List<kotlinx.serialization.json.JsonElement>,
        val retakeGuidance: List<String>,
        val slotPlan: String?,
        val allowedSlots: List<String>,
        val declared: String?,
        val session: String?,
    )

    private val kotlinx.serialization.json.JsonElement.jsonObject
        get() = this as kotlinx.serialization.json.JsonObject

    private fun kotlinx.serialization.json.JsonElement.jsonPrimitiveContent(): String =
        (this as kotlinx.serialization.json.JsonPrimitive).content

    private fun kotlinx.serialization.json.JsonElement.jsonPrimitiveContentOrNull(): String? =
        (this as? kotlinx.serialization.json.JsonPrimitive)?.content

    companion object {
        /** Convenience factory mirroring NetworkModule defaults. */
        fun create(
            baseUrl: String,
            httpClient: okhttp3.OkHttpClient,
            sessionRepository: ScanSessionRepository? = null,
        ): GradingPipelineUploader {
            val api = com.comicgrader.app.network.NetworkModule.retrofit(baseUrl, httpClient).create(
                ComicGraderApi::class.java,
            )
            return GradingPipelineUploader(api, sessionRepository)
        }
    }
}
