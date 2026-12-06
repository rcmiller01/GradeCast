package com.comicgrader.app.jobs

import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.comicgrader.app.upload.PendingUploadFileStore
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Test
import org.junit.runner.RunWith
import java.io.File
import java.util.Collections
import java.util.UUID

/**
 * Device-side ownership test with no camera, network, or backend dependency.
 * It exercises the same DataStore/file-manifest primitives the production
 * handoff uses, while a deliberately paused first enqueue proves a next book
 * gets a distinct durable record instead of being dropped behind observation.
 */
@RunWith(AndroidJUnit4::class)
class ScanSubmissionCoordinatorInstrumentedTest {

    @Test
    fun rapidDifferentBooksKeepDistinctDurableRecords() = runBlocking {
        val context = InstrumentationRegistry.getInstrumentation().targetContext
        val root = File(context.cacheDir, "coordinator-instr-${UUID.randomUUID()}")
        val started = CompletableDeferred<Unit>()
        val release = CompletableDeferred<Unit>()
        val enqueued = Collections.synchronizedList(mutableListOf<String>())
        try {
            val coordinator = ScanSubmissionCoordinator(
                recordStore = SubmissionRecordStore.fromFile(File(root, "records.preferences_pb")),
                fileStore = PendingUploadFileStore.fromDirectory(File(root, "manifests")),
                captureLinkStore = CaptureSubmissionLinkStore.fromDirectoryUsingAndroidAtomicFile(
                    File(root, "links"),
                ),
            ) { recordName, _ ->
                enqueued += recordName
                if (!started.isCompleted) {
                    started.complete(Unit)
                    release.await()
                }
            }

            coordinator.beginNewScan()
            val first = async(Dispatchers.Default) {
                coordinator.submitScan(request("first"))
            }
            started.await()
            coordinator.beginNewScan()
            val second = async(Dispatchers.Default) {
                coordinator.submitScan(request("second"))
            }
            release.complete(Unit)

            assertNotEquals(first.await(), second.await())
            assertEquals(2, enqueued.distinct().size)
        } finally {
            root.deleteRecursively()
        }
    }

    @Test
    fun recreatedCoordinatorKeepsPreparedAndQueuedSyntheticPhotosReviewOnly() = runBlocking {
        val context = InstrumentationRegistry.getInstrumentation().targetContext
        val root = File(context.cacheDir, "coordinator-recovery-instr-${UUID.randomUUID()}")
        root.mkdirs()
        val photo = File(root, "synthetic-front.jpg").apply { writeText("synthetic-only") }
        val request = ScanSubmissionCoordinator.Request(
            comicId = "synthetic-book",
            slotPlan = "raw_premium_v2",
            acceptedSlotIds = listOf("front_flat"),
            filesBySlot = mapOf("front_flat" to photo.absolutePath),
        )
        try {
            var preparedEnqueues = 0
            val prepared = ScanSubmissionCoordinator(
                SubmissionRecordStore.fromFile(File(root, "prepared-records.preferences_pb")),
                PendingUploadFileStore.fromDirectory(File(root, "prepared-manifests")),
                CaptureSubmissionLinkStore.fromDirectoryUsingAndroidAtomicFile(File(root, "prepared-links")),
            ) { _, _ ->
                preparedEnqueues++
                error("synthetic interruption after PREPARED")
            }
            val interrupted = prepared.submitScan(request)
            assertEquals(ScanSubmissionCoordinator.EnqueueResult.Uncertain::class, interrupted::class)

            val preparedRecreated = ScanSubmissionCoordinator(
                SubmissionRecordStore.fromFile(File(root, "prepared-recreated-records.preferences_pb")),
                PendingUploadFileStore.fromDirectory(File(root, "prepared-manifests")),
                CaptureSubmissionLinkStore.fromDirectoryUsingAndroidAtomicFile(File(root, "prepared-links")),
            ) { _, _ -> preparedEnqueues++ }
            val preparedRecovery = preparedRecreated.submitScan(request)
            assertEquals(ScanSubmissionCoordinator.EnqueueResult.Uncertain::class, preparedRecovery::class)
            assertEquals(interrupted.recordName, preparedRecovery.recordName)
            assertEquals(1, preparedEnqueues)

            var queuedEnqueues = 0
            val queued = ScanSubmissionCoordinator(
                SubmissionRecordStore.fromFile(File(root, "queued-records.preferences_pb")),
                PendingUploadFileStore.fromDirectory(File(root, "queued-manifests")),
                CaptureSubmissionLinkStore.fromDirectoryUsingAndroidAtomicFile(File(root, "queued-links")),
            ) { _, _ -> queuedEnqueues++ }
            val queueResult = queued.submitScan(request)
            assertEquals(ScanSubmissionCoordinator.EnqueueResult.Queued::class, queueResult::class)

            val queuedRecreated = ScanSubmissionCoordinator(
                SubmissionRecordStore.fromFile(File(root, "queued-recreated-records.preferences_pb")),
                PendingUploadFileStore.fromDirectory(File(root, "queued-manifests")),
                CaptureSubmissionLinkStore.fromDirectoryUsingAndroidAtomicFile(File(root, "queued-links")),
            ) { _, _ -> queuedEnqueues++ }
            val queuedRecovery = queuedRecreated.submitScan(request)
            assertEquals(ScanSubmissionCoordinator.EnqueueResult.AlreadyQueued::class, queuedRecovery::class)
            assertEquals(queueResult.recordName, queuedRecovery.recordName)
            assertEquals(1, queuedEnqueues)
        } finally {
            root.deleteRecursively()
        }
    }

    private fun request(book: String) = ScanSubmissionCoordinator.Request(
        comicId = "comic-$book",
        slotPlan = "raw_premium_v2",
        acceptedSlotIds = listOf("front_flat"),
        filesBySlot = mapOf("front_flat" to "/test/$book.jpg"),
    )
}
