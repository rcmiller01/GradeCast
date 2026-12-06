package com.comicgrader.app.upload

import com.comicgrader.app.network.SlotGuide
import com.comicgrader.app.network.SlotPlan
import com.comicgrader.app.network.SlotPlanSlot
import com.comicgrader.app.session.ScanSessionRepository
import com.comicgrader.app.session.ScanSessionState
import kotlinx.coroutines.test.runTest
import okhttp3.OkHttpClient
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.SocketPolicy
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File

/**
 * Work order A: MockWebServer coverage of the canonical
 * POST /grading-pipeline/upload multipart flow. Contract pins: multipart
 * shape (file/comic_id/view/slot_plan/identity/quality_acknowledged), typed
 * error mapping (upload_quality_blocked, view_not_in_slot_plan,
 * conflict_slot_plan), and repository outcome reporting (effectivePlan,
 * intakeClassificationBlocked) exactly as the presign client did.
 */
class GradingPipelineUploaderTest {

    @get:Rule
    val tmp = TemporaryFolder()

    private lateinit var server: MockWebServer
    private lateinit var uploader: GradingPipelineUploader

    @Before
    fun setUp() {
        server = MockWebServer()
        server.start()
        uploader = GradingPipelineUploader.create(server.url("/").toString(), OkHttpClient())
    }

    @After
    fun tearDown() {
        server.shutdown()
    }

    private var fileCounter = 0

    private fun imageFile(name: String = "slot.jpg"): File {
        // TemporaryFolder.newFile refuses duplicate names; uniquify defaults.
        val unique = if (name == "slot.jpg") "slot-${fileCounter++}.jpg" else name
        return tmp.newFile(unique).apply {
            writeBytes(byteArrayOf(0xFF.toByte(), 0xD8.toByte(), 1, 2, 3))
        }
    }

    private fun slot(id: String, order: Int) = SlotPlanSlot(
        id = id,
        archetype = "flat",
        order = order,
        requiredForCapture = true,
        requiredForFinalization = true,
        guideTextKey = "guide.$id",
        guide = SlotGuide(key = "guide.$id", title = id, body = "body for $id"),
    )

    private fun okBody(view: String, plan: String? = null, blocked: Boolean = false): String {
        val planField = plan?.let { ",\"effective_plan\":\"$it\"" } ?: ""
        return """
        {
          "view": "$view",
          "uploaded": true,
          "grading_ready": true,
          "quality_gate": {"verdict": "pass", "failing_checks": []},
          "intake_classification_blocked": $blocked$planField
        }
        """.trimIndent()
    }

    private data class Part(val disposition: String, val body: String) {
        val name: String
            get() = Regex("name=\"([^\"]+)\"").find(disposition)?.groupValues?.get(1)
                ?: error("no name in $disposition")
        val filename: String?
            get() = Regex("filename=\"([^\"]+)\"").find(disposition)?.groupValues?.get(1)
    }

    private fun parseMultipart(request: okhttp3.mockwebserver.RecordedRequest): List<Part> {
        val contentType = request.getHeader("Content-Type") ?: error("no content type")
        val boundary = Regex("boundary=(.+)").find(contentType)?.groupValues?.get(1)
            ?: error("no boundary")
        val raw = request.body.readUtf8()
        // Split on the boundary; first chunk is preamble, last is epilogue.
        return raw.split("--$boundary")
            .filter { it.isNotBlank() && !it.startsWith("--") }
            .map { chunk ->
                val sep = chunk.indexOf("\r\n\r\n")
                val headers = chunk.substring(0, sep)
                val body = chunk.substring(sep + 4).trimEnd('\r', '\n')
                val disposition = headers.lines()
                    .firstOrNull { it.startsWith("Content-Disposition:") }
                    ?: error("no disposition")
                Part(disposition, body)
            }
    }

