package com.comicgrader.app.upload

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonElement

// Wire models for POST /grading-pipeline/upload (canonical multipart upload,
// mobile/wire_contract_v1.md lines 70-84), hand-written from the live backend
// route impressable-node/app/api/routes_premium_grading.py::upload_premium_view.
// The response is ViewUploadStatus; apps may rely on the pinned fields below.
// All other additive server fields are ignored via comicGraderJson.

/** One quality-gate check issue. Shape is server-owned; kept lossless. */
typealias QualityCheckIssue = JsonElement

@Serializable
data class UploadQualityGateEvidence(
    val verdict: String? = null,
    @SerialName("failing_checks") val failingChecks: List<QualityCheckIssue> = emptyList(),
    // Recommendations travel with block verdicts as retake guidance.
    @SerialName("retake_guidance") val retakeGuidance: List<String>? = null,
    @SerialName("policy_version") val policyVersion: String? = null,
)

@Serializable
data class ViewUploadStatus(
    val view: String,
    val uploaded: Boolean = false,
    @SerialName("grading_ready") val gradingReady: Boolean = true,
    // The plan actually governing the session AFTER any slab auto-switch
    // (wo20260822H). Clients must re-render remaining slots when it differs
    // from their declared plan.
    @SerialName("effective_plan") val effectivePlan: String? = null,
    // True only when intake could not resolve raw versus slab and grading is
    // held pending user confirmation. NOT true when a slab was confirmed.
    @SerialName("intake_classification_blocked")
    val intakeClassificationBlocked: Boolean = false,
    @SerialName("quality_gate") val qualityGate: UploadQualityGateEvidence? = null,
    @SerialName("slab_metadata") val slabMetadata: JsonElement? = null,
    @SerialName("intake_evidence") val intakeEvidence: JsonElement? = null,
)
