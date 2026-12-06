package com.comicgrader.app.ui.capture

import android.accessibilityservice.AccessibilityServiceInfo
import android.content.ContentValues
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Rect
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.os.Build
import android.os.SystemClock
import android.provider.MediaStore
import android.view.accessibility.AccessibilityNodeInfo
import androidx.test.core.app.ActivityScenario
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.comicgrader.app.BuildConfig
import com.comicgrader.app.MainActivity
import com.comicgrader.app.camera.StockCameraRequestStore
import com.comicgrader.app.jobs.sha256
import com.comicgrader.app.session.PreSubmissionScanStore
import com.comicgrader.app.session.SlotCaptureState
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith
import java.io.File

/** Real ActivityResult launcher + Android system photo picker, never a mocked callback.
 * External runner force-stops between phases. All images are generated on this disposable emulator.
 * The local config-only server rejects submission; this test never confirms Submit.
 */
@RunWith(AndroidJUnit4::class)
class RealPhotoPickerInstrumentedTest {
    private val instrumentation = InstrumentationRegistry.getInstrumentation()
    private val context = instrumentation.targetContext
    private val automation = instrumentation.uiAutomation
    private val output get() = File(context.filesDir, "real_picker_acceptance").apply { mkdirs() }
    private val slots = listOf("front_flat", "front_angled", "back_flat", "back_angled", "centerfold")
    private val phase get() = InstrumentationRegistry.getArguments().getString("pickerPhase")!!.toInt()
    private val expectedFile get() = File(output, "expected.json")