    @Test
    fun `multipart request matches wire contract shape`() = runTest {
        server.enqueue(MockResponse().setBody(okBody("front_flat", plan = "raw_premium_v1")))

        val result = uploader.uploadSlot(
            slotId = "front_flat",
            filePath = imageFile().absolutePath,
            comicId = "comic-42",
            seriesName = "Amazing Spider-Man",
            issueNumber = "300",
            publisher = "Marvel",
            year = 1963,
            slotPlan = "raw_premium_v1",
            qualityAcknowledged = true,
        )

        assertTrue(result is PipelineSlotResult.Uploaded)
        val recorded = server.takeRequest()
        assertEquals("/grading-pipeline/upload", recorded.path)
        assertEquals("POST", recorded.method)
        assertTrue(recorded.getHeader("Content-Type")!!.startsWith("multipart/form-data"))

        val parts = parseMultipart(recorded).associateBy { it.name }
        assertNotNull(parts["file"])
        assertNotNull(parts["file"]!!.filename)
        assertEquals("comic-42", parts["comic_id"]!!.body)
        assertEquals("front_flat", parts["view"]!!.body)
        assertEquals("raw_premium_v1", parts["slot_plan"]!!.body)
        assertEquals("Amazing Spider-Man", parts["series_name"]!!.body)
        assertEquals("300", parts["issue_number"]!!.body)
        assertEquals("Marvel", parts["publisher"]!!.body)
        assertEquals("1963", parts["year"]!!.body)
        assertEquals("true", parts["quality_acknowledged"]!!.body)
    }

    @Test
    fun `optional fields are omitted when absent`() = runTest {
        server.enqueue(MockResponse().setBody(okBody("back_flat")))

        uploader.uploadSlot(
            slotId = "back_flat",
            filePath = imageFile().absolutePath,
            comicId = "comic-1",
            slotPlan = null,
        )

        val parts = parseMultipart(server.takeRequest()).associateBy { it.name }
        assertEquals(setOf("file", "comic_id", "view"), parts.keys)
    }

    @Test
    fun `quality blocked maps to typed error with failing checks and retake guidance`() = runTest {
        server.enqueue(
            MockResponse().setResponseCode(422).setBody(
                """
                {"detail": {
                  "code": "upload_quality_blocked",
                  "message": "Photo quality is too poor for reliable premium grading. Retake this image.",
                  "view": "front_flat",
                  "verdict": "block",
                  "failing_checks": [{"check": "blur", "detail": "too blurry"}],
                  "retake_guidance": ["Hold the phone steady", "Add more light"]
                }}
                """.trimIndent(),
            ),
        )

        val result = uploader.uploadSlot(
            slotId = "front_flat",
            filePath = imageFile().absolutePath,
            comicId = "comic-1",
            slotPlan = "raw_premium_v1",
        )

        val failed = result as PipelineSlotResult.Failed
        val error = failed.error as PipelineUploadError.QualityBlocked
        assertEquals("front_flat", error.view)
        assertEquals("block", error.verdict)
        assertEquals(1, error.failingChecks.size)
        assertEquals(listOf("Hold the phone steady", "Add more light"), error.retakeGuidance)
    }

    @Test
    fun `view not in slot plan maps to typed error`() = runTest {
        server.enqueue(
            MockResponse().setResponseCode(422).setBody(
                """
                {"detail": {
                  "code": "view_not_in_slot_plan",
                  "message": "View 'spine' is not part of slot plan 'slab_v1'.",
                  "slot_plan": "slab_v1",
                  "allowed_slots": ["front_flat", "back_flat"]
                }}
                """.trimIndent(),
            ),
        )

        val result = uploader.uploadSlot(
            slotId = "spine",
            filePath = imageFile().absolutePath,
            comicId = "comic-1",
            slotPlan = "slab_v1",
        )

        val failed = result as PipelineSlotResult.Failed
        val error = failed.error as PipelineUploadError.ViewNotInSlotPlan
        assertEquals("slab_v1", error.slotPlan)
        assertEquals(listOf("front_flat", "back_flat"), error.allowedSlots)
    }

    @Test
    fun `conflict slot plan maps to typed error`() = runTest {
        server.enqueue(
            MockResponse().setResponseCode(409).setBody(
                """
                {"detail": {
                  "code": "conflict_slot_plan",
                  "message": "Plan already locked.",
                  "declared": "slab_v1",
                  "session": "raw_premium_v1"
                }}
                """.trimIndent(),
            ),
        )

        val result = uploader.uploadSlot(
            slotId = "front_flat",
            filePath = imageFile().absolutePath,
            comicId = "comic-1",
            slotPlan = "slab_v1",
        )

        val failed = result as PipelineSlotResult.Failed
        val error = failed.error as PipelineUploadError.SlotPlanConflict
        assertEquals("slab_v1", error.declared)
        assertEquals("raw_premium_v1", error.session)
    }

