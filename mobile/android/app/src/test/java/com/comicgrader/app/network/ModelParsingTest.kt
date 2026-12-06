package com.comicgrader.app.network

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertTrue

// Parses the captured live fixtures into the hand-written models. Fixtures in
// app/src/test/resources/fixtures were curl'd from the running local backend.
class ModelParsingTest {

    private val json = comicGraderJson

    private fun fixture(name: String): String =
        javaClass.getResourceAsStream("/fixtures/$name")!!
            .readBytes().decodeToString()

    @Test
    fun `slot plans fixture parses`() {
        val parsed = json.decodeFromString(SlotPlansResponse.serializer(), fixture("slot_plans.json"))
        assertTrue(parsed.plans.isNotEmpty())
        val raw = parsed.plans.first { it.name == "raw_premium_v1" }
        assertEquals(6, raw.slots.size)
        assertTrue(raw.slots.any { it.id == "spine" && it.archetype == "spine" })
        // Every slot carries its resolved guide object (wo20260822G).
        assertTrue(raw.slots.all { it.guide.title.isNotBlank() || it.guide.key != null })
    }

    @Test
    fun `quality thresholds fixture parses`() {
        val parsed = json.decodeFromString(
            QualityThresholdsResponse.serializer(),
            fixture("quality_thresholds.json"),
        )
        assertEquals("upload_quality_gate_v2", parsed.policyVersion)
        assertTrue(parsed.enabled)
        assertEquals("block", parsed.analysisFailureVerdict)
        assertTrue(parsed.thresholds.containsKey("resolution"))
        assertEquals(800.0, parsed.thresholds["resolution"]!!["minimum_dimension_px"])
    }

    @Test
    fun `guide strings fixture parses`() {
        val parsed = json.decodeFromString(
            GuideStringsCatalog.serializer(),
            fixture("guide_strings.json"),
        )
        assertTrue(parsed.catalogVersion.isNotBlank())
        val frontFlat = parsed.strings["guide.front_flat"]
        assertEquals("Front cover, straight on", frontFlat?.title)
    }

    @Test
    fun `additive unknown fields are tolerated`() {
        val additive = """{"plans":[{"name":"x","version":1,"deprecated":false,
            "brand_new_field":123,
            "slots":[]}]}"""
        val parsed = json.decodeFromString(SlotPlansResponse.serializer(), additive)
        assertEquals(1, parsed.plans.size)
        assertTrue(parsed.plans[0].slots.isEmpty())
    }
}
