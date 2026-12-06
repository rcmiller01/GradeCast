package com.comicgrader.app.session

import com.comicgrader.app.network.SlotGuide
import com.comicgrader.app.network.SlotPlan
import com.comicgrader.app.network.SlotPlanSlot
import java.io.File
import java.util.Collections
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Assert.assertThrows
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

class PreSubmissionScanStoreTest {
    @get:Rule val tmp = TemporaryFolder()

    @Test
    fun `checkpoint restores exact identity plan selection state and evidence`() {
        val captureRoot = tmp.newFolder("captures")
        val store = PreSubmissionScanStore.fromDirectory(captureRoot, tmp.newFolder("ledger"))
        val record = store.start(plan(), "front_flat")
        val image = syntheticCapture(captureRoot, "front_flat")
        val evidence = store.evidenceForNativeCapture(image)

        store.checkpoint(
            record.recordName,
            plan(),
            plan(),
            selectedSlotId = "back_flat",
            slots = listOf(
                PreSubmissionScanStore.PersistedSlot("front_flat", SlotCaptureState.Accepted, 1, evidence),
                PreSubmissionScanStore.PersistedSlot("back_flat", SlotCaptureState.Empty, 0),
            ),
            lifecycle = PreSubmissionScanStore.Lifecycle.CAPTURING,
        )

        val restored = assertRestored(store)
        assertEquals(record.recordName, restored.recordName)
        assertEquals("back_flat", restored.selectedSlotId)
        assertEquals(1, restored.slots.first { it.slotId == "front_flat" }.attemptOrdinal)
        assertEquals(evidence, restored.slots.first { it.slotId == "front_flat" }.evidence)
    }

    @Test
    fun `changed or missing evidence blocks without deleting the native file`() {
        val captureRoot = tmp.newFolder("captures")
        val store = PreSubmissionScanStore.fromDirectory(captureRoot, tmp.newFolder("ledger"))
        val record = store.start(plan(), "front_flat")
        val image = syntheticCapture(captureRoot, "front_flat")
        val evidence = store.evidenceForNativeCapture(image)
        store.checkpoint(
            record.recordName, plan(), plan(), "front_flat",
            slots = slots(SlotCaptureState.Captured, evidence),
            lifecycle = PreSubmissionScanStore.Lifecycle.CAPTURING,
        )
        image.writeBytes(byteArrayOf(9, 8, 7))

        assertThrows(IllegalArgumentException::class.java) {
            store.markHandoffPrepared(record.recordName)
        }
        assertTrue(store.restoreEditable() is PreSubmissionScanStore.RestoreResult.Blocked)
        assertTrue("recovery must not delete uncertain evidence", image.isFile)
    }

    @Test
    fun `retake intent restores captured review when deletion did not happen`() {
        val captureRoot = tmp.newFolder("captures")
        val store = PreSubmissionScanStore.fromDirectory(captureRoot, tmp.newFolder("ledger"))
        val record = store.start(plan(), "front_flat")
        val image = syntheticCapture(captureRoot, "front_flat")
        val evidence = store.evidenceForNativeCapture(image)
        store.checkpoint(
            record.recordName, plan(), plan(), "front_flat",
            slots = slots(SlotCaptureState.Captured, evidence, retakePending = true),
            lifecycle = PreSubmissionScanStore.Lifecycle.CAPTURING,
        )

        val restored = assertRestored(store)
        val front = restored.slots.first { it.slotId == "front_flat" }
        assertEquals(SlotCaptureState.Captured, front.capture)
        assertFalse(front.retakePending)
        assertTrue(image.isFile)
    }

    @Test
    fun `retake intent finalizes empty only when its exact file is already absent`() {
        val captureRoot = tmp.newFolder("captures")
        val store = PreSubmissionScanStore.fromDirectory(captureRoot, tmp.newFolder("ledger"))
        val record = store.start(plan(), "front_flat")
        val image = syntheticCapture(captureRoot, "front_flat")
        val evidence = store.evidenceForNativeCapture(image)
        store.checkpoint(
            record.recordName, plan(), plan(), "front_flat",
            slots = slots(SlotCaptureState.Captured, evidence, retakePending = true),
            lifecycle = PreSubmissionScanStore.Lifecycle.CAPTURING,
        )
        assertTrue(image.delete())

        val restored = assertRestored(store)
        val front = restored.slots.first { it.slotId == "front_flat" }
        assertEquals(SlotCaptureState.Empty, front.capture)
        assertFalse(front.retakePending)
        assertEquals(1, front.attemptOrdinal)
    }

    @Test
    fun `unsafe evidence path is rejected before it can enter the ledger`() {
        val captureRoot = tmp.newFolder("captures")
        val store = PreSubmissionScanStore.fromDirectory(captureRoot, tmp.newFolder("ledger"))
        val record = store.start(plan(), "front_flat")
        val outside = tmp.newFile("outside.jpg").apply { writeBytes(byteArrayOf(1, 2, 3)) }
        val unsafe = com.comicgrader.app.jobs.CaptureFileEvidence.forPath(outside.absolutePath)

        assertThrows(IllegalArgumentException::class.java) {
            store.checkpoint(
                record.recordName, plan(), plan(), "front_flat",
                slots(SlotCaptureState.Captured, unsafe),
                PreSubmissionScanStore.Lifecycle.CAPTURING,
            )
        }
        assertTrue(store.restoreEditable() is PreSubmissionScanStore.RestoreResult.Restored)
    }

