package com.comicgrader.app.camera

import android.graphics.Bitmap
import android.media.ExifInterface
import androidx.test.ext.junit.runners.AndroidJUnit4
import java.io.File
import kotlin.test.*
import org.junit.runner.RunWith
import org.robolectric.annotation.Config

@RunWith(AndroidJUnit4::class)
@Config(sdk = [34])
class StockCameraRequestStoreTest {
    private lateinit var root: File
    private lateinit var store: StockCameraRequestStore

    @BeforeTest fun setup() {
        root = kotlin.io.path.createTempDirectory("stock-camera").toFile()
        store = StockCameraRequestStore(root, CaptureFileDurability {})
    }
    @AfterTest fun cleanup() { root.deleteRecursively() }
    private fun target(name: String = "slot_front_flat_1.jpg") = File(root, "captures/$name")
    private fun jpeg(file: File, orientation: Boolean = true) {
        file.outputStream().use { Bitmap.createBitmap(120, 160, Bitmap.Config.ARGB_8888).compress(Bitmap.CompressFormat.JPEG, 95, it) }
        if (orientation) ExifInterface(file.path).apply {
            setAttribute(ExifInterface.TAG_ORIENTATION, "1"); setAttribute(ExifInterface.TAG_DATETIME_ORIGINAL, java.time.LocalDateTime.now().format(java.time.format.DateTimeFormatter.ofPattern("yyyy:MM:dd HH:mm:ss"))); saveAttributes()
        }
    }

    @Test fun requestSurvivesRecreationAndOldReturnCannotCompleteAnotherAttempt() {
        val first = store.begin("scan_one", "front_flat", target())
        assertEquals(first, StockCameraRequestStore(root).read())
        assertFailsWith<IllegalStateException> { store.begin("scan_one", "back_flat", target("slot_back_flat_1.jpg")) }
        store.clear(first.token, "cancelled_by_user")
        val second = store.begin("scan_two", "front_flat", target("slot_front_flat_2.jpg"))
        assertNull(store.result(first.token, true))
        assertEquals(second, store.read())
        assertEquals("returned", store.result(second.token, true)?.state)
        assertNull(store.result(second.token, true))
    }

    @Test fun doesNotOverwriteAnOriginalOrAllowEscapingCaptureRoot() {
        val path = target(); path.parentFile!!.mkdirs(); path.writeText("original")
        assertFailsWith<IllegalStateException> { store.begin("scan", "front_flat", path) }
        assertEquals("original", path.readText())
        assertFailsWith<IllegalArgumentException> { store.begin("scan", "front_flat", File(root, "slot_secret.jpg")) }
        assertFailsWith<IllegalArgumentException> { store.begin("scan", "front_flat", File(root, "captures/../slot_secret.jpg")) }
    }

    @Test fun retakePlanAssetFolderIsCaptureStorageButNothingWiderIs() {
        // Retakes write into their plan's own asset folder (RetakePlanStore.captureDir).
        val retake = File(root, "retake_plans_v1/assets/plan-1/slot_selected_centerfold_1.jpg")
        retake.parentFile!!.mkdirs()
        val request = store.begin("retake", "centerfold", retake, suppliedPhoto = true)
        assertEquals(retake.canonicalPath, StockCameraRequestStore(root).read()?.path)
        store.clear(request.token, "cancelled")
        assertFailsWith<IllegalArgumentException> { store.begin("r", "centerfold", File(root, "retake_plans_v1/slot_x.jpg")) }
        assertFailsWith<IllegalArgumentException> { store.begin("r", "centerfold", File(root, "retake_plans_v1/assets/slot_x.jpg")) }
        assertFailsWith<IllegalArgumentException> { store.begin("r", "centerfold", File(root, "retake_plans_v1/assets/plan-1/deeper/slot_x.jpg")) }
        assertFailsWith<IllegalArgumentException> { store.begin("r", "centerfold", File(root, "retake_plans_v1/assets/plan-1/../../../slot_x.jpg")) }
    }

    @Test fun cancelledOutputIsRetainedButCannotBeSealedOrAccepted() {
        val first = store.begin("scan", "front_flat", target()); jpeg(target())
        val bytes = target().readBytes()
        val cancelled = assertNotNull(store.result(first.token, false))
        assertFailsWith<IllegalStateException> { store.seal(cancelled) }
        store.clear(first.token, "cancelled")
        assertNull(store.read()); assertContentEquals(bytes, target().readBytes())
    }

