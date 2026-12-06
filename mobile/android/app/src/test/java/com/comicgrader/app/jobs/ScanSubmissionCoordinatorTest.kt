package com.comicgrader.app.jobs

import com.comicgrader.app.upload.PendingUploadFileStore
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.async
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

/**
 * WO-F finding 2 integration pins on the PRODUCTION submit path composition:
 * ScanRecordIdAllocator + PendingUploadFileStore + the enqueue seam that
 * production wires to WorkManagerUploadCarrier. Proves distinct scans mint
 * distinct record ids (hence distinct Idempotency-Keys via the record store),
 * retries of ONE scan reuse its id, and captured slot files reach the durable
 * upload manifest keyed by that id.
 */
class ScanSubmissionCoordinatorTest {

    @Test
    fun rapidDifferentScansSerializeOnlyManifestAndEnqueueOwnership() = runTest {
        val firstEnteredEnqueue = CompletableDeferred<Unit>()
        val releaseFirstEnqueue = CompletableDeferred<Unit>()
        val enqueued = mutableListOf<String>()
        val coordinator = ScanSubmissionCoordinator(
            recordStore = SubmissionRecordStore.fromFile(tmp.newFile("records_race.preferences_pb")),
            fileStore = PendingUploadFileStore.fromDirectory(tmp.newFolder("uploads_race")),
            captureLinkStore = CaptureSubmissionLinkStore.fromDirectory(tmp.newFolder("links_race")),
        ) { recordName, _ ->
            enqueued += recordName
            if (!firstEnteredEnqueue.isCompleted) {
                firstEnteredEnqueue.complete(Unit)
                releaseFirstEnqueue.await()
            }
        }

        coordinator.beginNewScan()
        val first = async {
            coordinator.submitScan(
                ScanSubmissionCoordinator.Request(
                    comicId = "comic-1",
                    acceptedSlotIds = listOf("front_flat"),
                    filesBySlot = mapOf("front_flat" to "/tmp/one.jpg"),
                ),
            )
        }
        firstEnteredEnqueue.await()

        // The user has already started the next book while the first work item
        // is still being enqueued.  It receives its own durable identity; it
        // does not wait for upload or server-side completion.
        coordinator.beginNewScan()
        val second = async {
            coordinator.submitScan(
                ScanSubmissionCoordinator.Request(
                    comicId = "comic-2",
                    acceptedSlotIds = listOf("front_flat"),
                    filesBySlot = mapOf("front_flat" to "/tmp/two.jpg"),
                ),
            )
        }
        releaseFirstEnqueue.complete(Unit)

        assertNotEquals(first.await(), second.await())
        assertEquals(2, enqueued.distinct().size)
    }

    @get:Rule
    val tmp = TemporaryFolder()

    private fun coordinator(
        recordFile: java.io.File,
        filesDir: java.io.File,
        enqueued: MutableList<Pair<String, ScanSubmissionCoordinator.Request>>,
    ): ScanSubmissionCoordinator =
        ScanSubmissionCoordinator(
            recordStore = SubmissionRecordStore.fromFile(recordFile),
            fileStore = PendingUploadFileStore.fromDirectory(filesDir),
            captureLinkStore = CaptureSubmissionLinkStore.fromDirectory(filesDir),
        ) { recordName, request ->
            enqueued.add(recordName to request)
        }

    @Test
    fun successfulEnqueueReleasesIdentityForTheNextScan() = runTest {
        val enqueued = mutableListOf<Pair<String, ScanSubmissionCoordinator.Request>>()
        val coordinator = coordinator(
            recordFile = tmp.newFile("records_a.preferences_pb"),
            filesDir = tmp.newFolder("uploads_a"),
            enqueued = enqueued,
        )

        // Scan 1: fresh capture then submit mints a new id.
        coordinator.beginNewScan()
        val first = coordinator.submitScan(
            ScanSubmissionCoordinator.Request(
                comicId = "comic-1",
                acceptedSlotIds = listOf("front_flat"),
                filesBySlot = mapOf("front_flat" to "/tmp/front.jpg"),
            ),
        )
        // A durable enqueue ends ownership of scan 1. Even if the UI forgets
        // to call beginNewScan(), the next logical submission must be unique.
        val second = coordinator.submitScan(
            ScanSubmissionCoordinator.Request(
                comicId = "comic-2",
                acceptedSlotIds = listOf("front_flat", "back_flat"),
                filesBySlot = mapOf(
                    "front_flat" to "/tmp/front2.jpg",
                    "back_flat" to "/tmp/back2.jpg",
                ),
            ),
        )
        assertNotEquals(first, second)
        assertEquals(2, enqueued.size)
        assertEquals(listOf(first.recordName, second.recordName), enqueued.map { it.first })
    }

