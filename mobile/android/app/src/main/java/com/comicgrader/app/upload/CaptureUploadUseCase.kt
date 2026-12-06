package com.comicgrader.app.upload

import com.comicgrader.app.BuildConfig
import com.comicgrader.app.network.CaptureIntakeApi
import com.comicgrader.app.network.comicGraderJson
import com.comicgrader.app.telemetry.AcquisitionEventType
import com.comicgrader.app.telemetry.AcquisitionFacts
import com.comicgrader.app.telemetry.AcquisitionTelemetryRecorder
import com.comicgrader.app.telemetry.AcquisitionSlot
import com.comicgrader.app.telemetry.TelemetryEventStore
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.MultipartBody
import okhttp3.RequestBody.Companion.asRequestBody
import retrofit2.HttpException
import java.io.File
import java.io.IOException
import java.security.MessageDigest
import java.util.UUID

/** Canonical capture-only upload path used by production WorkManager. */
class CaptureUploadUseCase private constructor(
    private val api: CaptureIntakeApi,
    @Suppress("UNUSED_PARAMETER") private val legacyNetworkStore: TelemetryEventStore,
    private val acquisitionTelemetry: AcquisitionTelemetryRecorder? = null,
    private val captureStore: com.comicgrader.app.camera.StockCameraRequestStore? = null,
) : UploadUseCase {
    override suspend fun upload(
        acceptedSlotIds: List<String>,
        bytesBySlot: Map<String, ByteArray>,
        comicTitle: String,
        issueNumber: String,
        slotPlan: String?,
    ): UploadSeamResult = UploadSeamResult(
        jobId = null,
        allSucceeded = false,
        failureKind = GradeFailureKind.Terminal,
    )

    override suspend fun uploadFiles(
        acceptedSlotIds: List<String>,
        filesBySlot: Map<String, String>,
        comicId: String,
        comicTitle: String,
        issueNumber: String,
        slotPlan: String?,
    ): UploadSeamResult {
        if (slotPlan.isNullOrBlank()) {
            return failure(
                GradeFailureKind.Terminal,
                "No server-approved capture plan was selected. Return to capture and choose a plan before submitting.",
            )
        }
        var stage = "create submission"
        var serverSubmissionId: String? = null
        return try {
            val submission = api.createCaptureSubmission(
                CaptureSubmissionCreateWire(
                    clientSubmissionId = comicId,
                    capturePlan = slotPlan,
                    deviceMetadata = mapOf(
                        "app_version" to BuildConfig.VERSION_NAME,
                        "android_release" to android.os.Build.VERSION.RELEASE.orEmpty(),
                        "device_model" to android.os.Build.MODEL.orEmpty(),
                        "device_role" to "upload_device",
                    ),
                ),
            )
            serverSubmissionId = submission.submissionId
            flushAcquisitionBestEffort(submission.submissionId, comicId)
            for (slot in acceptedSlotIds) {
                stage = "upload $slot"
                val file = filesBySlot[slot]?.let(::File)
                if (file == null || !file.isFile || file.length() == 0L) {
                    recordUploadFailure(comicId, transient = false)
                    flushAcquisitionBestEffort(submission.submissionId, comicId)
                    return failure(GradeFailureKind.Terminal, "missing capture file for $slot")
                }
                val sha256 = file.sha256()
                val timing = captureStore?.receiptFor(file, sha256)
                if(file.name.startsWith("slot_selected_") && timing == null) {
                    return failure(GradeFailureKind.Terminal, "Photo integrity receipt is missing for $slot. Return to capture and select the original again.")
                }
                if (timing != null && (timing.slotId != slot || timing.recordName != comicId)) {
                    return failure(GradeFailureKind.Terminal, "Photo receipt belongs to a different scan or view: $slot")
                }
                val metadata = buildJsonObject {
                    put("app_sha256", JsonPrimitive(sha256))
                    timing?.let {
                        put("capture_source", JsonPrimitive(it.source))
                        put("assessment_source_policy", JsonPrimitive("supplied_photos_v1"))
                        put("camera_opened_at_ms", JsonPrimitive(it.openedAtMs))
                        put("camera_returned_at_ms", JsonPrimitive(it.cameraReturnedAtMs))
                        put("selected_at_ms", JsonPrimitive(it.selectedAtMs))
                        put("exif_capture_at_ms", JsonPrimitive(it.captureAtMs))
                        put("exif_capture_local", JsonPrimitive(it.exifCaptureLocal))
                        put("exif_capture_offset", JsonPrimitive(it.exifCaptureOffset))
                        put("upload_checked_at_ms", JsonPrimitive(System.currentTimeMillis()))
                    }
                }.toString()
                val clientAssetId = UUID.nameUUIDFromBytes(
                    "${submission.clientSubmissionId}:$slot:$sha256".encodeToByteArray(),
                ).toString()
                val parts = mutableListOf(
                    MultipartBody.Part.createFormData("client_asset_id", clientAssetId),
                    MultipartBody.Part.createFormData(
                        "file",
                        file.name,
                        file.asRequestBody("image/jpeg".toMediaType()),
                    ),
                    MultipartBody.Part.createFormData(
                        "metadata_json",
                        metadata,
                    ),
                )
                timing?.takeIf { !it.exifCaptureOffset.isNullOrBlank() }?.captureAtMs?.let {
                    parts += MultipartBody.Part.createFormData("captured_at", java.time.Instant.ofEpochMilli(it).toString())
                }
                val receipt = api.uploadCaptureSlot(
                    submission.submissionId,
                    slot,
                    parts,
                )
                if (
                    receipt.clientAssetId != clientAssetId
                    || receipt.slot != slot
                    || receipt.byteSize != file.length()
                    || receipt.sha256 != sha256
                ) {
                    recordReceipt(comicId, slot, AcquisitionEventType.ARCHIVE_RECEIPT_MISMATCH)
                    flushAcquisitionBestEffort(submission.submissionId, comicId)
                    return failure(GradeFailureKind.Transient, "archive receipt mismatch for $slot")
                }
                recordReceipt(comicId, slot, AcquisitionEventType.ARCHIVE_RECEIPT_VERIFIED)
                flushAcquisitionBestEffort(submission.submissionId, comicId)
            }
            stage = "complete submission"
            val completed = api.completeCaptureSubmission(
                submission.submissionId,
            )
            acquisitionTelemetry?.record(comicId, AcquisitionEventType.SUBMISSION_COMPLETE_QUEUED)
            flushAcquisitionBestEffort(submission.submissionId, comicId)
            UploadSeamResult(
                jobId = completed.jobId,
                allSucceeded = true,
                failureKind = null,
                archiveReceiptsVerified = true,
            )
        } catch (error: HttpException) {
            recordUploadFailure(comicId, error.code() in setOf(408, 429) || error.code() >= 500)
            serverSubmissionId?.let { flushAcquisitionBestEffort(it, comicId) }
            val debugDetail = if (BuildConfig.DEBUG) {
                error.response()?.errorBody()?.string()?.take(500)
            } else {
                null
            }
            failure(
                if (error.code() in 400..499 && error.code() !in setOf(408, 429)) {
                    GradeFailureKind.Terminal
                } else {
                    GradeFailureKind.Transient
                },
                if (stage == "create submission" && error.code() == 422) {
                    "The selected capture plan is no longer accepted. Refresh capture settings and choose an available plan before retrying."
                } else {
                    buildString {
                        append("$stage HTTP ${error.code()}")
                        if (!debugDetail.isNullOrBlank()) append(": $debugDetail")
                    }
                },
            )
        } catch (error: IOException) {
            recordUploadFailure(comicId, transient = true)
            serverSubmissionId?.let { flushAcquisitionBestEffort(it, comicId) }
            failure(GradeFailureKind.Transient, error::class.java.simpleName)
        }
    }

    private fun recordReceipt(scanId: String, slot: String, type: AcquisitionEventType) {
        val telemetry = acquisitionTelemetry ?: return
        val attempt = telemetry.acceptedAttemptOrdinal(scanId, slot) ?: run {
            telemetry.markIncomplete(scanId)
            return
        }
        telemetry.record(scanId, type, slot = slot.toAcquisitionSlot(), attempt = attempt)
    }

    private fun recordUploadFailure(scanId: String, transient: Boolean) {
        acquisitionTelemetry?.record(
            scanId,
            if (transient) AcquisitionEventType.UPLOAD_RETRY else AcquisitionEventType.UPLOAD_TERMINAL_FAILURE,
        )
    }

    private suspend fun flushAcquisitionBestEffort(
        submissionId: String,
        scanId: String,
    ) {
        val recorder = acquisitionTelemetry ?: return
        // The recorder deliberately owns a separate typed ledger. Generic
        // NetworkTelemetry is never serialized onto this endpoint.
        runCatching {
            val pending = recorder.pending(scanId)
            if (pending.isEmpty()) return@runCatching
            val response = api.appendCaptureEvents(
                submissionId,
                CaptureTelemetryBatchWire(
                    pending.map { event -> event.toWire() },
                ),
            )
            recorder.acknowledge(scanId, response.acceptedEventIds.toSet())
        }
    }

    private fun failure(kind: GradeFailureKind, detail: String? = null) = UploadSeamResult(
        jobId = null,
        allSucceeded = false,
        failureKind = kind,
        failureDetail = detail,
    )

    companion object {
        fun create(
            baseUrl: String,
            identityClient: okhttp3.OkHttpClient,
            telemetryStore: TelemetryEventStore,
            acquisitionTelemetry: AcquisitionTelemetryRecorder? = null,
            captureStore: com.comicgrader.app.camera.StockCameraRequestStore? = null,
        ): CaptureUploadUseCase = CaptureUploadUseCase(
            com.comicgrader.app.network.NetworkModule.retrofit(baseUrl, identityClient)
                .create(CaptureIntakeApi::class.java),
            telemetryStore,
            acquisitionTelemetry,
            captureStore,
        )
    }
}