    private fun nodes(): List<AccessibilityNodeInfo> {
        val result = mutableListOf<AccessibilityNodeInfo>()
        fun visit(node: AccessibilityNodeInfo?) {
            if (node == null) return
            result.add(node)
            repeat(node.childCount) { visit(node.getChild(it)) }
        }
        visit(automation.rootInActiveWindow)
        return result
    }
    private fun dump(): String = nodes().joinToString("\n") {
        "${it.packageName} | ${it.viewIdResourceName} | ${it.className} | ${it.text} | ${it.contentDescription} | enabled=${it.isEnabled} clickable=${it.isClickable}"
    }
    private fun waitFor(reason: String, predicate: () -> Boolean) {
        val until = SystemClock.elapsedRealtime() + 20_000
        while (!predicate() && SystemClock.elapsedRealtime() < until) SystemClock.sleep(100)
        assertTrue("$reason\n${dump()}", predicate())
    }
    private fun awaitText(text: String) = waitFor("Missing $text") { nodes().any { it.text?.toString() == text } }
    private fun clickNode(node: AccessibilityNodeInfo) {
        var target: AccessibilityNodeInfo? = node
        while (target != null) {
            if (target.isClickable && target.isEnabled) {
                assertTrue(target.performAction(AccessibilityNodeInfo.ACTION_CLICK)); return
            }
            target = target.parent
        }
        fail("No enabled action: $node")
    }
    private fun click(text: String) {
        awaitText(text)
        val candidates = nodes().filter { it.text?.toString() == text }
        for (candidate in candidates) {
            var target: AccessibilityNodeInfo? = candidate
            while (target != null) {
                if (target.isClickable && target.isEnabled) { clickNode(target); return }
                target = target.parent
            }
        }
        fail("No enabled text action: $text\n${dump()}")
    }
    private fun screenshot(name: String) {
        File(output, "$phase-$name.nodes.txt").writeText(dump())
        File(context.filesDir, "telemetry/acquisition_events.json").takeIf { it.isFile }?.copyTo(File(output, "$phase-$name.events.json"), overwrite = true)
        for (directory in listOf("capture_sessions", "stock_camera_requests")) {
            File(context.filesDir, directory).listFiles().orEmpty().filter { it.extension == "json" }.forEach { source ->
                source.copyTo(File(output, "$phase-$name-$directory-${source.name}"), overwrite = true)
            }
        }
        automation.takeScreenshot()?.let { bitmap ->
            File(output, "$phase-$name.png").outputStream().use { assertTrue(bitmap.compress(Bitmap.CompressFormat.PNG, 100, it)) }
            bitmap.recycle()
        } ?: fail("Screenshot unavailable")
    }
    private fun record() = (PreSubmissionScanStore.fromContext(context).restoreEditable()
        as PreSubmissionScanStore.RestoreResult.Restored).record
    private fun verifyAccepted(count: Int) {
        val expected = JSONObject(expectedFile.readText())
        val record = record()
        assertEquals(expected.getString("recordName"), record.recordName)
        assertEquals("five_view_acquisition_v1", record.effectivePlan.name)
        assertEquals(slots, record.slots.map { it.slotId })
        assertEquals(count, record.slots.count { it.capture == SlotCaptureState.Accepted })
        slots.take(count).forEach { slotId ->
            val slot = record.slots.first { it.slotId == slotId }
            assertEquals(SlotCaptureState.Accepted, slot.capture)
            val evidence = requireNotNull(slot.evidence)
            val original = File(evidence.canonicalPath)
            val hash = expected.getJSONObject(slotId).getString("sha256")
            assertEquals(hash, original.sha256())
            original.copyTo(File(output, "retained-$slotId.jpg"), overwrite = true)
            assertEquals(hash, evidence.sha256)
            assertEquals(expected.getJSONObject(slotId).getLong("size"), original.length())
            val receipt = requireNotNull(StockCameraRequestStore(context.filesDir).receiptFor(original, hash))
            assertEquals(record.recordName, receipt.recordName)
            assertEquals(slotId, receipt.slotId)
            assertEquals("android_photo_library", receipt.source)
            assertNotNull(receipt.selectedAtMs)
            assertNull(receipt.captureAtMs)
            assertNull(receipt.openedAtMs)
            assertNull(receipt.cameraReturnedAtMs)
            assertPhotoPixels("${slotId.replace('_', ' ')} photo", File(output, "$slotId-0.jpg"))
        }
    }
    private fun seed(slot: String, variant: Int = 0): String {
        val bitmap = Bitmap.createBitmap(900, 1200, Bitmap.Config.ARGB_8888)
        val canvas = Canvas(bitmap)
        canvas.drawColor(Color.rgb(40 + phase * 25, 65 + variant * 80, 130))
        val paint = Paint().apply { color = Color.WHITE; textSize = 55f }
        canvas.drawRect(60f, 60f, 840f, 100f, paint)
        canvas.drawText("SYNTHETIC TEST", 65f, 280f, paint)
        canvas.drawText(slot, 65f, 430f, paint)
        canvas.drawText("variant $variant", 65f, 600f, paint)
        val file = File(output, "$slot-$variant.jpg")
        file.outputStream().use { assertTrue(bitmap.compress(Bitmap.CompressFormat.JPEG, 95, it)) }
        bitmap.recycle()
        val values = ContentValues().apply {
            put(MediaStore.Images.Media.DISPLAY_NAME, "cg_synthetic_${slot}_${variant}.jpg")
            put(MediaStore.Images.Media.MIME_TYPE, "image/jpeg")
            put(MediaStore.Images.Media.RELATIVE_PATH, "Pictures/CGSyntheticAcceptance")
            put(MediaStore.Images.Media.DATE_TAKEN, System.currentTimeMillis())
            put(MediaStore.Images.Media.IS_PENDING, 1)
        }
        val uri = requireNotNull(context.contentResolver.insert(MediaStore.Images.Media.EXTERNAL_CONTENT_URI, values))
        context.contentResolver.openOutputStream(uri)!!.use { it.write(file.readBytes()) }
        values.clear(); values.put(MediaStore.Images.Media.IS_PENDING, 0)
        assertEquals(1, context.contentResolver.update(uri, values, null, null))
        val delivered = context.contentResolver.openInputStream(uri)!!.use { it.readBytes() }
        assertArrayEquals(file.readBytes(), delivered)
        File(output, "$slot-$variant.mediastore.json").writeText(JSONObject().put("uri", uri.toString()).put("sha256", file.sha256()).put("size", delivered.size).toString(2))
        return file.sha256()
    }
    private fun launchPicker(name: String) {
        click("Select photo")
        waitFor("System picker did not open") { nodes().any { it.packageName?.toString()?.contains("providers.media") == true } }
        screenshot(name)
    }
    private fun assertPhotoPixels(description: String, file: File) {
        waitFor("Missing image $description") { nodes().any { it.contentDescription?.toString() == description } }
        val source = BitmapFactory.decodeFile(file.path)
        val expectedColor = source.getPixel(450, 1000)
        source.recycle()
        var matching = 0
        waitFor("Actual $description pixels do not match ${file.name}") {
            val bounds = Rect()
            nodes().first { it.contentDescription?.toString() == description }.getBoundsInScreen(bounds)
            val screen = requireNotNull(automation.takeScreenshot())
            matching = 0
            for (x in 1..4) for (y in 1..4) {
                val actual = screen.getPixel(bounds.left + bounds.width() * x / 5, bounds.top + bounds.height() * y / 5)
                if (kotlin.math.abs(Color.red(expectedColor) - Color.red(actual)) < 8 &&
                    kotlin.math.abs(Color.green(expectedColor) - Color.green(actual)) < 8 &&
                    kotlin.math.abs(Color.blue(expectedColor) - Color.blue(actual)) < 8) matching++
            }
            screen.recycle()
            matching >= 8
        }
        File(output, "$phase-pixel-checks.jsonl").appendText(JSONObject().put("description", description)
            .put("source", file.name).put("sourceBackgroundRgb", expectedColor).put("matchingSamples", matching)
            .put("totalSamples", 16).toString() + "\n")
    }
    private fun selectNewest(name: String) {
        launchPicker(name)
        waitFor("No system picker image thumbnail") {
            nodes().any { it.viewIdResourceName?.endsWith("/icon_thumbnail") == true }
        }
        clickNode(nodes().first { it.viewIdResourceName?.endsWith("/icon_thumbnail") == true })
        awaitText("Review selected photo")
        waitFor("Selected image did not render") { nodes().any { it.contentDescription?.toString() == "Captured comic photo" } }
        assertPhotoPixels("Captured comic photo", File(output, "${slots[phase]}-${if (name == "retake-picker") 1 else 0}.jpg"))
        screenshot("$name-review")
    }
    @Test fun actualPickerPhaseWithDurableAcceptedBytes() {
        check(BuildConfig.DEBUG && BuildConfig.ALLOW_DEV_AUTH)
        check(BuildConfig.SERVER_BASE_URL == "http://127.0.0.1:18783/")
        check(Build.FINGERPRINT.startsWith("google/sdk_gphone") || Build.FINGERPRINT.contains("generic"))
        check(phase in 0..5)
        automation.serviceInfo = automation.serviceInfo.apply { flags = flags or AccessibilityServiceInfo.FLAG_REPORT_VIEW_IDS }
        try {
            ActivityScenario.launch(MainActivity::class.java).use {
                click("Capture")
                if (phase == 0) {
                    waitFor("Scan plan did not become visible") {
                        if (nodes().any { it.text?.toString() == "five_view_acquisition_v1" }) true
                        else {
                            nodes().firstOrNull { it.isScrollable }
                                ?.performAction(AccessibilityNodeInfo.ACTION_SCROLL_FORWARD)
                            false
                        }
                    }
                    click("five_view_acquisition_v1")
                    waitFor("Plan was not persisted") { PreSubmissionScanStore.fromContext(context).restoreEditable() is PreSubmissionScanStore.RestoreResult.Restored }
                    expectedFile.writeText(JSONObject().put("recordName", record().recordName).toString(2))
                }
                awaitText(if (phase == 5) "Submit scan" else "Select photo")
                verifyAccepted(phase)
                screenshot("restored")
                if (phase == 5) {
                    assertEquals(PreSubmissionScanStore.Lifecycle.READY, record().lifecycle)
                    click("Submit scan"); awaitText("Submit this comic?")
                    screenshot("confirmation")
                    click("Keep reviewing"); awaitText("Submit scan")
                    verifyAccepted(5)
                } else {
                    val slot = slots[phase]
                    assertEquals(slot, record().selectedSlotId)
                    if (phase == 1) {
                        seed(slot, 1); selectNewest("retake-picker")
                        click("Retake"); awaitText("Select photo")
                        verifyAccepted(phase)
                        assertEquals(SlotCaptureState.Empty, record().slots[phase].capture)
                        launchPicker("cancel-picker")
                        clickNode(nodes().first { it.contentDescription?.toString() == "Cancel" })
                        awaitText("Select photo")
                        waitFor("Cancelled journal not cleared") { StockCameraRequestStore(context.filesDir).read() == null }
                        verifyAccepted(phase)
                    }
                    val hash = seed(slot)
                    val expected = JSONObject(expectedFile.readText())
                    expected.put(slot, JSONObject().put("sha256", hash).put("size", File(output, "$slot-0.jpg").length()))
                    expectedFile.writeText(expected.toString(2))
                    selectNewest("select-picker")
                    assertEquals(hash, record().slots[phase].evidence!!.sha256)
                    click("Accept")
                    waitFor("Accepted slot not durable") { record().slots[phase].capture == SlotCaptureState.Accepted }
                    verifyAccepted(phase + 1)
                    screenshot("accepted")
                }
                File(output, "$phase-PASS.json").writeText(JSONObject().put("phase", phase).put("accepted", if (phase == 5) 5 else phase + 1).put("recordName", record().recordName).toString(2))
            }
        } finally { screenshot("final") }
    }
}