    @Test
    fun preMintedCaptureIdentitySurvivesCoordinatorRecreationAndCannotBeReusedByLaterScan() = runTest {
        val recordFile = tmp.newFile("records_b5.preferences_pb")
        val files = tmp.newFolder("uploads_b5")
        val links = tmp.newFolder("links_b5")
        val firstId = "scan_11111111-1111-1111-1111-111111111111"
        val laterId = "scan_22222222-2222-2222-2222-222222222222"
        val recordStore = SubmissionRecordStore.fromFile(recordFile)
        val request = ScanSubmissionCoordinator.Request(
            comicId = firstId,
            acceptedSlotIds = listOf("front_flat"),
            filesBySlot = mapOf("front_flat" to "/tmp/pre-minted-one.jpg"),
            recordName = firstId,
        )
        val enqueued = mutableListOf<String>()
        val first = ScanSubmissionCoordinator(
            recordStore,
            PendingUploadFileStore.fromDirectory(files),
            CaptureSubmissionLinkStore.fromDirectory(links),
        ) { recordName, _ -> enqueued += recordName }

        val queued = first.submitScan(request)
        assertEquals(firstId, queued.recordName)
        assertEquals(listOf(firstId), enqueued)

        val recreated = ScanSubmissionCoordinator(
            recordStore,
            PendingUploadFileStore.fromDirectory(files),
            CaptureSubmissionLinkStore.fromDirectory(links),
        ) { recordName, _ -> enqueued += recordName }
        val retry = recreated.submitScan(request)
        assertTrue(retry is ScanSubmissionCoordinator.EnqueueResult.AlreadyQueued)
        assertEquals(listOf(firstId), enqueued)

        val later = recreated.submitScan(
            request.copy(
                comicId = laterId,
                recordName = laterId,
                filesBySlot = mapOf("front_flat" to "/tmp/pre-minted-two.jpg"),
            ),
        )
        assertEquals(laterId, later.recordName)
        assertEquals(listOf(firstId, laterId), enqueued)
    }

    @Test
    fun recreatedPreparedOrEnqueuedRecordReplaysOnlyTheLocalCaptureHandoff() = runTest {
        val recordStore = SubmissionRecordStore.fromFile(tmp.newFile("records_handoff.preferences_pb"))
        val manifests = PendingUploadFileStore.fromDirectory(tmp.newFolder("uploads_handoff"))
        val links = CaptureSubmissionLinkStore.fromDirectory(tmp.newFolder("links_handoff"))
        val request = ScanSubmissionCoordinator.Request(
            comicId = "scan_33333333-3333-3333-3333-333333333333",
            acceptedSlotIds = listOf("front_flat"),
            filesBySlot = mapOf("front_flat" to "/tmp/handoff.jpg"),
            recordName = "scan_33333333-3333-3333-3333-333333333333",
        )
        val interrupted = ScanSubmissionCoordinator(recordStore, manifests, links) { _, _ ->
            error("synthetic interruption after PREPARED")
        }
        assertTrue(interrupted.submitScan(request) is ScanSubmissionCoordinator.EnqueueResult.Uncertain)

        var preparedHandoffs = 0
        val recreatedPrepared = ScanSubmissionCoordinator(recordStore, manifests, links) { _, _ ->
            error("must not enqueue a PREPARED record")
        }
        assertTrue(
            recreatedPrepared.submitScan(request) { preparedHandoffs++ } is
                ScanSubmissionCoordinator.EnqueueResult.Uncertain,
        )
        assertEquals(1, preparedHandoffs)

        val enqueuedRequest = request.copy(
            comicId = "scan_44444444-4444-4444-4444-444444444444",
            recordName = "scan_44444444-4444-4444-4444-444444444444",
            filesBySlot = mapOf("front_flat" to "/tmp/handoff-enqueued.jpg"),
        )
        val queued = ScanSubmissionCoordinator(recordStore, manifests, links) { _, _ -> Unit }
        assertTrue(queued.submitScan(enqueuedRequest) is ScanSubmissionCoordinator.EnqueueResult.Queued)
        var enqueuedHandoffs = 0
        val recreatedEnqueued = ScanSubmissionCoordinator(recordStore, manifests, links) { _, _ ->
            error("must not enqueue an ENQUEUED record")
        }
        assertTrue(
            recreatedEnqueued.submitScan(enqueuedRequest) { enqueuedHandoffs++ } is
                ScanSubmissionCoordinator.EnqueueResult.AlreadyQueued,
        )
        assertEquals(1, enqueuedHandoffs)
    }

