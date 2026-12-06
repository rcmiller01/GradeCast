package com.comicgrader.app.upload

import com.comicgrader.app.auth.AuthHeader
import com.comicgrader.app.auth.AuthHeaderInterceptor
import com.comicgrader.app.auth.IdentityProvider
import com.comicgrader.app.jobs.CaptureSubmissionLinkStore
import com.comicgrader.app.jobs.ScanSubmissionCoordinator
import com.comicgrader.app.jobs.SubmissionRecordStore
import com.comicgrader.app.jobs.sessionSubmissionSnapshot
import com.comicgrader.app.jobs.toCoordinatorRequest
import com.comicgrader.app.network.SlotGuide
import com.comicgrader.app.network.SlotPlan
import com.comicgrader.app.network.SlotPlanSlot
import com.comicgrader.app.session.PreSubmissionScanStore
import com.comicgrader.app.session.ScanSessionRepository
import com.comicgrader.app.session.SlotCaptureState
import com.comicgrader.app.telemetry.AcquisitionEventStore
import com.comicgrader.app.telemetry.AcquisitionEventType
import com.comicgrader.app.telemetry.AcquisitionFacts
import com.comicgrader.app.telemetry.AcquisitionSlot
import com.comicgrader.app.telemetry.AcquisitionTelemetryRecorder
import com.comicgrader.app.telemetry.ReviewOutcome
import com.comicgrader.app.telemetry.TelemetryEventStore
import kotlinx.coroutines.test.runTest
import okhttp3.OkHttpClient
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File
import java.security.MessageDigest

class CaptureUploadUseCaseTest {
    @get:Rule
    val tmp = TemporaryFolder()

