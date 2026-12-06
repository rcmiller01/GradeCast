package com.comicgrader.app.upload

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable

// Wire models for POST /premium/uploads/presign, hand-written from the live
// backend route (impressable-node/app/api/routes_premium_jobs.py) and pinned by
// mobile/wire_contract_v1.md. The wire contract names /premium/uploads/presign
// as the live presign path; /grading-pipeline has no presign of its own.

@Serializable
data class PresignRequest(
    @SerialName("job_id") val jobId: String? = null,
    @SerialName("comic_title") val comicTitle: String = "",
    @SerialName("issue_number") val issueNumber: String = "",
    @SerialName("slot_plan") val slotPlan: String? = null,
    val slots: List<String>? = null,
)

@Serializable
data class SlotPresignInfo(
    val url: String,
    @SerialName("s3_key") val s3Key: String,
    val method: String = "PUT",
    @SerialName("content_type") val contentType: String = "image/jpeg",
    @SerialName("expires_in") val expiresIn: Int = 3600,
)

@Serializable
data class PresignResponse(
    @SerialName("job_id") val jobId: String,
    @SerialName("presigned_urls") val presignedUrls: Map<String, SlotPresignInfo>,
    @SerialName("comic_key") val comicKey: String,
    @SerialName("required_slots") val requiredSlots: List<String>? = null,
    @SerialName("slot_plan") val slotPlan: String? = null,
)
