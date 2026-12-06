package com.comicgrader.app.retake

import com.comicgrader.app.jobs.WarningAcknowledgment
import com.comicgrader.app.network.SlotPlan
import com.comicgrader.app.network.SlotPlanSlot
import com.comicgrader.app.network.SlotGuide
import com.comicgrader.app.network.GuideStringsCatalog
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonElement

@Serializable data class PendingRetakePlansWire(val plans: List<RetakePlanWire> = emptyList())
@Serializable data class RetakeIssueWire(
    val slot: String, val verdict: String, val reasons: List<String> = emptyList(),
    @SerialName("asset_id") val assetId: String, val sha256: String,
)
@Serializable data class RetakeAssetWire(
    @SerialName("asset_id") val assetId: String, val slot: String, val sha256: String,
    @SerialName("byte_size") val byteSize: Long,
)
@Serializable data class RetakeSlotWire(
    val id: String, val archetype: String, val order: Int,
    @SerialName("required_for_capture") val requiredForCapture: Boolean,
    @SerialName("required_for_finalization") val requiredForFinalization: Boolean,
    @SerialName("guide_text_key") val guideTextKey: String? = null,
    val guide: SlotGuide? = null,
)
@Serializable data class RetakeSlotPlanWire(
    val name: String, val version: Int, val deprecated: Boolean,
    @SerialName("capture_api_enabled") val captureApiEnabled: Boolean = false,
    @SerialName("slab_switches_to") val slabSwitchesTo: String? = null,
    val slots: List<RetakeSlotWire>,
) {
    fun hydrated(catalog: GuideStringsCatalog?): SlotPlan = SlotPlan(name, version, deprecated, captureApiEnabled, slabSwitchesTo, slots.map { slot ->
        val resolved = slot.guide ?: slot.guideTextKey?.let { key -> catalog?.strings?.get(key)?.let { SlotGuide(key, it.title, it.body, it.tip) } }
        requireNotNull(resolved) { "server retake plan omitted guide ${slot.guideTextKey.orEmpty()}" }
        SlotPlanSlot(slot.id, slot.archetype, slot.order, slot.requiredForCapture, slot.requiredForFinalization, slot.guideTextKey, resolved)
    })
    companion object {
        fun from(plan: SlotPlan) = RetakeSlotPlanWire(plan.name, plan.version, plan.deprecated, plan.captureApiEnabled, plan.slabSwitchesTo, plan.slots.map {
            RetakeSlotWire(it.id, it.archetype, it.order, it.requiredForCapture, it.requiredForFinalization, it.guideTextKey, it.guide)
        })
    }
}
@Serializable data class RetakePlanWire(
    @SerialName("plan_id") val planId: String,
    @SerialName("plan_hash") val planHash: String,
    val status: String,
    @SerialName("submission_id") val submissionId: String,
    @SerialName("source_job_id") val sourceJobId: String,
    @SerialName("capture_plan") val capturePlan: String,
    @SerialName("slot_plan") val slotPlan: RetakeSlotPlanWire,
    @SerialName("current_policy_version") val currentPolicyVersion: String,
    val issues: List<RetakeIssueWire>,
    @SerialName("required_block_slots") val requiredBlockSlots: List<String>,
    @SerialName("warning_slots") val warningSlots: List<String>,
    @SerialName("selected_slots") val selectedSlots: List<String>,
    @SerialName("kept_slots") val keptSlots: List<String>,
    @SerialName("current_assets") val currentAssets: List<RetakeAssetWire>,
    @SerialName("child_job_id") val childJobId: String? = null,
    @SerialName("client_submission_id") val clientSubmissionId: String? = null,
)
@Serializable data class BeginRetakeWire(
    @SerialName("source_job_id") val sourceJobId: String,
    @SerialName("selected_warning_slots") val selectedWarningSlots: List<String> = emptyList(),
)
@Serializable data class CompleteRetakeWire(
    @SerialName("plan_id") val planId: String,
    @SerialName("plan_hash") val planHash: String,
    @SerialName("acknowledged_warnings") val acknowledgedWarnings: Map<String, WarningAcknowledgment> = emptyMap(),
)
@Serializable data class RetakeQualityIssueWire(val issue: String, val severity: String, val score: Double, val message: String = "", val details: Map<String, JsonElement> = emptyMap(), val advisory: Boolean = false)
@Serializable data class RetakeQualityWire(
    @SerialName("overall_score") val overallScore: Double,
    val passed: Boolean,
    val issues: List<RetakeQualityIssueWire> = emptyList(),
    val recommendations: List<String> = emptyList(),
    val verdict: String = "pass",
    val allowed: Boolean = true,
    @SerialName("requires_acknowledgment") val requiresAcknowledgment: Boolean = false,
    @SerialName("policy_version") val policyVersion: String,
)

private val SAFE_ID = Regex("^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
data class RetakeLink(val submissionId: String, val jobId: String, val planId: String?) {
    init {
        require(SAFE_ID.matches(submissionId) && SAFE_ID.matches(jobId)) { "invalid retake link id" }
        require(planId == null || SAFE_ID.matches(planId)) { "invalid retake plan id" }
    }
}
