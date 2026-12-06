package com.comicgrader.app.upload

import androidx.test.ext.junit.runners.AndroidJUnit4
import com.comicgrader.app.camera.StockCameraRequest
import com.comicgrader.app.camera.StockCameraRequestStore
import com.comicgrader.app.telemetry.TelemetryEventStore
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json
import okhttp3.OkHttpClient
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.annotation.Config
import java.io.File
import java.security.MessageDigest
import kotlin.test.*

@RunWith(AndroidJUnit4::class)
@Config(sdk=[34])
class StockRecencyUploadTest {
    @Test fun oldAndMissingExifSelectionsUploadAndRetryWithTruthfulTimesAndExactBytes() = runTest {
        for ((capture, legacy) in listOf(null to false, 1_577_872_800_000L to false, 1_577_872_800_000L to true)) {
            val root = kotlin.io.path.createTempDirectory("upload-supplied").toFile()
            val server = MockWebServer()
            try {
                val photo = File(root,"captures/slot_selected_front.jpg").apply { parentFile!!.mkdirs(); writeText("original-supplied-jpeg") }
                val original = photo.readBytes()
                val hash = MessageDigest.getInstance("SHA-256").digest(original).joinToString("") { "%02x".format(it) }
                val receipt = StockCameraRequest("token","client","front_flat",photo.canonicalPath,
                    state="sealed",source=if(legacy) "android_stock_camera_selected_photo" else "android_photo_library",sha256=hash,
                    openedAtMs=if(legacy) 1_577_872_799_000L else null,
                    recencyPolicy=if(legacy) "session_capture_one_hour_v1" else null,
                    captureAtMs=capture, exifCaptureOffset=if(capture == null || legacy) null else "+00:00", selectedAtMs=1_800_000_000_000L)
                File(root,"stock_camera_requests/token.json").apply { parentFile!!.mkdirs(); writeText(Json.encodeToString(receipt)) }
                var uploads = 0
                val bodies = mutableListOf<String>()
                val assetId = java.util.UUID.nameUUIDFromBytes("client:front_flat:$hash".encodeToByteArray())
                server.dispatcher = object : Dispatcher() {
                    override fun dispatch(request: RecordedRequest): MockResponse = when {
                        request.path == "/capture-submissions" -> MockResponse().setBody("""{"submission_id":"s","client_submission_id":"client","state":"draft"}""")
                        request.path!!.contains("/slots/") -> {
                            uploads++
                            bodies += request.body.readUtf8()
                            if(uploads == 1) MockResponse().setResponseCode(503) else MockResponse().setBody("""{"submission_id":"s","asset_id":"a","client_asset_id":"$assetId","slot":"front_flat","revision":1,"byte_size":${photo.length()},"sha256":"$hash","archived_at":"2026-09-12T12:00:00Z"}""")
                        }
                        request.path!!.endsWith("/complete") -> MockResponse().setBody("""{"submission_id":"s","state":"queued","job_id":"j","manifest_sha256":"${"a".repeat(64)}"}""")
                        else -> MockResponse().setResponseCode(404)
                    }
                }
                val useCase = CaptureUploadUseCase.create(server.url("/").toString(),OkHttpClient(),TelemetryEventStore.fromFile(File(root,"events.jsonl")),captureStore=StockCameraRequestStore(root))
                val failed = useCase.uploadFiles(listOf("front_flat"),mapOf("front_flat" to photo.path),"client","GL","36","raw_premium_v2")
                assertFalse(failed.allSucceeded); assertEquals(GradeFailureKind.Transient,failed.failureKind)
                val retried = useCase.uploadFiles(listOf("front_flat"),mapOf("front_flat" to photo.path),"client","GL","36","raw_premium_v2")
                assertTrue(retried.allSucceeded, retried.failureDetail)
                assertEquals(2,uploads)
                for(body in bodies) {
                    assertTrue(body.contains("original-supplied-jpeg"))
                    assertTrue(body.contains(receipt.source))
                    assertEquals(capture != null && !legacy,body.contains("name=\"captured_at\""))
                    if (!legacy) assertTrue(body.contains("\"camera_opened_at_ms\":null"))
                }
                assertContentEquals(original, photo.readBytes())
            } finally { server.shutdown();root.deleteRecursively() }
        }
    }

    @Test fun wrongScanReceiptStopsBeforePhotoUpload() = runTest {
        val root = kotlin.io.path.createTempDirectory("upload-binding").toFile()
        val server = MockWebServer()
        try {
            val photo = File(root,"captures/slot_selected_front.jpg").apply { parentFile!!.mkdirs(); writeText("original") }
            val hash = MessageDigest.getInstance("SHA-256").digest(photo.readBytes()).joinToString("") { "%02x".format(it) }
            val receipt = StockCameraRequest("token","another_scan","front_flat",photo.canonicalPath,state="sealed",sha256=hash)
            File(root,"stock_camera_requests/token.json").apply { parentFile!!.mkdirs(); writeText(Json.encodeToString(receipt)) }
            server.enqueue(MockResponse().setBody("""{"submission_id":"s","client_submission_id":"client","state":"draft"}"""))
            val useCase = CaptureUploadUseCase.create(server.url("/").toString(),OkHttpClient(),TelemetryEventStore.fromFile(File(root,"events.jsonl")),captureStore=StockCameraRequestStore(root))
            val result = useCase.uploadFiles(listOf("front_flat"),mapOf("front_flat" to photo.path),"client","GL","36","raw_premium_v2")
            assertFalse(result.allSucceeded)
            assertTrue(result.failureDetail.orEmpty().contains("different scan"))
            assertEquals(1, server.requestCount)
        } finally { server.shutdown();root.deleteRecursively() }
    }
}
