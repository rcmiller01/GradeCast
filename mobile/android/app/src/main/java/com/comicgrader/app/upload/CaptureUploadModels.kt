package com.comicgrader.app.upload

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonObject

@Serializable
data class CaptureSubmissionCreateWire(
    @SerialName("client_submission_id") val clientSubmissionId: String,
    @SerialName("capture_plan") val capturePlan: String,
    @SerialName("contract_version") val contractVersion: String = "capture_v1",
    @SerialName("device_metadata") val deviceMetadata: Map<String, String> = emptyMap(),
    @SerialName("dataset_use_allowed") val datasetUseAllowed: Boolean = false,
)

@Serializable
data class CaptureSubmissionWire(
    @SerialName("submission_id") val submissionId: String,
    @SerialName("client_submission_id") val clientSubmissionId: String,
    val state: String,
)

@Serializable
data class CaptureArchiveReceiptWire(
    @SerialName("submission_id") val submissionId: String,
    @SerialName("asset_id") val assetId: String,
    @SerialName("client_asset_id") val clientAssetId: String,
    val slot: String,
    val revision: Int,
    @SerialName("byte_size") val byteSize: Long,
    val sha256: String,
    @SerialName("archived_at") val archivedAt: String,
)

@Serializable
data class CaptureCompleteWire(
    @SerialName("submission_id") val submissionId: String,
    val state: String,
    @SerialName("job_id") val jobId: String,
    @SerialName("manifest_sha256") val manifestSha256: String,
)

@Serializable
data class CaptureTelemetryEventWire(
    @SerialName("event_id") val eventId: String,
    val sequence: Long,
    @SerialName("event_type") val eventType: String,
    @SerialName("created_at_client") val createdAtClient: String? = null,
    val payload: JsonObject,
)

@Serializable
data class CaptureTelemetryBatchWire(val events: List<CaptureTelemetryEventWire>)

@Serializable
data class CaptureTelemetryReceiptWire(
    @SerialName("accepted_event_ids") val acceptedEventIds: List<String>,
)