    @Test
    fun enqueueFailureIsAReviewOnlyUncertaintyForTheSameCapture() = runTest {
        val attempts = mutableListOf<String>()
        var fail = true
        val coordinator = ScanSubmissionCoordinator(
            recordStore = SubmissionRecordStore.fromFile(
                tmp.newFile("records_retry.preferences_pb"),
            ),
            fileStore = PendingUploadFileStore.fromDirectory(tmp.newFolder("uploads_retry")),
            captureLinkStore = CaptureSubmissionLinkStore.fromDirectory(tmp.newFolder("links_retry")),
        ) { recordName, _ ->
            attempts += recordName
            if (fail) error("enqueue transaction failed")
        }
        val request = ScanSubmissionCoordinator.Request(
            comicId = "comic-retry",
            acceptedSlotIds = listOf("front_flat"),
            filesBySlot = mapOf("front_flat" to "/tmp/front-retry.jpg"),
        )

        val first = coordinator.submitScan(request)
        assertTrue(first is ScanSubmissionCoordinator.EnqueueResult.Uncertain)
        fail = false
        val recovered = coordinator.submitScan(request)

        // PREPARED is a durable crash boundary, never a permission to resend.
        assertEquals(1, attempts.size)
        assertTrue(recovered is ScanSubmissionCoordinator.EnqueueResult.Uncertain)
        assertEquals(first.recordName, recovered.recordName)
    }

    @Test
    fun preparedIntentSurvivesCoordinatorRecreationWithoutASecondEnqueue() = runTest {
        val records = tmp.newFile("records_restart.preferences_pb")
        val uploads = tmp.newFolder("uploads_restart")
        val links = tmp.newFolder("links_restart")
        val photo = tmp.newFile("front_restart.jpg").apply { writeText("synthetic-photo-a") }
        val request = ScanSubmissionCoordinator.Request(
            comicId = "pending-ocr",
            comicTitle = "Synthetic issue",
            issueNumber = "1",
            slotPlan = "raw_premium_v2",
            acceptedSlotIds = listOf("front_flat"),
            filesBySlot = mapOf("front_flat" to photo.absolutePath),
        )
        var calls = 0
        val first = ScanSubmissionCoordinator(
            SubmissionRecordStore.fromFile(records),
            PendingUploadFileStore.fromDirectory(uploads),
            CaptureSubmissionLinkStore.fromDirectory(links),
        ) { _, _ ->
            calls++
            error("synthetic interruption after PREPARED")
        }

        val interrupted = first.submitScan(request)
        assertTrue(interrupted is ScanSubmissionCoordinator.EnqueueResult.Uncertain)
        assertEquals(1, calls)

        // New coordinator + stores simulate process recreation.  It finds the
        // exact file size/hash/slot/plan request before allocating or enqueueing.
        val recreated = ScanSubmissionCoordinator(
            SubmissionRecordStore.fromFile(tmp.newFile("records_restart_copy.preferences_pb").also {
                records.copyTo(it, overwrite = true)
            }),
            PendingUploadFileStore.fromDirectory(uploads),
            CaptureSubmissionLinkStore.fromDirectory(links),
        ) { _, _ -> calls++ }
        val recovered = recreated.submitScan(request)

        assertTrue(recovered is ScanSubmissionCoordinator.EnqueueResult.Uncertain)
        assertEquals(interrupted.recordName, recovered.recordName)
        assertEquals(1, calls)
        val link = CaptureSubmissionLinkStore.fromDirectory(links).all().single()
        assertEquals(CaptureSubmissionLinkStore.Phase.PREPARED, link.phase)
        assertTrue(link.payload.filesBySlot.getValue("front_flat").sha256!!.isNotBlank())
    }