    @Test
    fun `400 maps to invalid file and 5xx to http rejected`() = runTest {
        server.enqueue(MockResponse().setResponseCode(400).setBody("{\"detail\":\"Empty file\"}"))
        val bad = uploader.uploadSlot(
            slotId = "front_flat",
            filePath = imageFile().absolutePath,
            comicId = "comic-1",
            slotPlan = null,
        )
        assertTrue((bad as PipelineSlotResult.Failed).error is PipelineUploadError.InvalidFile)

        server.enqueue(MockResponse().setResponseCode(503))
        val flaky = uploader.uploadSlot(
            slotId = "front_flat",
            filePath = imageFile().absolutePath,
            comicId = "comic-1",
            slotPlan = null,
        )
        val err = (flaky as PipelineSlotResult.Failed).error as PipelineUploadError.HttpRejected
        assertEquals(503, err.code)
    }

    @Test
    fun `network failure maps to typed error`() = runTest {
        server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AT_START))
        val result = uploader.uploadSlot(
            slotId = "front_flat",
            filePath = imageFile().absolutePath,
            comicId = "comic-1",
            slotPlan = null,
        )
        assertTrue((result as PipelineSlotResult.Failed).error is PipelineUploadError.NetworkFailure)
    }

    @Test
    fun `missing file fails without a network call`() = runTest {
        val result = uploader.uploadSlot(
            slotId = "front_flat",
            filePath = tmp.root.absolutePath + "/nope.jpg",
            comicId = "comic-1",
            slotPlan = null,
        )
        assertTrue((result as PipelineSlotResult.Failed).error is PipelineUploadError.InvalidFile)
        assertNull(server.requestCount.takeIf { it > 0 })
    }

    @Test
    fun `run stops at first failure and missing accepted files fail closed`() = runTest {
        server.enqueue(MockResponse().setBody(okBody("front_flat")))
        server.enqueue(MockResponse().setResponseCode(422).setBody(
            """{"detail":{"code":"view_not_in_slot_plan","message":"no","slot_plan":"p","allowed_slots":[]}}""",
        ))

        val run = uploader.uploadAcceptedSlots(
            acceptedSlotIds = listOf("front_flat", "back_flat", "spine"),
            filesBySlot = mapOf(
                "front_flat" to imageFile("a.jpg").absolutePath,
                "back_flat" to imageFile("b.jpg").absolutePath,
                // WO-H P1-3: spine has NO file. It must surface as a typed
                // InvalidFile failure, never a silent skip.
            ),
            comicId = "comic-1",
            slotPlan = "raw_premium_v1",
        )

        assertFalse(run.allSucceeded)
        // Every accepted slot maps to an outcome.
        assertEquals(3, run.perSlot.size)
        assertTrue(run.perSlot[0] is PipelineSlotResult.Uploaded)
        val hardFail = run.perSlot[1] as PipelineSlotResult.Failed
        assertTrue(hardFail.error is PipelineUploadError.ViewNotInSlotPlan)
        val missing = run.perSlot[2] as PipelineSlotResult.Failed
        assertTrue(missing.error is PipelineUploadError.InvalidFile)
        assertEquals(2, server.requestCount)
    }

    @Test
    fun `missing file alone fails closed with zero successes reported`() = runTest {
        // WO-H P1-3: a partial set NEVER reports success, even when every
        // present file uploads cleanly.
        server.enqueue(MockResponse().setBody(okBody("front_flat")))
        val run = uploader.uploadAcceptedSlots(
            acceptedSlotIds = listOf("front_flat", "back_flat"),
            filesBySlot = mapOf("front_flat" to imageFile().absolutePath),
            comicId = "comic-1",
            slotPlan = null,
        )
        assertFalse(run.allSucceeded)
        assertEquals(listOf("front_flat", "back_flat"), run.perSlot.map { it.slotId })
        assertTrue(run.perSlot[0] is PipelineSlotResult.Uploaded)
        assertTrue((run.perSlot[1] as PipelineSlotResult.Failed).error is PipelineUploadError.InvalidFile)
    }

    @Test
    fun `exact slot set equality with all uploads reports success`() = runTest {
        server.enqueue(MockResponse().setBody(okBody("front_flat")))
        server.enqueue(MockResponse().setBody(okBody("back_flat")))
        val run = uploader.uploadAcceptedSlots(
            acceptedSlotIds = listOf("front_flat", "back_flat"),
            filesBySlot = mapOf(
                "front_flat" to imageFile().absolutePath,
                "back_flat" to imageFile().absolutePath,
            ),
            comicId = "comic-1",
            slotPlan = null,
        )
        assertTrue(run.allSucceeded)
    }

    @Test
    fun `reports onUploadOutcome with effective plan and intake blocked like the presign client did`() = runTest {
        val repo = ScanSessionRepository()
        val plan = SlotPlan(
            name = "raw_premium_v1",
            version = 1,
            deprecated = false,
            slots = listOf(slot("front_flat", 1), slot("back_flat", 2)),
        )
        repo.start(plan)
        val withRepo = GradingPipelineUploader.create(
            server.url("/").toString(), OkHttpClient(), repo,
        )

        // Response names the same plan: repository stays Capturing.
        server.enqueue(MockResponse().setBody(okBody("front_flat", plan = "raw_premium_v1")))
        withRepo.uploadSlot(
            slotId = "front_flat",
            filePath = imageFile().absolutePath,
            comicId = "comic-1",
            slotPlan = "raw_premium_v1",
        )
        assertTrue(repo.state.value is ScanSessionState.Capturing)

        // intake_classification_blocked transitions to BlockedPendingFormatConfirmation.
        server.enqueue(MockResponse().setBody(okBody("back_flat", blocked = true)))
        withRepo.uploadSlot(
            slotId = "back_flat",
            filePath = imageFile("b.jpg").absolutePath,
            comicId = "comic-1",
            slotPlan = "raw_premium_v1",
        )
        val blocked = repo.state.value as ScanSessionState.BlockedPendingFormatConfirmation
        assertEquals("back_flat", blocked.pendingViewId)
    }

    @Test
    fun `effective plan switch refetches catalog and remaps the repository`() = runTest {
        val repo = ScanSessionRepository()
        val raw = SlotPlan(
            name = "raw_premium_v1",
            version = 1,
            deprecated = false,
            slots = listOf(slot("front_flat", 1), slot("spine", 3)),
        )
        repo.start(raw)
        val withRepo = GradingPipelineUploader.create(
            server.url("/").toString(), OkHttpClient(), repo,
        )

        server.enqueue(MockResponse().setBody(okBody("front_flat", plan = "slab_v1")))
        server.enqueue(
            MockResponse().setBody(
                """{"plans":[
                  {"name":"raw_premium_v1","version":1,"deprecated":false,"slab_switches_to":"slab_v1","slots":[]},
                  {"name":"slab_v1","version":1,"deprecated":false,"slab_switches_to":null,"slots":[
                    {"id":"front_flat","archetype":"flat","order":1,"required_for_capture":true,"required_for_finalization":true,"guide_text_key":"guide.front_flat","guide":{"key":"guide.front_flat","title":"Front","body":"body"}},
                    {"id":"back_flat","archetype":"flat","order":2,"required_for_capture":true,"required_for_finalization":true,"guide_text_key":"guide.back_flat","guide":{"key":"guide.back_flat","title":"Back","body":"body"}}
                  ]}
                ]}""",
            ),
        )

        withRepo.uploadSlot(
            slotId = "front_flat",
            filePath = imageFile().absolutePath,
            comicId = "comic-1",
            slotPlan = "raw_premium_v1",
        )

        val state = repo.state.value as ScanSessionState.Capturing
        assertEquals("slab_v1", state.effectivePlan.name)
        assertEquals(setOf("front_flat", "back_flat"), state.slots.keys)
        // The plan catalog refetch hit the server after the upload.
        assertEquals("/grading-pipeline/upload", server.takeRequest().path)
        assertEquals("/grading-pipeline/slot-plans", server.takeRequest().path)
    }
}
