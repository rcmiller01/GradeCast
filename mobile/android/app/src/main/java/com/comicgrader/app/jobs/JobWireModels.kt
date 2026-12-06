package com.comicgrader.app.jobs

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonObject

/**
 * PremiumJobStatus from the pinned wire contract v1 ("Grading jobs" section),
 * hand-transcribed from impressable-node/app/models/premium.py:
 *
 *   job_id: str, comic_id: str, status: pending | processing | complete | failed,
 *   progress: 0.0..1.0, message: Optional[str], result: Optional[dict]
 *
 * [message] is the server-provided phase label. Clients display it verbatim;
 * there is deliberately no client-side copy of any phase text anywhere in this
 * package (mobile/CLAUDE.md: never hardcode what the server serves).
 */
@Serializable
data class PremiumJobStatus(
    @SerialName("job_id") val jobId: String,
    @SerialName("comic_id") val comicId: String,
    val status: String = "pending",
    val progress: Float = 0.0f,
    val message: String? = null,
    // Canonical WorkspaceReadModel projection on complete. Opaque here: real
    // Audit rendering is ticket 09.
    val result: JsonObject? = null,
    val failure: CaptureFailure? = null,
    // The comic the job grades, so the phone opens its result (alpha plan M4.2). Absent on older servers.
    @SerialName("submission_id") val submissionId: String? = null,
)

@Serializable
data class CaptureFailure(
    val code: String,
    val message: String,
    val retryable: Boolean = false,
    @SerialName("can_acknowledge") val canAcknowledge: Boolean = false,
    val issues: List<CaptureQualityIssue> = emptyList(),
)

@Serializable
data class CaptureQualityIssue(
    val slot: String,
    val sha256: String,
    @SerialName("quality_gate") val qualityGate: CaptureQualityDecision,
)

@Serializable
data class CaptureQualityDecision(
    val verdict: String,
    @SerialName("policy_version") val policyVersion: String,
)

@Serializable
data class WarningAcknowledgment(
    val sha256: String,
    @SerialName("policy_version") val policyVersion: String,
)

@Serializable
data class CaptureRetryRequest(
    @SerialName("acknowledged_warnings")
    val acknowledgedWarnings: Map<String, WarningAcknowledgment> = emptyMap(),
)

/** Called only after an explicit confirmation in the recovery UI. */
fun CaptureFailure.retryRequest(): CaptureRetryRequest {
    require(retryable || canAcknowledge) { "This failure cannot be retried" }
    if (!canAcknowledge) return CaptureRetryRequest()
    require(issues.isNotEmpty() && issues.all { it.qualityGate.verdict == "warn" })
    return CaptureRetryRequest(issues.associate {
        it.slot to WarningAcknowledgment(it.sha256, it.qualityGate.policyVersion)
    })
}