    @Test
    fun confirmedEnqueueSurvivesRecreationAsAlreadyQueued() = runTest {
        val records = tmp.newFile("records_queued.preferences_pb")
        val uploads = tmp.newFolder("uploads_queued")
        val links = tmp.newFolder("links_queued")
        val photo = tmp.newFile("front_queued.jpg").apply { writeText("synthetic-photo-b") }
        val request = ScanSubmissionCoordinator.Request(
            comicId = "pending-ocr",
            slotPlan = "raw_premium_v2",
            acceptedSlotIds = listOf("front_flat"),
            filesBySlot = mapOf("front_flat" to photo.absolutePath),
        )
        var calls = 0
        val original = ScanSubmissionCoordinator(
            SubmissionRecordStore.fromFile(records),
            PendingUploadFileStore.fromDirectory(uploads),
            CaptureSubmissionLinkStore.fromDirectory(links),
        ) { _, _ -> calls++ }
        val queued = original.submitScan(request)
        assertTrue(queued is ScanSubmissionCoordinator.EnqueueResult.Queued)

        val recreated = ScanSubmissionCoordinator(
            SubmissionRecordStore.fromFile(tmp.newFile("records_queued_copy.preferences_pb").also {
                records.copyTo(it, overwrite = true)
            }),
            PendingUploadFileStore.fromDirectory(uploads),
            CaptureSubmissionLinkStore.fromDirectory(links),
        ) { _, _ -> calls++ }
        val recovered = recreated.submitScan(request)

        assertTrue(recovered is ScanSubmissionCoordinator.EnqueueResult.AlreadyQueued)
        assertEquals(queued.recordName, recovered.recordName)
        assertEquals(1, calls)
    }

    @Test
    fun changedBytesAtAnOwnedPathStayWithThePreparedRecord() = runTest {
        val recordStore = SubmissionRecordStore.fromFile(tmp.newFile("records_changed.preferences_pb"))
        val uploads = PendingUploadFileStore.fromDirectory(tmp.newFolder("uploads_changed"))
        val links = CaptureSubmissionLinkStore.fromDirectory(tmp.newFolder("links_changed"))
        val photo = tmp.newFile("front_changed.jpg").apply { writeText("first bytes") }
        val request = ScanSubmissionCoordinator.Request(
            comicId = "pending-ocr",
            acceptedSlotIds = listOf("front_flat"),
            filesBySlot = mapOf("front_flat" to photo.absolutePath),
        )
        val coordinator = ScanSubmissionCoordinator(recordStore, uploads, links) { _, _ ->
            error("synthetic interruption")
        }
        val first = coordinator.submitScan(request)
        assertTrue(first is ScanSubmissionCoordinator.EnqueueResult.Uncertain)

        photo.writeText("different bytes")
        val changed = coordinator.submitScan(request)

        assertTrue(changed is ScanSubmissionCoordinator.EnqueueResult.Uncertain)
        assertEquals(first.recordName, changed.recordName)
        assertEquals(1, links.all().size)
        assertEquals(CaptureSubmissionLinkStore.Phase.PREPARED, links.all().single().phase)
    }

