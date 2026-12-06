package com.comicgrader.app.upload

import com.comicgrader.app.session.ScanSessionRepository
import com.comicgrader.app.session.ScanSessionState
import com.comicgrader.app.session.SlotCaptureState
import kotlinx.coroutines.test.runTest
import okhttp3.OkHttpClient
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.SocketPolicy
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

// Ticket 05: MockWebServer coverage of the presign flow. Contract pins:
// presign request shape, PUT receives the exact bytes, and typed error mapping.
class PresignedUploadClientTest {

    private lateinit var server: MockWebServer
    private lateinit var client: PresignedUploadClient
    private val json = com.comicgrader.app.network.comicGraderJson

    @Before
    fun setUp() {
        server = MockWebServer()
        server.start()
        client = PresignedUploadClient.create(server.url("/").toString(), OkHttpClient())
    }

    @After
    fun tearDown() {
        server.shutdown()
    }

    private fun presignBody(slotId: String): String = """
        {
          "job_id": "job-123",
          "presigned_urls": {
            "$slotId": {
              "url": "${server.url("/fake-bucket/signed-put/$slotId")}",
              "s3_key": "comics/user/job-123/$slotId.jpg",
              "method": "PUT",
              "content_type": "image/jpeg",
              "expires_in": 3600
            }
          },
          "comic_key": "comics/amazing-spider-man/300",
          "required_slots": ["front_flat", "back_flat"],
          "slot_plan": "slab_v1"
        }
    """.trimIndent()

    @Test
    fun `presign request matches wire contract shape`() = runTest {
        server.enqueue(MockResponse().setBody(presignBody("front_flat")))
        server.enqueue(MockResponse().setResponseCode(200))

        val result = client.uploadSlot(
            slotId = "front_flat",
            bytes = byteArrayOf(1, 2, 3),
            comicTitle = "Amazing Spider-Man",
            issueNumber = "300",
            slotPlan = "raw_premium_v1",
            jobId = null,
        )

        assertTrue(result is SlotUploadResult.Uploaded)
        val recorded = server.takeRequest()
        assertEquals("/premium/uploads/presign", recorded.path)
        assertEquals("POST", recorded.method)

        val body = json.parseToJsonElement(recorded.body.readUtf8()) as kotlinx.serialization.json.JsonObject
        // job_id omitted (null) on the first presign of a fresh job.
        assertTrue("job_id" !in body || body["job_id"] == kotlinx.serialization.json.JsonNull)
        assertEquals("\"Amazing Spider-Man\"", body["comic_title"].toString())
        assertEquals("\"300\"", body["issue_number"].toString())
        assertEquals("\"raw_premium_v1\"", body["slot_plan"].toString())
        assertEquals("""["front_flat"]""", body["slots"].toString())
    }

    @Test
    fun `job id from first presign carries to subsequent slots`() = runTest {
        server.enqueue(MockResponse().setBody(presignBody("front_flat")))
        server.enqueue(MockResponse().setResponseCode(200))
        server.enqueue(MockResponse().setBody(presignBody("back_flat")))
        server.enqueue(MockResponse().setResponseCode(200))
        val bytes = mapOf(
            "front_flat" to byteArrayOf(1),
            "back_flat" to byteArrayOf(2),
        )

        val run = client.uploadAcceptedSlots(
            acceptedSlotIds = listOf("front_flat", "back_flat"),
            bytesBySlot = bytes,
            comicTitle = "X",
            issueNumber = "1",
            slotPlan = "raw_premium_v1",
            jobId = null,
        )

        assertTrue("perSlot=$run", run.allSucceeded)
        assertEquals("job-123", run.jobId)
        val first = server.takeRequest()
        val put = server.takeRequest() // front_flat PUT sits between the two presigns
        val second = server.takeRequest()
        assertEquals("PUT", put.method)
        val firstBody = first.body.readUtf8()
        // First presign of a fresh job: either the field is omitted or null,
        // never a stale id.
        assertTrue(
            "unexpected job_id in: $firstBody",
            "\"job_id\":\"job-123\"" !in firstBody,
        )
        val secondBody = second.body.readUtf8()
        assertTrue(secondBody.contains("\"job_id\":\"job-123\""))
    }

    @Test
    fun `put receives the exact captured bytes at the signed url`() = runTest {
        server.enqueue(MockResponse().setBody(presignBody("front_flat")))
        server.enqueue(MockResponse().setResponseCode(200))
        val payload = ByteArray(256) { it.toByte() }

        val result = client.uploadSlot(
            "front_flat", payload, "T", "1", "raw_premium_v1", null,
        )
        assertTrue(result is SlotUploadResult.Uploaded)

        server.takeRequest() // presign
        val put = server.takeRequest()
        assertEquals("PUT", put.method)
        assertEquals("/fake-bucket/signed-put/front_flat", put.path)
        assertEquals("image/jpeg", put.getHeader("Content-Type"))
        assertTrue(payload.contentEquals(put.body.readByteArray()))
    }

