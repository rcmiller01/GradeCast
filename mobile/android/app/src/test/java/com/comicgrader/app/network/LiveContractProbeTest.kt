package com.comicgrader.app.network

import java.util.concurrent.TimeUnit
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import okhttp3.OkHttpClient
import okhttp3.Request
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Test

// WO-C finding 2: live contract drift probe. FixtureDriftTest can only prove
// the checked-in fixtures match the checked-in OpenAPI snapshot; it can never
// see a backend that has already drifted. This test closes that gap where a
// backend is actually running.
//
// SCOPING (honest, not silent): the probe is gated on a reachable backend
// URL supplied via the CG_BACKEND_URL environment variable or system
// property. When neither is set, or the backend is unreachable, every test in
// this class SKIPS via JUnit assumptions. CI without a running backend gets
// fixture-level checks only (FixtureDriftTest). The full live gate runs where
// a backend is available, e.g. pre-merge locally:
//
//   cd mobile/android && CG_BACKEND_URL=http://10.0.2.2:5030/ \
//     ./gradlew :app:testDebugUnitTest --tests 'com.comicgrader.app.network.LiveContractProbeTest'
//
// (From the host Mac against a local backend, use http://localhost:5030/.)
class LiveContractProbeTest {

    private val baseUrl: String? by lazy {
        System.getenv("CG_BACKEND_URL") ?: System.getProperty("CG_BACKEND_URL")
    }

    private val json = comicGraderJson

    private val client: OkHttpClient = OkHttpClient.Builder()
        .connectTimeout(5, TimeUnit.SECONDS)
        .readTimeout(10, TimeUnit.SECONDS)
        .build()

    private val configPaths = listOf(
        "/grading-pipeline/slot-plans",
        "/grading-pipeline/guide-strings",
        "/quality/thresholds",
    )

    // Pinned fields per mobile/wire_contract_v1.md; dot notation, [] walks
    // every element of an array. Mirrors FixtureDriftTest's pins so a pin
    // added there is checked live here too.
    private val slotPlanPins = listOf(
        "plans",
        "plans[].name",
        "plans[].version",
        "plans[].deprecated",
        "plans[].slots",
        "plans[].slots[].id",
        "plans[].slots[].archetype",
        "plans[].slots[].order",
        "plans[].slots[].required_for_capture",
        "plans[].slots[].required_for_finalization",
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

    private fun requireBackend(): String {
        val url = baseUrl
        assumeTrue("CG_BACKEND_URL not set; live probe skipped", !url.isNullOrBlank())
        return url!!.trimEnd('/')
    }

    private fun getJson(base: String, path: String): JsonObject {
        val response = client.newCall(
            Request.Builder().url("$base$path").get().build(),
        ).execute()
        response.use {
            assertTrue("GET $path returned HTTP ${it.code}", it.isSuccessful)
            return json.parseToJsonElement(it.body!!.string()).jsonObject
        }
    }

    @Test
    fun `live openapi spec still declares the three config paths`() {
        val base = requireBackend()
        val spec = getJson(base, "/openapi.json")
        val paths = spec["paths"]?.jsonObject
            ?: throw AssertionError("live /openapi.json has no paths object")
        for (path in configPaths) {
            assertNotNull("missing live OpenAPI path $path", paths[path])
            assertTrue(
                "live path $path lost its GET operation",
                paths[path]!!.jsonObject.containsKey("get"),
            )
        }
    }

    @Test
    fun `live slot plans endpoint still carries all pinned fields`() {
        val base = requireBackend()
        assertPinnedFieldsPresent(getJson(base, "/grading-pipeline/slot-plans"), slotPlanPins)
    }

    @Test
    fun `live thresholds endpoint still carries all pinned fields`() {
        val base = requireBackend()
        val body = getJson(base, "/quality/thresholds")
        assertPinnedFieldsPresent(body, thresholdsPins)
        assertEquals(
            "quality gate policy_version drifted on the live backend",
            "upload_quality_gate_v5_cover_boundary",
            body["policy_version"]!!.jsonPrimitive.content,
        )
        // Field presence alone does not protect the installed Android client:
        // booleans in the numeric threshold map block the entire bootstrap.
        val parsed = json.decodeFromString(QualityThresholdsResponse.serializer(), body.toString())
        assertTrue(parsed.thresholds["skew"]!!.containsKey("mild_degrees"))
    }

    @Test
    fun `live guide strings endpoint still carries all pinned fields`() {
        val base = requireBackend()
        val body = getJson(base, "/grading-pipeline/guide-strings")
        assertPinnedFieldsPresent(body, guideStringsPins)
        val strings = body["strings"]!!.jsonObject
        assertTrue(
            "live guide strings catalog dropped guide.front_flat",
            strings.containsKey("guide.front_flat"),
        )
    }

    private fun assertPinnedFieldsPresent(root: JsonObject, pins: List<String>) {
        val missing = mutableListOf<String>()
        for (pin in pins) {
            if (!resolvePin(root, pin.split("."))) missing.add(pin)
        }
        assertTrue("pinned wire fields missing from LIVE backend: $missing", missing.isEmpty())
    }

    private fun resolvePin(node: kotlinx.serialization.json.JsonElement, parts: List<String>): Boolean {
        if (parts.isEmpty()) return true
        val head = parts.first()
        val tail = parts.drop(1)
        return when {
            node is JsonObject && head.endsWith("[]") -> {
                val arr = node[head.removeSuffix("[]")]
                arr is kotlinx.serialization.json.JsonArray &&
                    arr.isNotEmpty() &&
                    arr.all { resolvePin(it, tail) }
            }
            node is JsonObject ->
                node.containsKey(head) && resolvePin(node.getValue(head), tail)
            else -> false
        }
    }
}