    @Test
    fun `corrupt ledger blocks recovery without deleting files`() {
        val captureRoot = tmp.newFolder("captures")
        val ledger = tmp.newFolder("ledger")
        val store = PreSubmissionScanStore.fromDirectory(captureRoot, ledger)
        val record = store.start(plan(), "front_flat")
        val image = syntheticCapture(captureRoot, "front_flat")
        File(ledger, "capture_session_${record.recordName}.json").writeText("{not-json")

        assertTrue(store.restoreEditable() is PreSubmissionScanStore.RestoreResult.Blocked)
        assertTrue("corrupt ledger must not remove source", image.isFile)
    }

    @Test
    fun `unknown ledger schema blocks recovery`() {
        val captureRoot = tmp.newFolder("captures")
        val ledger = tmp.newFolder("ledger")
        val store = PreSubmissionScanStore.fromDirectory(captureRoot, ledger)
        val record = store.start(plan(), "front_flat")
        val file = File(ledger, "capture_session_${record.recordName}.json")
        file.writeText(file.readText().replace(Regex("\\\"schemaVersion\\\"\\s*:\\s*1"), "\"schemaVersion\":999"))

        assertTrue(store.restoreEditable() is PreSubmissionScanStore.RestoreResult.Blocked)
    }

    @Test
    fun `backup only AtomicFile record is discovered and restored`() {
        val captureRoot = tmp.newFolder("captures")
        val ledger = tmp.newFolder("ledger")
        val store = PreSubmissionScanStore.fromDirectory(captureRoot, ledger)
        val record = store.start(plan(), "front_flat")
        val base = File(ledger, "capture_session_${record.recordName}.json")
        val backup = File(base.parentFile, base.name + ".bak")
        assertTrue(base.renameTo(backup))

        assertEquals(record.recordName, assertRestored(store).recordName)
    }

    @Test
    fun `AtomicFile backup wins over interrupted base bytes`() {
        val captureRoot = tmp.newFolder("captures")
        val ledger = tmp.newFolder("ledger")
        val store = PreSubmissionScanStore.fromDirectory(captureRoot, ledger)
        val record = store.start(plan(), "front_flat")
        val base = File(ledger, "capture_session_${record.recordName}.json")
        val backup = File(base.parentFile, base.name + ".bak")
        backup.writeText(base.readText())
        base.writeText("{interrupted-write")

        assertEquals(record.recordName, assertRestored(store).recordName)
        // Recovery must promote the backup, not merely prefer it forever.
        // A subsequent durable checkpoint has to become the next authority.
        store.checkpoint(
            record.recordName,
            plan(),
            plan(),
            "back_flat",
            listOf(
                PreSubmissionScanStore.PersistedSlot("front_flat", SlotCaptureState.Empty),
                PreSubmissionScanStore.PersistedSlot("back_flat", SlotCaptureState.Empty),
            ),
            PreSubmissionScanStore.Lifecycle.CAPTURING,
        )
        assertEquals("back_flat", assertRestored(store).selectedSlotId)
        assertFalse(backup.exists())
    }

    @Test
    fun `handoff prepared is never restored as editable and later scan gets new identity`() {
        val captureRoot = tmp.newFolder("captures")
        val store = PreSubmissionScanStore.fromDirectory(captureRoot, tmp.newFolder("ledger"))
        val first = store.start(plan(), "front_flat")
        store.markHandoffPrepared(first.recordName)
        assertEquals(
            PreSubmissionScanStore.Lifecycle.HANDOFF_PREPARED,
            store.markHandoffPrepared(first.recordName).lifecycle,
        )

        assertEquals(PreSubmissionScanStore.RestoreResult.None, store.restoreEditable())
        val second = store.start(plan(), "front_flat")
        assertTrue(first.recordName != second.recordName)
    }

    @Test
    fun `sequence reservations serialize across store instances and survive reopen`() {
        val captureRoot = tmp.newFolder("captures")
        val ledger = tmp.newFolder("ledger")
        val first = PreSubmissionScanStore.fromDirectory(captureRoot, ledger)
        val record = first.start(plan(), "front_flat")
        val second = PreSubmissionScanStore.fromDirectory(captureRoot, ledger)
        val reserved = Collections.synchronizedList(mutableListOf<Long>())
        val threads = (0 until 64).map { index ->
            Thread {
                reserved += if (index % 2 == 0) first.reserveEventSequence(record.recordName)
                else second.reserveEventSequence(record.recordName)
            }.apply { start() }
        }
        threads.forEach(Thread::join)

        assertEquals((1L..64L).toList(), reserved.sorted())
        assertEquals(65L, PreSubmissionScanStore.fromDirectory(captureRoot, ledger)
            .reserveEventSequence(record.recordName))
    }

    private fun assertRestored(store: PreSubmissionScanStore): PreSubmissionScanStore.Record =
        (store.restoreEditable() as PreSubmissionScanStore.RestoreResult.Restored).record

    private fun slots(
        frontState: SlotCaptureState,
        evidence: com.comicgrader.app.jobs.CaptureFileEvidence,
        retakePending: Boolean = false,
    ) = listOf(
        PreSubmissionScanStore.PersistedSlot("front_flat", frontState, 1, evidence, retakePending),
        PreSubmissionScanStore.PersistedSlot("back_flat", SlotCaptureState.Empty, 0),
    )

    private fun syntheticCapture(root: File, slot: String): File =
        File(root, "slot_${slot}_synthetic.jpg").apply { writeBytes(byteArrayOf(0xff.toByte(), 0xd8.toByte(), 1, 2, 3)) }

    private fun plan() = SlotPlan(
        name = "test_capture_v1",
        version = 1,
        deprecated = false,
        captureApiEnabled = true,
        slots = listOf(
            SlotPlanSlot("front_flat", "flat", 1, true, true, guide = guide()),
            SlotPlanSlot("back_flat", "flat", 2, true, true, guide = guide()),
        ),
    )

    private fun guide() = SlotGuide(key = "test", title = "Test", body = "Test")
}