    @Test fun sealsExactReturnedBytesAndRetainsReceiptAfterAcknowledgment() {
        val first = store.begin("scan", "front_flat", target()); jpeg(target())
        val bytes = target().readBytes()
        val returned = assertNotNull(store.result(first.token, true))
        assertEquals(120, store.seal(returned).rawWidth)
        assertContentEquals(bytes, target().readBytes())
        store.clear(first.token, "bound")
        assertNull(store.read())
        val receipt = File(root, "stock_camera_requests/${first.token}.json").readText()
        assertTrue(receipt.contains("sha256")); assertTrue(receipt.contains("android_photo_library"))
    }

    @Test fun unchangedSealReplayKeepsOriginalReceiptAndImageBytes() {
        val request = store.begin("scan", "front_flat", target(), suppliedPhoto = true)
        jpeg(target(), orientation = false)
        val returned = assertNotNull(store.result(request.token, true))
        val expected = store.seal(returned)
        val imageBytes = target().readBytes()
        val receipt = File(root, "stock_camera_requests/${request.token}.json")
        val receiptBytes = receipt.readBytes()
        val restored = StockCameraRequestStore(root, CaptureFileDurability {})
        assertEquals(expected, restored.seal(returned))
        assertContentEquals(imageBytes, target().readBytes())
        assertContentEquals(receiptBytes, receipt.readBytes())
    }

    @Test fun changedValidJpegCannotReplaceSealedHashDuringReplayOrFailureCleanup() {
        val request = store.begin("scan", "front_flat", target(), suppliedPhoto = true)
        jpeg(target(), orientation = false)
        val returned = assertNotNull(store.result(request.token, true))
        store.seal(returned)
        val receipt = File(root, "stock_camera_requests/${request.token}.json")
        val receiptBytes = receipt.readBytes()
        ExifInterface(target().path).apply {
            setAttribute(ExifInterface.TAG_IMAGE_DESCRIPTION, "changed after sealing")
            saveAttributes()
        }
        val changedBytes = target().readBytes()
        val restored = StockCameraRequestStore(root, CaptureFileDurability {})
        val failure = assertFailsWith<IllegalArgumentException> { restored.seal(returned) }
        assertTrue(failure.message.orEmpty().contains("changed after selection"))
        assertContentEquals(receiptBytes, receipt.readBytes())
        assertEquals(returned, restored.read())
        restored.clear(request.token, "validation_failed")
        assertNull(restored.read())
        assertContentEquals(receiptBytes, receipt.readBytes())
        assertContentEquals(changedBytes, target().readBytes())
    }

    @Test fun invalidReturnFailsAndMissingOrientationIsPreserved() {
        val first = store.begin("scan", "front_flat", target()); target().writeText("not a photo")
        val returned = assertNotNull(store.result(first.token, true))
        assertFails { store.seal(returned) }; assertEquals("not a photo", target().readText())
        jpeg(target(), orientation = false)
        val bytes = target().readBytes()
        assertEquals(ExifInterface.ORIENTATION_NORMAL, store.seal(returned).exifOrientation)
        assertContentEquals(bytes, target().readBytes())
    }

