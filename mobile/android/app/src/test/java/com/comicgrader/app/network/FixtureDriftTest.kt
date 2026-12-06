package com.comicgrader.app.network

import org.junit.Test
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.jsonObject
import kotlin.test.assertEquals
import kotlin.test.assertNotNull
import kotlin.test.assertTrue

// Fixture-drift test, mirroring the backend wire_contract_parity pattern
// (impressable-node/tests/test_wire_contract_parity.py). The fixtures were
// captured live from the backend on 2026-08-23; the OpenAPI snapshot is stored
// beside them. If the backend removes or renames a pinned field, or drops one
// of these paths from the spec, this test fails CI here before any app code
// ships against a drifted contract.
class FixtureDriftTest {

    private val json = comicGraderJson

    private fun fixture(name: String): String =
        javaClass.getResourceAsStream("/fixtures/$name")!!
            .readBytes().decodeToString()

    // Pinned fields per mobile/wire_contract_v1.md. Path is dot notation;
    // "plans[].slots[].guide.key" style entries use [] for array members.
    private val slotPlanPins = listOf(
        "plans",
        "plans[].name",
        "plans[].version",
        "plans[].deprecated",
        "plans[].slab_switches_to",
        "plans[].slots",
        "plans[].slots[].id",
        "plans[].slots[].archetype",
        "plans[].slots[].order",
        "plans[].slots[].required_for_capture",
        "plans[].slots[].required_for_finalization",
        "plans[].slots[].guide_text_key",
        "plans[].slots[].guide",
        "plans[].slots[].guide.key",
        "plans[].slots[].guide.title",
        "plans[].slots[].guide.body",
    )

    private val thresholdsPins = listOf(
        "policy_version",
        "enabled",
        "dry_run",
        "severity_verdicts",
        "analysis_failure_verdict",
        "thresholds",
        "view_archetypes",
        "archetype_overrides",
    )

    private val guideStringsPins = listOf(
        "catalog_version",
        "strings",
    )

    @Test
    fun `slot plans fixture parses and all pinned fields exist`() {
        val raw = json.parseToJsonElement(fixture("slot_plans.json"))
        assertPinnedFieldsPresent(raw, slotPlanPins)
        val parsed = json.decodeFromString(SlotPlansResponse.serializer(), raw.toString())
        assertTrue(parsed.plans.isNotEmpty())
        // raw_premium_v1 is the plan these apps run: 6 slots including spine.
        val rawPremium = parsed.plans.single { it.name == "raw_premium_v1" }
        assertEquals(6, rawPremium.slots.size)
    }

    @Test
    fun `thresholds fixture parses and all pinned fields exist`() {
        val raw = json.parseToJsonElement(fixture("quality_thresholds.json"))
        assertPinnedFieldsPresent(raw, thresholdsPins)
        val parsed = json.decodeFromString(QualityThresholdsResponse.serializer(), raw.toString())
        assertEquals("upload_quality_gate_v2", parsed.policyVersion)
    }

    @Test
    fun `guide strings fixture parses and all pinned fields exist`() {
        val raw = json.parseToJsonElement(fixture("guide_strings.json"))
        assertPinnedFieldsPresent(raw, guideStringsPins)
        val parsed = json.decodeFromString(GuideStringsCatalog.serializer(), raw.toString())
        assertTrue(parsed.strings.containsKey("guide.front_flat"))
    }

    // The current OpenAPI snapshot must still declare the three paths the app
    // builds against. Regenerating the spec after a backend change that drops
    // or moves a path fails this test.
    @Test
    fun `openapi snapshot still declares the three config paths`() {
        val spec = json.parseToJsonElement(fixture("openapi_snapshot.json")).jsonObject
        val paths = spec["paths"]!!.jsonObject
        for (path in listOf(
            "/grading-pipeline/slot-plans",
            "/grading-pipeline/guide-strings",
            "/quality/thresholds",
        )) {
            assertNotNull(paths[path], "missing OpenAPI path $path")
            assertTrue(
                paths[path]!!.jsonObject.containsKey("get"),
                "path $path lost its GET operation",
            )
        }
    }

    private fun assertPinnedFieldsPresent(root: kotlinx.serialization.json.JsonElement, pins: List<String>) {
        val missing = mutableListOf<String>()
        for (pin in pins) {
            if (!resolvePin(root, pin.split("."))) missing.add(pin)
        }
        assertTrue(missing.isEmpty(), "pinned wire fields missing from fixture: $missing")
    }

    private fun resolvePin(node: kotlinx.serialization.json.JsonElement, parts: List<String>): Boolean {
        if (parts.isEmpty()) return true
        val head = parts.first()
        val tail = parts.drop(1)
        return when {
            node is kotlinx.serialization.json.JsonObject && head.endsWith("[]") -> {
                // "x[]" walks every element of the array stored at key x.
                val arr = node[head.removeSuffix("[]")]
                arr is kotlinx.serialization.json.JsonArray &&
                    arr.isNotEmpty() &&
                    arr.all { resolvePin(it, tail) }
            }
            node is kotlinx.serialization.json.JsonObject ->
                node.containsKey(head) && resolvePin(node.getValue(head), tail)
            else -> false
        }
    }
}