    @Test
    fun `presign 4xx maps to PresignRejected`() = runTest {
        server.enqueue(
            MockResponse().setResponseCode(403).setBody("""{"detail":"forbidden"}"""),
        )
        val result = client.uploadSlot(
            "front_flat", byteArrayOf(9), "T", "1", "raw_premium_v1", null,
        )
        val failed = result as SlotUploadResult.Failed
        val err = failed.error as UploadError.PresignRejected
        assertEquals(403, err.code)
        assertTrue(err.bodySnippet!!.contains("forbidden"))
        // The PUT leg must never fire after a rejected presign.
        assertEquals(1, server.requestCount)
    }

    @Test
    fun `put 5xx maps to PutFailed`() = runTest {
        server.enqueue(MockResponse().setBody(presignBody("front_flat")))
        server.enqueue(MockResponse().setResponseCode(503).setBody("upstream unavailable"))
        val result = client.uploadSlot(
            "front_flat", byteArrayOf(9), "T", "1", "raw_premium_v1", null,
        )
        val err = (result as SlotUploadResult.Failed).error as UploadError.PutFailed
        assertEquals(503, err.code)
        assertTrue(err.bodySnippet!!.contains("upstream"))
    }

    @Test
    fun `transport failure on presign maps to NetworkFailure`() = runTest {
        server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AT_START))
        val result = client.uploadSlot(
            "front_flat", byteArrayOf(9), "T", "1", "raw_premium_v1", null,
        )
        val err = (result as SlotUploadResult.Failed).error as UploadError.NetworkFailure
        assertEquals(UploadError.Step.Presign, err.step)
    }

    @Test
    fun `missing url for requested slot maps to MissingPresignedUrl`() = runTest {
        // Server answers with a different slot key than the one requested.
        server.enqueue(MockResponse().setBody(presignBody("some_other_slot")))
        val result = client.uploadSlot(
            "front_flat", byteArrayOf(9), "T", "1", "raw_premium_v1", null,
        )
        val err = (result as SlotUploadResult.Failed).error as UploadError.MissingPresignedUrl
        assertEquals("front_flat", err.slotId)
    }

    @Test
    fun `upload pass stops at first failure`() = runTest {
        server.enqueue(MockResponse().setBody(presignBody("a"))) // ok
        server.enqueue(MockResponse().setResponseCode(200))       // put ok
        server.enqueue(MockResponse().setResponseCode(422))       // presign fails
        val run = client.uploadAcceptedSlots(
            listOf("a", "b"),
            mapOf("a" to byteArrayOf(1), "b" to byteArrayOf(2)),
            "T", "1", "raw_premium_v1", null,
        )
        assertEquals(false, run.allSucceeded)
        assertTrue(run.perSlot[0] is SlotUploadResult.Uploaded)
        assertTrue(run.perSlot[1] is SlotUploadResult.Failed)
        // Presign(a), PUT(a), presign(b) then stop: no PUT for b.
        assertEquals(3, server.requestCount)
    }

    @Test
    fun `successful upload reports outcome into the session repository`() = runTest {
        val repo = ScanSessionRepository()
        repo.start(Fixtures.slabPlan())
        repo.capture("front_flat")
        repo.accept("front_flat")
        // back_flat is also required_for_finalization; accept it so the
        // machine reaches ReadyToSubmit before the upload pass.
        repo.capture("back_flat")
        repo.accept("back_flat")
        val before = repo.state.value
        assertTrue(before is ScanSessionState.ReadyToSubmit)
        assertEquals(SlotCaptureState.Accepted, before.slotsOrEmpty["front_flat"]?.capture)

        val withRepo = PresignedUploadClient.create(server.url("/").toString(), OkHttpClient(), repo)
        server.enqueue(MockResponse().setBody(presignBody("front_flat")))
        server.enqueue(MockResponse().setResponseCode(200))

        val result = withRepo.uploadSlot(
            "front_flat", byteArrayOf(1), "T", "1", "slab_v1", null,
        )
        assertTrue("result=$result", result is SlotUploadResult.Uploaded)
        // onUploadOutcome with no plan change keeps the state machine where it
        // was; the command ran without rejecting (state still ReadyToSubmit).
        assertTrue(repo.state.value is ScanSessionState.ReadyToSubmit)
    }
}

private object Fixtures {
    fun slabPlan(): com.comicgrader.app.network.SlotPlan =
        com.comicgrader.app.network.comicGraderJson.decodeFromString(
            com.comicgrader.app.network.SlotPlan.serializer(),
            """
            {
              "name": "slab_v1",
              "version": 1,
              "deprecated": false,
              "slab_switches_to": null,
              "slots": [
                {
                  "id": "front_flat",
                  "archetype": "flat",
                  "order": 1,
                  "required_for_capture": true,
                  "required_for_finalization": true,
                  "guide_text_key": null,
                  "guide": {"key": "g", "title": "Front cover", "body": "square on", "tip": null}
                },
                {
                  "id": "back_flat",
                  "archetype": "flat",
                  "order": 2,
                  "required_for_capture": true,
                  "required_for_finalization": true,
                  "guide_text_key": null,
                  "guide": {"key": "g2", "title": "Back cover", "body": "square on", "tip": null}
                }
              ]
            }
            """.trimIndent(),
        )
}