    @Test
    fun distinctOriginalFilesCanCreateTheNextRecord() = runTest {
        val records = SubmissionRecordStore.fromFile(tmp.newFile("records_distinct.preferences_pb"))
        val uploads = PendingUploadFileStore.fromDirectory(tmp.newFolder("uploads_distinct"))
        val links = CaptureSubmissionLinkStore.fromDirectory(tmp.newFolder("links_distinct"))
        val firstPhoto = tmp.newFile("front_distinct_one.jpg").apply { writeText("one") }
        val secondPhoto = tmp.newFile("front_distinct_two.jpg").apply { writeText("two") }
        var calls = 0
        val coordinator = ScanSubmissionCoordinator(records, uploads, links) { _, _ -> calls++ }
        val first = coordinator.submitScan(
            ScanSubmissionCoordinator.Request("pending-ocr", acceptedSlotIds = listOf("front_flat"),
                filesBySlot = mapOf("front_flat" to firstPhoto.absolutePath)),
        )
        val second = coordinator.submitScan(
            ScanSubmissionCoordinator.Request("pending-ocr", acceptedSlotIds = listOf("front_flat"),
                filesBySlot = mapOf("front_flat" to secondPhoto.absolutePath)),
        )
        assertTrue(first is ScanSubmissionCoordinator.EnqueueResult.Queued)
        assertTrue(second is ScanSubmissionCoordinator.EnqueueResult.Queued)
        assertTrue(first.recordName != second.recordName)
        assertEquals(2, calls)
    }

    @Test
    fun malformedLedgerIsRecoveryUnavailableAndNeverAllocatesOrEnqueues() = runTest {
        val linksDir = tmp.newFolder("links_malformed")
        java.io.File(linksDir, "capture_link_scan_bad.json").writeText("not json")
        var calls = 0
        val coordinator = ScanSubmissionCoordinator(
            SubmissionRecordStore.fromFile(tmp.newFile("records_malformed.preferences_pb")),
            PendingUploadFileStore.fromDirectory(tmp.newFolder("uploads_malformed")),
            CaptureSubmissionLinkStore.fromDirectory(linksDir),
        ) { _, _ -> calls++ }

        val result = coordinator.submitScan(
            ScanSubmissionCoordinator.Request("pending-ocr", acceptedSlotIds = emptyList()),
        )

        assertTrue(result is ScanSubmissionCoordinator.EnqueueResult.RecoveryUnavailable)
        assertEquals(0, calls)
        assertEquals(null, coordinator.currentRecordName)
    }

    @Test
    fun existingNonDirectoryLedgerPathIsRecoveryUnavailableAndNeverEnqueues() = runTest {
        val notADirectory = tmp.newFile("links_not_a_directory")
        var calls = 0
        val coordinator = ScanSubmissionCoordinator(
            SubmissionRecordStore.fromFile(tmp.newFile("records_not_a_directory.preferences_pb")),
            PendingUploadFileStore.fromDirectory(tmp.newFolder("uploads_not_a_directory")),
            CaptureSubmissionLinkStore.fromDirectory(notADirectory),
        ) { _, _ -> calls++ }

        val result = coordinator.submitScan(
            ScanSubmissionCoordinator.Request("pending-ocr", acceptedSlotIds = emptyList()),
        )

        assertTrue(result is ScanSubmissionCoordinator.EnqueueResult.RecoveryUnavailable)
        assertEquals(0, calls)
    }

    @Test
    fun filenameRecordMismatchIsRecoveryUnavailableAndNeverEnqueues() = runTest {
        val linksDir = tmp.newFolder("links_filename_mismatch")
        val store = CaptureSubmissionLinkStore.fromDirectory(linksDir)
        val request = ScanSubmissionCoordinator.Request("pending-ocr", acceptedSlotIds = emptyList())
        store.prepare("scan_valid", store.payloadFor(request))
        val original = java.io.File(linksDir, "capture_link_scan_valid.json")
        assertTrue(original.renameTo(java.io.File(linksDir, "capture_link_scan_wrong.json")))
        var calls = 0
        val coordinator = ScanSubmissionCoordinator(
            SubmissionRecordStore.fromFile(tmp.newFile("records_filename_mismatch.preferences_pb")),
            PendingUploadFileStore.fromDirectory(tmp.newFolder("uploads_filename_mismatch")),
            store,
        ) { _, _ -> calls++ }

        val result = coordinator.submitScan(request)

        assertTrue(result is ScanSubmissionCoordinator.EnqueueResult.RecoveryUnavailable)
        assertEquals(0, calls)
    }