    @Test
    fun `five slot archive receipts are hash checked before completion`() = runTest {
        val server = MockWebServer()
        val slots = listOf("front_flat", "back_flat", "front_angled", "back_angled", "centerfold")
        val files = slots.associateWith { slot ->
            File(tmp.root, "$slot.jpg").apply { writeBytes("jpeg-$slot".encodeToByteArray()) }
        }
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                return when {
                    request.path == "/capture-submissions" -> MockResponse().setBody(
                        """{"submission_id":"server-sub-1","client_submission_id":"client-sub-1","state":"draft"}""",
                    )
                    request.path?.startsWith("/capture-submissions/server-sub-1/slots/") == true -> {
                        val slot = request.path!!.substringAfterLast('/')
                        val file = files.getValue(slot)
                        val assetId = java.util.UUID.nameUUIDFromBytes(
                            "client-sub-1:$slot:${file.sha256()}".encodeToByteArray(),
                        ).toString()
                        MockResponse().setBody(
                            """{"submission_id":"server-sub-1","asset_id":"server-$slot","client_asset_id":"$assetId","slot":"$slot","revision":1,"byte_size":${file.length()},"sha256":"${file.sha256()}","archived_at":"2026-08-25T12:00:00Z"}""",
                        )
                    }
                    request.path == "/capture-submissions/server-sub-1/complete" ->
                        MockResponse().setBody(
                            """{"submission_id":"server-sub-1","state":"queued","job_id":"job-1","manifest_sha256":"${"a".repeat(64)}"}""",
                        )
                    request.path == "/capture-submissions/server-sub-1/events:batch" ->
                        MockResponse().setBody("""{"accepted_event_ids":[]}""")
                    else -> MockResponse().setResponseCode(404)
                }
            }
        }
        server.start()
        try {
            val identity = object : IdentityProvider {
                override fun userId() = "unused"
                override fun authHeaders() = listOf(AuthHeader("Authorization", "Bearer token"))
                override val isDevFallback = false
            }
            val client = OkHttpClient.Builder()
                .addInterceptor(AuthHeaderInterceptor(identity))
                .build()
            val useCase = CaptureUploadUseCase.create(
                server.url("/").toString(),
                client,
                TelemetryEventStore.fromFile(File(tmp.root, "telemetry.jsonl")),
            )

            val result = useCase.uploadFiles(
                acceptedSlotIds = slots,
                filesBySlot = files.mapValues { it.value.absolutePath },
                comicId = "client-sub-1",
                comicTitle = "",
                issueNumber = "",
                slotPlan = "raw_premium_v2",
            )

            assertTrue(result.allSucceeded)
            assertTrue(result.archiveReceiptsVerified)
            assertEquals("job-1", result.jobId)
            assertEquals(7, server.requestCount)
        } finally {
            server.shutdown()
        }
    }

    @Test
    fun `typed acquisition events flush with durable sequences and no generic telemetry`() = runTest {
        val fixture = durableTelemetryFixture("typed")
        val server = MockWebServer()
        val eventBodies = java.util.Collections.synchronizedList(mutableListOf<String>())
        server.dispatcher = telemetryDispatcher(fixture, eventBodies, deferFirstAck = true)
        server.start()
        try {
            val result = CaptureUploadUseCase.create(
                server.url("/").toString(),
                authenticatedClient(),
                TelemetryEventStore.fromFile(File(tmp.root, "typed-legacy.jsonl")),
                fixture.recorder,
            ).uploadFiles(
                acceptedSlotIds = listOf("front_flat"),
                filesBySlot = mapOf("front_flat" to fixture.file.absolutePath),
                comicId = fixture.scanId,
                comicTitle = "must-not-enter-events",
                issueNumber = "123",
                slotPlan = fixture.plan.name,
            )

            assertTrue(result.allSucceeded)
            assertEquals(3, eventBodies.size)
            val wire = eventBodies.joinToString("\n")
            assertTrue(wire.contains("session_started"))
            assertTrue(wire.contains("review_accepted"))
            assertTrue(wire.contains("archive_receipt_verified"))
            assertTrue(wire.contains("submission_complete_queued"))
            assertTrue(wire.contains("\"review_outcome\":\"ACCEPTED_COMPLETE\""))
            assertTrue(wire.contains("\"attempt\":1"))
            listOf(
                fixture.scanId,
                fixture.file.absolutePath,
                "must-not-enter-events",
                "requestPath",
                "network",
                "device_model",
                "sha256",
                "ocr",
            ).forEach { sentinel -> assertFalse("leaked $sentinel", wire.contains(sentinel)) }
            val identities = eventBodies.flatMap(::eventIdentityPairs)
            val sequencesById = identities.groupBy({ it.first }, { it.second })
            assertTrue("the deferred ACK must exercise an exact event-id replay", sequencesById.any { it.value.size > 1 })
            assertTrue(sequencesById.values.all { it.distinct().size == 1 })
            assertEquals(sequencesById.size, sequencesById.values.map { it.first() }.distinct().size)
            assertTrue(fixture.recorder.pending(fixture.scanId).isEmpty())
        } finally {
            server.shutdown()
        }
    }

    @Test
    fun `terminal upload failure is flushed without replacing the upload result`() = runTest {
        val fixture = durableTelemetryFixture("terminal")
        val server = MockWebServer()
        val eventBodies = java.util.Collections.synchronizedList(mutableListOf<String>())
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse = when {
                request.path == "/capture-submissions" -> MockResponse().setBody(
                    """{"submission_id":"server-${fixture.scanId}","client_submission_id":"${fixture.scanId}","state":"draft"}""",
                )
                request.path?.endsWith("/events:batch") == true -> acknowledgeEvents(request, eventBodies)
                request.path?.contains("/slots/front_flat") == true -> MockResponse().setResponseCode(422)
                else -> MockResponse().setResponseCode(404)
            }
        }
        server.start()
        try {
            val result = CaptureUploadUseCase.create(
                server.url("/").toString(),
                authenticatedClient(),
                TelemetryEventStore.fromFile(File(tmp.root, "terminal-legacy.jsonl")),
                fixture.recorder,
            ).uploadFiles(
                acceptedSlotIds = listOf("front_flat"),
                filesBySlot = mapOf("front_flat" to fixture.file.absolutePath),
                comicId = fixture.scanId,
                comicTitle = "",
                issueNumber = "",
                slotPlan = fixture.plan.name,
            )

            assertEquals(GradeFailureKind.Terminal, result.failureKind)
            assertTrue(eventBodies.last().contains("upload_terminal_failure"))
            assertTrue(fixture.recorder.pending(fixture.scanId).isEmpty())
        } finally {
            server.shutdown()
        }
    }

    @Test
    fun `transient upload failure flushes retry event and preserves transient result`() = runTest {
        val fixture = durableTelemetryFixture("transient")
        val server = MockWebServer()
        val eventBodies = java.util.Collections.synchronizedList(mutableListOf<String>())
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse = when {
                request.path == "/capture-submissions" -> MockResponse().setBody(
                    """{"submission_id":"server-${fixture.scanId}","client_submission_id":"${fixture.scanId}","state":"draft"}""",
                )
                request.path?.endsWith("/events:batch") == true -> acknowledgeEvents(request, eventBodies)
                request.path?.contains("/slots/front_flat") == true -> MockResponse().setResponseCode(503)
                else -> MockResponse().setResponseCode(404)
            }
        }
        server.start()
        try {
            val result = CaptureUploadUseCase.create(
                server.url("/").toString(),
                authenticatedClient(),
                TelemetryEventStore.fromFile(File(tmp.root, "transient-legacy.jsonl")),
                fixture.recorder,
            ).uploadFiles(
                acceptedSlotIds = listOf("front_flat"),
                filesBySlot = mapOf("front_flat" to fixture.file.absolutePath),
                comicId = fixture.scanId,
                comicTitle = "",
                issueNumber = "",
                slotPlan = fixture.plan.name,
            )

            assertEquals(GradeFailureKind.Transient, result.failureKind)
            assertTrue(eventBodies.last().contains("upload_retry"))
            assertTrue(fixture.recorder.pending(fixture.scanId).isEmpty())
        } finally {
            server.shutdown()
        }
    }

    @Test
    fun `corrupt acquisition ledger cannot block image upload or be overwritten`() = runTest {
        val fixture = durableTelemetryFixture("corrupt-upload")
        fixture.eventFile.writeText("{corrupt")
        val server = MockWebServer()
        val eventBodies = java.util.Collections.synchronizedList(mutableListOf<String>())
        server.dispatcher = telemetryDispatcher(fixture, eventBodies)
        server.start()
        try {
            val result = CaptureUploadUseCase.create(
                server.url("/").toString(),
                authenticatedClient(),
                TelemetryEventStore.fromFile(File(tmp.root, "corrupt-upload-legacy.jsonl")),
                fixture.recorder,
            ).uploadFiles(
                acceptedSlotIds = listOf("front_flat"),
                filesBySlot = mapOf("front_flat" to fixture.file.absolutePath),
                comicId = fixture.scanId,
                comicTitle = "",
                issueNumber = "",
                slotPlan = fixture.plan.name,
            )

            assertTrue(result.allSucceeded)
            assertEquals("{corrupt", fixture.eventFile.readText())
            assertTrue(eventBodies.isEmpty())
        } finally {
            server.shutdown()
        }
    }

    @Test
    fun `reviewed jpeg path reaches coordinator and exact upload body with receipt sha`() = runTest {
        val server = MockWebServer()
        val nativeBytes = byteArrayOf(0x00, 0x11, 0x22, 0x7f) +
            "reviewed-native-jpeg".encodeToByteArray()
        val reviewedFile = File(tmp.root, "reviewed-front-flat.jpg").apply {
            writeBytes(nativeBytes)
        }
        val expectedSha = reviewedFile.sha256()
        var uploadedRequest: RecordedRequest? = null
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse = when {
                request.path == "/capture-submissions" -> MockResponse().setBody(
                    """{"submission_id":"server-reviewed-1","client_submission_id":"reviewed-scan","state":"draft"}""",
                )
                request.path == "/capture-submissions/server-reviewed-1/slots/front_flat" -> {
                    uploadedRequest = request
                    val assetId = java.util.UUID.nameUUIDFromBytes(
                        "reviewed-scan:front_flat:$expectedSha".encodeToByteArray(),
                    ).toString()
                    MockResponse().setBody(
                        """{"submission_id":"server-reviewed-1","asset_id":"asset-front-flat","client_asset_id":"$assetId","slot":"front_flat","revision":1,"byte_size":${reviewedFile.length()},"sha256":"$expectedSha","archived_at":"2026-09-04T12:00:00Z"}""",
                    )
                }
                request.path == "/capture-submissions/server-reviewed-1/complete" ->
                    MockResponse().setBody(
                        """{"submission_id":"server-reviewed-1","state":"queued","job_id":"job-reviewed-1","manifest_sha256":"${"a".repeat(64)}"}""",
                    )
                else -> MockResponse().setResponseCode(404)
            }
        }
        server.start()
        try {
            val identity = object : IdentityProvider {
                override fun userId() = "unused"
                override fun authHeaders() = listOf(AuthHeader("Authorization", "Bearer token"))
                override val isDevFallback = false
            }
            val client = OkHttpClient.Builder()
                .addInterceptor(AuthHeaderInterceptor(identity))
                .build()
            val uploadUseCase = CaptureUploadUseCase.create(
                server.url("/").toString(),
                client,
                TelemetryEventStore.fromFile(File(tmp.root, "review-identity-telemetry.jsonl")),
            )

            val session = ScanSessionRepository()
            session.start(
                SlotPlan(
                    name = "raw_premium_v2",
                    version = 1,
                    deprecated = false,
                    slots = listOf(
                        SlotPlanSlot(
                            id = "front_flat",
                            archetype = "flat",
                            order = 1,
                            requiredForCapture = true,
                            requiredForFinalization = true,
                            guideTextKey = null,
                            guide = SlotGuide(title = "front_flat", body = "guide"),
                        ),
                    ),
                ),
            )
            session.capture("front_flat")
            session.accept("front_flat")
            val snapshot = sessionSubmissionSnapshot(
                state = session.state.value,
                comicId = "reviewed-scan",
                filesBySlot = mapOf("front_flat" to reviewedFile.absolutePath),
            )
            assertTrue(snapshot != null)

            val recordStore = SubmissionRecordStore.fromFile(tmp.newFile("review-identity-records.preferences_pb"))
            val fileStore = PendingUploadFileStore.fromDirectory(tmp.newFolder("review-identity-uploads"))
            val linkStore = CaptureSubmissionLinkStore.fromDirectory(tmp.newFolder("review-identity-links"))
            var uploadResult: UploadSeamResult? = null
            val coordinator = ScanSubmissionCoordinator(recordStore, fileStore, linkStore) { _, request ->
                uploadResult = uploadUseCase.uploadFiles(
                    acceptedSlotIds = request.acceptedSlotIds,
                    filesBySlot = request.filesBySlot,
                    comicId = request.comicId,
                    comicTitle = request.comicTitle,
                    issueNumber = request.issueNumber,
                    slotPlan = request.slotPlan,
                )
                assertTrue(uploadResult!!.allSucceeded)
                assertTrue(uploadResult!!.archiveReceiptsVerified)
            }

            val enqueue = coordinator.submitScan(snapshot!!.toCoordinatorRequest())
            assertTrue(enqueue is ScanSubmissionCoordinator.EnqueueResult.Queued)
            assertTrue(uploadResult!!.allSucceeded)
            val evidence = linkStore.all().single().payload.filesBySlot.getValue("front_flat")
            assertEquals(reviewedFile.canonicalPath, evidence.canonicalPath)
            assertEquals(expectedSha, evidence.sha256)
            val body = uploadedRequest!!.body.readByteArray()
            assertTrue(
                "multipart body must contain the reviewed JPEG bytes",
                body.containsSubsequence(nativeBytes),
            )
        } finally {
            server.shutdown()
        }
    }

    @Test
    fun `missing capture plan is actionable and never substituted`() = runTest {
        val server = MockWebServer()
        server.start()
        try {
            val identity = object : IdentityProvider {
                override fun userId() = "unused"
                override fun authHeaders() = listOf(AuthHeader("Authorization", "Bearer token"))
                override val isDevFallback = false
            }
            val useCase = CaptureUploadUseCase.create(
                server.url("/").toString(),
                OkHttpClient.Builder().addInterceptor(AuthHeaderInterceptor(identity)).build(),
                TelemetryEventStore.fromFile(File(tmp.root, "missing-plan-telemetry.jsonl")),
            )

            val result = useCase.uploadFiles(
                acceptedSlotIds = listOf("front_flat"),
                filesBySlot = emptyMap(),
                comicId = "client-sub-1",
                comicTitle = "",
                issueNumber = "",
                slotPlan = null,
            )

            assertEquals(GradeFailureKind.Terminal, result.failureKind)
            assertTrue(result.failureDetail!!.contains("choose a plan"))
            assertEquals(0, server.requestCount)
        } finally {
            server.shutdown()
        }
    }

    @Test
    fun `rejected server plan tells the user to refresh capture settings`() = runTest {
        val server = MockWebServer()
        server.enqueue(MockResponse().setResponseCode(422))
        server.start()
        try {
            val identity = object : IdentityProvider {
                override fun userId() = "unused"
                override fun authHeaders() = listOf(AuthHeader("Authorization", "Bearer token"))
                override val isDevFallback = false
            }
            val useCase = CaptureUploadUseCase.create(
                server.url("/").toString(),
                OkHttpClient.Builder().addInterceptor(AuthHeaderInterceptor(identity)).build(),
                TelemetryEventStore.fromFile(File(tmp.root, "rejected-plan-telemetry.jsonl")),
            )

            val result = useCase.uploadFiles(
                acceptedSlotIds = listOf("front_flat"),
                filesBySlot = emptyMap(),
                comicId = "client-sub-2",
                comicTitle = "",
                issueNumber = "",
                slotPlan = "old_plan",
            )

            assertEquals(GradeFailureKind.Terminal, result.failureKind)
            assertTrue(result.failureDetail!!.contains("Refresh capture settings"))
            assertEquals(1, server.requestCount)
        } finally {
            server.shutdown()
        }
    }

    private data class DurableTelemetryFixture(
        val plan: SlotPlan,
        val scanId: String,
        val file: File,
        val eventFile: File,
        val recorder: AcquisitionTelemetryRecorder,
    )

    private fun durableTelemetryFixture(prefix: String): DurableTelemetryFixture {
        val captureRoot = tmp.newFolder("$prefix-captures")
        val preSubmission = PreSubmissionScanStore.fromDirectory(
            captureRoot,
            tmp.newFolder("$prefix-ledger"),
        )
        val plan = oneSlotPlan("five_view_acquisition_v1")
        val started = preSubmission.start(plan, "front_flat")
        val eventFile = File(tmp.root, "$prefix-acquisition.json")
        val eventStore = AcquisitionEventStore.fromFile(eventFile)
        val recorder = AcquisitionTelemetryRecorder(preSubmission, eventStore)
        assertTrue(recorder.record(started.recordName, AcquisitionEventType.SESSION_STARTED))
        val file = File(captureRoot, "front_flat.jpg").apply { writeBytes("jpeg-$prefix".encodeToByteArray()) }
        val evidence = preSubmission.evidenceForNativeCapture(file)
        preSubmission.checkpoint(
            started.recordName,
            plan,
            plan,
            "front_flat",
            listOf(
                PreSubmissionScanStore.PersistedSlot(
                    "front_flat",
                    SlotCaptureState.Accepted,
                    attemptOrdinal = 1,
                    evidence = evidence,
                ),
            ),
            PreSubmissionScanStore.Lifecycle.READY,
        )
        assertTrue(
            recorder.record(
                started.recordName,
                AcquisitionEventType.REVIEW_ACCEPTED,
                AcquisitionSlot.FRONT_FLAT,
                attempt = 1,
                facts = AcquisitionFacts(reviewOutcome = ReviewOutcome.ACCEPTED_COMPLETE),
            ),
        )
        preSubmission.markHandoffPrepared(started.recordName)
        return DurableTelemetryFixture(plan, started.recordName, file, eventFile, recorder)
    }

    private fun telemetryDispatcher(
        fixture: DurableTelemetryFixture,
        eventBodies: MutableList<String>,
        deferFirstAck: Boolean = false,
    ): Dispatcher = object : Dispatcher() {
        private val sequenceByEventId = mutableMapOf<String, Long>()
        private val eventIdBySequence = mutableMapOf<Long, String>()
        private var eventBatchCount = 0

        override fun dispatch(request: RecordedRequest): MockResponse = when {
            request.path == "/capture-submissions" -> MockResponse().setBody(
                """{"submission_id":"server-${fixture.scanId}","client_submission_id":"${fixture.scanId}","state":"draft"}""",
            )
            request.path?.endsWith("/events:batch") == true -> {
                val body = request.body.readUtf8()
                eventBodies += body
                val identities = eventIdentityPairs(body)
                val conflicts = identities.any { (eventId, sequence) ->
                    sequenceByEventId[eventId]?.let { it != sequence } == true ||
                        eventIdBySequence[sequence]?.let { it != eventId } == true
                }
                if (conflicts) {
                    MockResponse().setResponseCode(409)
                } else {
                    identities.forEach { (eventId, sequence) ->
                        sequenceByEventId[eventId] = sequence
                        eventIdBySequence[sequence] = eventId
                    }
                    eventBatchCount += 1
                    val accepted = if (deferFirstAck && eventBatchCount == 1) emptyList()
                    else identities.map { it.first }
                    MockResponse().setBody(
                        accepted.joinToString(
                            prefix = "{\"accepted_event_ids\":[",
                            postfix = "]}",
                        ) { "\"$it\"" },
                    )
                }
            }
            request.path?.contains("/slots/front_flat") == true -> {
                val assetId = java.util.UUID.nameUUIDFromBytes(
                    "${fixture.scanId}:front_flat:${fixture.file.sha256()}".encodeToByteArray(),
                ).toString()
                MockResponse().setBody(
                    """{"submission_id":"server-${fixture.scanId}","asset_id":"asset-front","client_asset_id":"$assetId","slot":"front_flat","revision":1,"byte_size":${fixture.file.length()},"sha256":"${fixture.file.sha256()}","archived_at":"2026-09-04T12:00:00Z"}""",
                )
            }
            request.path?.endsWith("/complete") == true -> MockResponse().setBody(
                """{"submission_id":"server-${fixture.scanId}","state":"queued","job_id":"job-1","manifest_sha256":"${"a".repeat(64)}"}""",
            )
            else -> MockResponse().setResponseCode(404)
        }
    }

    private fun acknowledgeEvents(
        request: RecordedRequest,
        eventBodies: MutableList<String>,
    ): MockResponse {
        val body = request.body.readUtf8()
        eventBodies += body
        val ids = Regex("\\\"event_id\\\":\\\"([^\\\"]+)\\\"").findAll(body)
            .map { it.groupValues[1] }
            .joinToString(prefix = "[", postfix = "]") { "\"$it\"" }
        return MockResponse().setBody("""{"accepted_event_ids":$ids}""")
    }

    private fun eventIdentityPairs(body: String): List<Pair<String, Long>> {
        val ids = Regex("\\\"event_id\\\":\\\"([^\\\"]+)\\\"").findAll(body)
            .map { it.groupValues[1] }.toList()
        val sequences = Regex("\\\"sequence\\\":(\\d+)").findAll(body)
            .map { it.groupValues[1].toLong() }.toList()
        assertEquals(ids.size, sequences.size)
        return ids.zip(sequences)
    }

    private fun authenticatedClient(): OkHttpClient {
        val identity = object : IdentityProvider {
            override fun userId() = "unused"
            override fun authHeaders() = listOf(AuthHeader("Authorization", "Bearer token"))
            override val isDevFallback = false
        }
        return OkHttpClient.Builder().addInterceptor(AuthHeaderInterceptor(identity)).build()
    }
}

private fun oneSlotPlan(name: String) = SlotPlan(
    name = name,
    version = 1,
    deprecated = false,
    slots = listOf(
        SlotPlanSlot(
            id = "front_flat",
            archetype = "flat",
            order = 1,
            requiredForCapture = true,
            requiredForFinalization = true,
            guideTextKey = null,
            guide = SlotGuide(title = "front_flat", body = "guide"),
        ),
    ),
)

private fun File.sha256(): String {
    val digest = MessageDigest.getInstance("SHA-256").digest(readBytes())
    return digest.joinToString("") { "%02x".format(it) }
}

private fun ByteArray.containsSubsequence(needle: ByteArray): Boolean =
    if (needle.isEmpty()) true else indices.any { start ->
        start + needle.size <= size && needle.indices.all { offset -> this[start + offset] == needle[offset] }
    }
