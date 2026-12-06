package com.comicgrader.app.session

import android.os.Process
import android.util.AtomicFile
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.comicgrader.app.network.SlotGuide
import com.comicgrader.app.network.SlotPlan
import com.comicgrader.app.network.SlotPlanSlot
import java.io.File
import java.io.FileInputStream
import java.io.FileOutputStream
import java.util.Properties
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Test
import org.junit.runner.RunWith

/**
 * Opt-in, three-invocation process-death gate. It uses only synthetic JPEG
 * marker bytes in an isolated app-private UUID subtree. Run seed, force-stop
 * the target package, then resume, force-stop, then verify-ready with the
 * same `-e b5ScanToken <UUID>` argument and phase argument.
 */
@RunWith(AndroidJUnit4::class)
class PreSubmissionScanPersistenceInstrumentedTest {
    private val context = InstrumentationRegistry.getInstrumentation().targetContext

    @Test
    fun seedAcceptedFrontBeforeProcessDeath() {
        assumePhase("seed")
        val root = root()
        assertTrue(!root.exists() && root.mkdirs())
        val store = store(root)
        val record = store.start(plan(), "front_flat")
        val image = image(root, "front_flat")
        val evidence = store.evidenceForNativeCapture(image)
        store.checkpoint(
            record.recordName, plan(), plan(), "back_flat",
            listOf(
                PreSubmissionScanStore.PersistedSlot("front_flat", SlotCaptureState.Accepted, 1, evidence),
                PreSubmissionScanStore.PersistedSlot("back_flat", SlotCaptureState.Empty),
            ),
            PreSubmissionScanStore.Lifecycle.CAPTURING,
        )
        receipt(root).write(
            Properties().apply {
                setProperty("pid_seed", Process.myPid().toString())
                setProperty("record", record.recordName)
                setProperty("front_hash", evidence.sha256)
            },
        )
    }

    @Test
    fun resumeAndFinishSecondSlotAfterForceStop() {
        assumePhase("resume")
        val root = root()
        val props = receipt(root).read()
        assertNotEquals(props.getProperty("pid_seed"), Process.myPid().toString())
        val store = store(root)
        val restored = restored(store)
        assertEquals(props.getProperty("record"), restored.recordName)
        assertEquals(SlotCaptureState.Accepted, restored.slots.first { it.slotId == "front_flat" }.capture)
        assertEquals(props.getProperty("front_hash"), restored.slots.first { it.slotId == "front_flat" }.evidence?.sha256)

        val back = image(root, "back_flat")
        val backEvidence = store.evidenceForNativeCapture(back)
        store.checkpoint(
            restored.recordName, restored.declaredPlan, restored.effectivePlan, "back_flat",
            listOf(
                restored.slots.first { it.slotId == "front_flat" },
                PreSubmissionScanStore.PersistedSlot("back_flat", SlotCaptureState.Accepted, 1, backEvidence),
            ),
            PreSubmissionScanStore.Lifecycle.READY,
        )
        receipt(root).write(props.apply { setProperty("pid_resume", Process.myPid().toString()) })
    }

    @Test
    fun finalResumeIsReadyWithoutRecapture() {
        assumePhase("verify_ready")
        val root = root()
        val props = receipt(root).read()
        assertNotEquals(props.getProperty("pid_resume"), Process.myPid().toString())
        val restored = restored(store(root))
        assertEquals(props.getProperty("record"), restored.recordName)
        assertEquals(PreSubmissionScanStore.Lifecycle.READY, restored.lifecycle)
        assertTrue(restored.slots.all { it.capture == SlotCaptureState.Accepted })
        assertTrue("could not clean exact synthetic test subtree", root.deleteRecursively())
    }

    private fun assumePhase(expected: String) {
        assumeTrue(
            "manual B5 process-restart test requires -e b5Phase $expected",
            InstrumentationRegistry.getArguments().getString("b5Phase") == expected,
        )
    }

    private fun root(): File {
        val token = InstrumentationRegistry.getArguments().getString("b5ScanToken")
        assumeTrue("manual B5 process-restart test requires -e b5ScanToken <UUID>", token != null)
        requireNotNull(token).also { require(UUID_PATTERN.matches(it)) }
        return File(File(context.filesDir, "b5_pre_submission_restart"), token)
    }

    private fun store(root: File) = PreSubmissionScanStore.fromDirectoryUsingAndroidAtomicFile(
        captureRoot = File(root, "captures").apply { mkdirs() },
        ledgerDir = File(root, "ledger"),
    )

    private fun image(root: File, slot: String): File =
        File(File(root, "captures"), "slot_${slot}_synthetic.jpg").apply {
            parentFile?.mkdirs()
            writeBytes(byteArrayOf(0xff.toByte(), 0xd8.toByte(), 1, 2, 3, 0xff.toByte(), 0xd9.toByte()))
        }

    private fun restored(store: PreSubmissionScanStore): PreSubmissionScanStore.Record =
        (store.restoreEditable() as PreSubmissionScanStore.RestoreResult.Restored).record

    private fun receipt(root: File) = Receipt(File(root, "receipt.properties"))

    private fun plan() = SlotPlan(
        name = "b5_synthetic_v1", version = 1, deprecated = false, captureApiEnabled = true,
        slots = listOf(
            SlotPlanSlot("front_flat", "flat", 1, true, true, guide = guide()),
            SlotPlanSlot("back_flat", "flat", 2, true, true, guide = guide()),
        ),
    )

    private fun guide() = SlotGuide(key = "b5", title = "B5", body = "Synthetic only")

    private class Receipt(private val file: File) {
        fun write(properties: Properties) {
            val atomic = AtomicFile(file)
            var stream: FileOutputStream? = null
            try {
                stream = atomic.startWrite()
                properties.store(stream, "B5 synthetic restart evidence")
                stream.fd.sync()
                atomic.finishWrite(stream)
                stream = null
            } catch (error: Exception) {
                stream?.let(atomic::failWrite)
                throw error
            }
        }
        fun read() = Properties().also { properties -> FileInputStream(file).use(properties::load) }
    }

    private companion object {
        val UUID_PATTERN = Regex("[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}")
    }
}