    @Test
    fun markerWriteFailureAfterCarrierConfirmationIsReviewOnlyOnRecreation() = runTest {
        val linksDir = tmp.newFolder("links_marker_failure")
        val photo = tmp.newFile("front_marker_failure.jpg").apply { writeText("synthetic") }
        val request = ScanSubmissionCoordinator.Request(
            "pending-ocr", acceptedSlotIds = listOf("front_flat"),
            filesBySlot = mapOf("front_flat" to photo.absolutePath),
        )
        var calls = 0
        val initial = ScanSubmissionCoordinator(
            SubmissionRecordStore.fromFile(tmp.newFile("records_marker_failure.preferences_pb")),
            PendingUploadFileStore.fromDirectory(tmp.newFolder("uploads_marker_failure")),
            CaptureSubmissionLinkStore.fromDirectory(linksDir) { link ->
                if (link.phase == CaptureSubmissionLinkStore.Phase.ENQUEUED) error("synthetic marker write failure")
            },
        ) { _, _ -> calls++ }
        val carrierConfirmed = initial.submitScan(request)
        assertTrue(carrierConfirmed is ScanSubmissionCoordinator.EnqueueResult.QueuedNeedsLocalReview)

        val recreated = ScanSubmissionCoordinator(
            SubmissionRecordStore.fromFile(tmp.newFile("records_marker_failure_recreated.preferences_pb")),
            PendingUploadFileStore.fromDirectory(tmp.newFolder("uploads_marker_failure_recreated")),
            CaptureSubmissionLinkStore.fromDirectory(linksDir),
        ) { _, _ -> calls++ }
        val recovered = recreated.submitScan(request)

        assertTrue(recovered is ScanSubmissionCoordinator.EnqueueResult.Uncertain)
        assertEquals(carrierConfirmed.recordName, recovered.recordName)
        assertEquals(1, calls)
    }

    @Test
    fun structuredFingerprintPreservesNullAndDelimiterMetadata() = runTest {
        val store = CaptureSubmissionLinkStore.fromDirectory(tmp.newFolder("links_fingerprint"))
        val base = ScanSubmissionCoordinator.Request(
            comicId = "comic|one\ntwo",
            comicTitle = "title|line\nnext",
            issueNumber = "#1|\n",
            slotPlan = null,
            acceptedSlotIds = listOf("front_flat"),
            filesBySlot = mapOf("front_flat" to "/synthetic/path.jpg"),
        )
        val emptyPlan = base.copy(slotPlan = "")
        val changedTitle = base.copy(comicTitle = "title|line\nother")

        assertTrue(store.payloadFor(base).fingerprint != store.payloadFor(emptyPlan).fingerprint)
        assertTrue(store.payloadFor(base).fingerprint != store.payloadFor(changedTitle).fingerprint)
    }

    @Test
    fun concurrentRecreatedCoordinatorsEnqueueExactPayloadOnlyOnce() = runTest {
        val records = SubmissionRecordStore.fromFile(tmp.newFile("records_concurrent.preferences_pb"))
        val uploads = PendingUploadFileStore.fromDirectory(tmp.newFolder("uploads_concurrent"))
        val linksDir = tmp.newFolder("links_concurrent")
        val links = CaptureSubmissionLinkStore.fromDirectory(linksDir)
        val photo = tmp.newFile("front_concurrent.jpg").apply { writeText("synthetic") }
        val request = ScanSubmissionCoordinator.Request(
            "pending-ocr", acceptedSlotIds = listOf("front_flat"),
            filesBySlot = mapOf("front_flat" to photo.absolutePath),
        )
        var calls = 0
        val one = ScanSubmissionCoordinator(records, uploads, links) { _, _ -> calls++ }
        // Deliberately share the same persisted directory while using distinct
        // coordinator/link instances, as Activity/process recreation does.
        val second = ScanSubmissionCoordinator(
            records,
            uploads,
            CaptureSubmissionLinkStore.fromDirectory(linksDir),
        ) { _, _ -> calls++ }

        val firstResult = async { one.submitScan(request) }
        val secondResult = async { second.submitScan(request) }
        val outcomes = listOf(firstResult.await(), secondResult.await())

        assertEquals(1, calls)
        assertTrue(outcomes.any { it is ScanSubmissionCoordinator.EnqueueResult.Queued })
        assertTrue(outcomes.any { it is ScanSubmissionCoordinator.EnqueueResult.AlreadyQueued })
        assertEquals(1, outcomes.map { it.recordName }.distinct().size)
    }

