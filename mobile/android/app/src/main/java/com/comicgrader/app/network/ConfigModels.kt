package com.comicgrader.app.network

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable

// Hand-written from mobile/wire_contract_v1.md and the live OpenAPI spec.
// These models pin the wire contract for GET /grading-pipeline/slot-plans,
// GET /quality/thresholds, and GET /grading-pipeline/guide-strings.
// Additive server fields are tolerated (ignoreUnknownKeys). Removing or
// renaming a pinned field breaks parsing, which is exactly what the drift
// test wants to catch.

@Serializable
data class GuideString(
    val title: String,
    val body: String,
    val tip: String? = null,
)

@Serializable
data class SlotGuide(
    val key: String? = null,
    val title: String,
    val body: String,
    val tip: String? = null,
)

@Serializable
data class SlotPlanSlot(
    val id: String,
    val archetype: String,
    val order: Int,
    @SerialName("required_for_capture") val requiredForCapture: Boolean,
    @SerialName("required_for_finalization") val requiredForFinalization: Boolean,
    @SerialName("guide_text_key") val guideTextKey: String? = null,
    val guide: SlotGuide,
)

@Serializable
data class SlotPlan(
    val name: String,
    val version: Int,
    val deprecated: Boolean,
    /** Server-owned capability gate for the durable mobile capture archive. */
    @SerialName("capture_api_enabled") val captureApiEnabled: Boolean = false,
    @SerialName("slab_switches_to") val slabSwitchesTo: String? = null,
    val slots: List<SlotPlanSlot>,
)

@Serializable
data class SlotPlansResponse(
    val plans: List<SlotPlan>,
)

@Serializable
data class ThresholdRule(
    // Threshold rules are heterogeneous key/value maps of numbers.
    val values: Map<String, Double>,
)

@Serializable
data class QualityThresholdsResponse(
    @SerialName("policy_version") val policyVersion: String,
    val enabled: Boolean,
    @SerialName("dry_run") val dryRun: Boolean,
    @SerialName("severity_verdicts") val severityVerdicts: Map<String, String>,
    @SerialName("analysis_failure_verdict") val analysisFailureVerdict: String,
    // Per-check numeric thresholds, e.g. thresholds.resolution.minimum_dimension_px.
    val thresholds: Map<String, Map<String, Double>>,
    // Archetype assigned per view slot id, e.g. front_flat -> flat.
    @SerialName("view_archetypes") val viewArchetypes: Map<String, String>,
    // Per-archetype policy overrides. Shape is open-ended by design;
    // kept as raw JSON so additive override structure never breaks parsing.
    val archetypeOverrides: Map<String, kotlinx.serialization.json.JsonElement> =
        emptyMap(),
)

@Serializable
data class GuideStringsCatalog(
    @SerialName("catalog_version") val catalogVersion: String,
    val strings: Map<String, GuideString>,
)
