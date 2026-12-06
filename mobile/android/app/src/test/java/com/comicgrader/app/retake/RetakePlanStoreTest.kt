package com.comicgrader.app.retake

import com.comicgrader.app.jobs.CaptureFileEvidence
import com.comicgrader.app.network.SlotGuide
import com.comicgrader.app.network.SlotPlan
import com.comicgrader.app.network.SlotPlanSlot
import java.io.File
import kotlin.io.path.createTempDirectory
import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

@RunWith(RobolectricTestRunner::class)
class RetakePlanStoreTest {
    @Test fun `restore keeps verified retained files and replacement state`() {
        val root = createTempDirectory("retake-store").toFile()
        val store = RetakePlanStore.fromDirectory(root)
        val dir = store.captureDir("plan-1")
        val kept = File(dir, "kept.jpg").apply { writeBytes(byteArrayOf(1, 2, 3)) }
        val replacement = File(dir, "replacement.jpg").apply { writeBytes(byteArrayOf(4, 5, 6)) }
        val record = RetakePlanStore.Record(
            plan = plan(),
            ownerId = "test-owner",
            captureSlotPlan = capturePlan(),
            assets = mapOf(
                "back_flat" to kept.local("back_flat", false),
                "front_flat" to replacement.local("front_flat", true),
            ),
            acceptedReplacementSlots = setOf("front_flat"),
        )
        store.save(record)
        assertEquals(record, store.load("plan-1"))
    }

    @Test fun `restore fails closed when a kept file hash changes`() {
        val root = createTempDirectory("retake-store").toFile()
        val store = RetakePlanStore.fromDirectory(root)
        val file = File(store.captureDir("plan-1"), "kept.jpg").apply { writeBytes(byteArrayOf(1, 2, 3)) }
        store.save(RetakePlanStore.Record(plan(), "test-owner", capturePlan(), mapOf("back_flat" to file.local("back_flat", false))))
        file.writeBytes(byteArrayOf(9))
        assertThrows(IllegalArgumentException::class.java) { store.load("plan-1") }
    }

    @Test fun `another signed in owner cannot restore retained photos`() {
        val root = createTempDirectory("retake-store").toFile()
        val ownerStore = RetakePlanStore.fromDirectory(root, "owner-a")
        val file = File(ownerStore.captureDir("plan-1"), "kept.jpg").apply { writeBytes(byteArrayOf(1, 2, 3)) }
        ownerStore.save(RetakePlanStore.Record(plan(), "owner-a", capturePlan(), mapOf("back_flat" to file.local("back_flat", false))))
        assertThrows(IllegalArgumentException::class.java) { RetakePlanStore.fromDirectory(root, "owner-b").load("plan-1") }
    }

    private fun File.local(slot: String, replacement: Boolean): RetakePlanStore.LocalAsset {
        val evidence = CaptureFileEvidence.forPath(absolutePath)
        return RetakePlanStore.LocalAsset(slot, absolutePath, requireNotNull(evidence.sha256), requireNotNull(evidence.sizeBytes), replacement)
    }
    private fun capturePlan() = SlotPlan("five_view", 1, false, true, slots = listOf(
        SlotPlanSlot("front_flat", "flat", 0, true, true, guide = SlotGuide(title="Front", body="Frame front")),
        SlotPlanSlot("back_flat", "flat", 1, true, true, guide = SlotGuide(title="Back", body="Frame back")),
    ))
    private fun plan() = RetakePlanWire(
        planId = "plan-1", planHash = "hash", status = "started", submissionId = "submission-1", sourceJobId = "job-1",
        capturePlan = "five_view", slotPlan = RetakeSlotPlanWire.from(capturePlan()), currentPolicyVersion = "p1", issues = emptyList(), requiredBlockSlots = listOf("front_flat"), warningSlots = emptyList(),
        selectedSlots = listOf("front_flat"), keptSlots = listOf("back_flat"), currentAssets = emptyList(),
    )
}