private fun File.sha256(): String {
    val digest = MessageDigest.getInstance("SHA-256")
    inputStream().use { input ->
        val buffer = ByteArray(1024 * 1024)
        while (true) {
            val count = input.read(buffer)
            if (count < 0) break
            digest.update(buffer, 0, count)
        }
    }
    return digest.digest().joinToString("") { "%02x".format(it) }
}

private fun com.comicgrader.app.telemetry.AcquisitionEvent.toWire(): CaptureTelemetryEventWire =
    CaptureTelemetryEventWire(
        eventId = eventId,
        sequence = sequence,
        eventType = eventType.name.lowercase(),
        createdAtClient = null,
        payload = buildJsonObject {
            put("contract_version", JsonPrimitive(contractVersion))
            slot?.let { put("slot", JsonPrimitive(it.name.lowercase())) }
            attempt?.let { put("attempt", JsonPrimitive(it)) }
            put("facts", comicGraderJson.encodeToJsonElement(AcquisitionFacts.serializer(), facts))
        },
    )

private fun String.toAcquisitionSlot(): AcquisitionSlot = when (this) {
    "front_flat" -> AcquisitionSlot.FRONT_FLAT
    "back_flat" -> AcquisitionSlot.BACK_FLAT
    "front_angled" -> AcquisitionSlot.FRONT_ANGLED
    "back_angled" -> AcquisitionSlot.BACK_ANGLED
    "centerfold" -> AcquisitionSlot.CENTERFOLD
    else -> error("unsupported acquisition slot")
}