    @Test
    fun allocatedIdsPersistInRecordStoreForIdempotencyKeys() = runTest {
        val recordFile = tmp.newFile("records_b.preferences_pb")
        val store = SubmissionRecordStore.fromFile(recordFile)
        val enqueued = mutableListOf<String>()
        val coordinator = ScanSubmissionCoordinator(
            recordStore = store,
            fileStore = PendingUploadFileStore.fromDirectory(tmp.newFolder("uploads_b")),
            captureLinkStore = CaptureSubmissionLinkStore.fromDirectory(tmp.newFolder("links_b")),
        ) { recordName, _ -> enqueued.add(recordName) }

        coordinator.beginNewScan()
        val name = coordinator.submitScan(
            ScanSubmissionCoordinator.Request(comicId = "c", acceptedSlotIds = emptyList()),
        )
        // The allocator persisted the key under the minted name at submit time.
        val key = store.getOrCreateRecordId(name.recordName)
        assertEquals(true, key.isNotBlank())
    }

    @Test
    fun capturedFilesReachTheDurableUploadManifest() = runTest {
        val uploadsDir = tmp.newFolder("uploads_c")
        val enqueued = mutableListOf<String>()
        val fileStore = PendingUploadFileStore.fromDirectory(uploadsDir)
        val coordinator = ScanSubmissionCoordinator(
            recordStore = SubmissionRecordStore.fromFile(tmp.newFile("records_c.preferences_pb")),
            fileStore = fileStore,
            captureLinkStore = CaptureSubmissionLinkStore.fromDirectory(tmp.newFolder("links_c")),
        ) { recordName, _ -> enqueued.add(recordName) }

        val filesBySlot = mapOf(
            "front_flat" to "/data/user/0/app/files/slot_front_1.jpg",
            "back_flat" to "/data/user/0/app/files/slot_back_1.jpg",
        )
        coordinator.beginNewScan()
        val name = coordinator.submitScan(
            ScanSubmissionCoordinator.Request(
                comicId = "comic-9",
                acceptedSlotIds = filesBySlot.keys.toList(),
                filesBySlot = filesBySlot,
            ),
        )
        // The manifest is readable by record name at engine run time, which is
        // exactly how SubmissionEngine resolves files after process death.
        assertEquals(filesBySlot, fileStore.load(name.recordName))
        // And the enqueued work is keyed by the same record name.
        assertEquals(name.recordName, enqueued.single())
    }

    @Test
    fun filesSecuredMilestoneRunsAfterManifestAndBeforeEnqueue() = runTest {
        val uploadsDir = tmp.newFolder("uploads_d")
        val fileStore = PendingUploadFileStore.fromDirectory(uploadsDir)
        val events = mutableListOf<String>()
        val coordinator = ScanSubmissionCoordinator(
            recordStore = SubmissionRecordStore.fromFile(tmp.newFile("records_d.preferences_pb")),
            fileStore = fileStore,
            captureLinkStore = CaptureSubmissionLinkStore.fromDirectory(tmp.newFolder("links_d")),
        ) { recordName, _ ->
            assertEquals(mapOf("front_flat" to "/tmp/front.jpg"), fileStore.load(recordName))
            events += "enqueued"
        }

        coordinator.submitScan(
            request = ScanSubmissionCoordinator.Request(
                comicId = "comic",
                acceptedSlotIds = listOf("front_flat"),
                filesBySlot = mapOf("front_flat" to "/tmp/front.jpg"),
            ),
            onFilesSecured = { events += "secured" },
        )

        assertEquals(listOf("secured", "enqueued"), events)
    }
}