    @Test fun durabilityFailureRetainsUnboundPhotoAndPendingRequest() {
        val first = store.begin("scan", "front_flat", target()); jpeg(target())
        val returned = assertNotNull(store.result(first.token, true))
        val broken = StockCameraRequestStore(root, CaptureFileDurability { error("disk failure") })
        assertFails { broken.seal(returned) }
        assertEquals(returned, broken.read()); assertTrue(target().exists())
    }
    @Test fun oldPhotoIsAcceptedAndUnknownTimezoneIsNotInvented() {
        val first = store.begin("scan", "front_flat", target(), suppliedPhoto = true)
        val old = File(root, "old.jpg"); jpeg(old)
        ExifInterface(old.path).apply { setAttribute(ExifInterface.TAG_DATETIME_ORIGINAL, "2020:01:01 10:00:00"); saveAttributes() }
        val selected = old.inputStream().use { store.selectOriginal(first.token, it) }
        assertNull(selected.captureAtMs)
        assertNull(selected.openedAtMs)
        assertNull(selected.cameraReturnedAtMs)
        assertEquals("android_photo_library", selected.source)
        assertContentEquals(old.readBytes(), target().readBytes())
        store.seal(assertNotNull(store.result(first.token, true)))
    }
    @Test fun missingExifSelectionRecoversAfterRecreationWithoutMutation() {
        val first = store.begin("scan", "front_flat", target(), suppliedPhoto = true)
        val original = File(root, "no_exif.jpg"); jpeg(original, orientation = false)
        original.inputStream().use { store.selectOriginal(first.token, it) }
        val restored = StockCameraRequestStore(root, CaptureFileDurability {})
        val returned = assertNotNull(restored.recoverSelectedResult())
        assertNull(returned.captureAtMs)
        restored.seal(returned)
        assertContentEquals(original.readBytes(), target().readBytes())
    }
    @Test fun movedOriginalRecoversBeforeSelectionTimestampWasJournaled() {
        val request = store.begin("scan", "front_flat", target(), suppliedPhoto = true)
        // Models the durable target after move but before the pending journal update.
        jpeg(target(), orientation = false)
        val original = target().readBytes()
        var synced = false
        val restored = StockCameraRequestStore(root, CaptureFileDurability { synced = true })
        val recovered = assertNotNull(restored.recoverSelectedResult())
        assertTrue(synced)
        assertEquals(request.token, recovered.token)
        assertEquals(request.recordName, recovered.recordName)
        assertEquals(request.slotId, recovered.slotId)
        assertEquals("returned", recovered.state)
        assertNull(recovered.selectedAtMs)
        assertNull(recovered.captureAtMs)
        assertNull(recovered.openedAtMs)
        assertContentEquals(original, target().readBytes())
        restored.seal(recovered)
        assertContentEquals(original, target().readBytes())
        assertNull(restored.recoverSelectedResult())
    }

    @Test fun invalidOrMissingMovedOriginalCannotRecoverAsSuccessfulSelection() {
        val request = store.begin("scan", "front_flat", target(), suppliedPhoto = true)
        assertNull(store.recoverSelectedResult())
        assertEquals(request, store.read())
        target().writeText("not a JPEG")
        assertFails { store.recoverSelectedResult() }
        assertEquals(request, store.read())
        assertEquals("not a JPEG", target().readText())
    }

    @Test fun movedOriginalDurabilityFailureRetainsPendingRequestAndBytes() {
        val request = store.begin("scan", "front_flat", target(), suppliedPhoto = true)
        jpeg(target(), orientation = false)
        val original = target().readBytes()
        val broken = StockCameraRequestStore(root, CaptureFileDurability { error("disk failure") })
        assertFailsWith<IllegalStateException> { broken.recoverSelectedResult() }
        assertEquals(request, broken.read())
        assertContentEquals(original, target().readBytes())
    }

    @Test fun selectionRecoversAfterCrashBeforeActivityReturn() {
        val request = store.begin("scan", "front_angled", target())
        store.cameraReturned(request.token)
        val original = File(root, "original.jpg"); jpeg(original)
        original.inputStream().use { store.selectOriginal(request.token, it) }
        val restored = StockCameraRequestStore(root, CaptureFileDurability {})
        val recovered = assertNotNull(restored.recoverSelectedResult())
        assertEquals("returned", recovered.state)
        restored.seal(recovered)
        assertContentEquals(original.readBytes(), target().readBytes())
        assertNull(restored.recoverSelectedResult())
    }

    @Test fun selectedOriginalIntegrityStillVerifiedAfterAnHour() {
        var now = System.currentTimeMillis()
        val timed = StockCameraRequestStore(root, CaptureFileDurability {}, { now })
        val request = timed.begin("scan", "front_flat", target()); timed.cameraReturned(request.token)
        val source = File(root, "original.jpg"); jpeg(source)
        source.inputStream().use { timed.selectOriginal(request.token, it) }
        assertContentEquals(source.readBytes(), target().readBytes())
        val returned = assertNotNull(timed.result(request.token, true)); timed.seal(returned)
        val hash = java.security.MessageDigest.getInstance("SHA-256").digest(target().readBytes()).joinToString("") { "%02x".format(it) }
        val receipt = assertNotNull(timed.receiptFor(target(), hash))
        now += CaptureRecency.MAX_AGE_MS + 2000
        assertEquals(receipt, timed.receiptFor(target(), hash)); assertTrue(target().exists())
        assertFailsWith<IllegalArgumentException> { timed.receiptFor(target(), "changed") }
    }

}
