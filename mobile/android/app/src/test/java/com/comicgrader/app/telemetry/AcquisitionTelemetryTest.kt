package com.comicgrader.app.telemetry

import com.comicgrader.app.ui.capture.acquisitionCorrectionId
import com.comicgrader.app.network.comicGraderJson
import com.comicgrader.app.network.SlotGuide
import com.comicgrader.app.network.SlotPlan
import com.comicgrader.app.network.SlotPlanSlot
import com.comicgrader.app.session.PreSubmissionScanStore
import java.io.File
import java.util.Collections
import kotlinx.serialization.encodeToString
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

class AcquisitionTelemetryTest {
    @get:Rule val tmp = TemporaryFolder()

    @Test
    fun `corrupt ledger is not treated as empty or overwritten`() {
        val file = File(tmp.root, "events.json").apply { writeText("{corrupt") }
        val before = file.readText()
        assertThrows(Exception::class.java) {
            AcquisitionEventStore.fromFile(file).append(event(1, AcquisitionEventType.SESSION_STARTED))
        }
        assertEquals(before, file.readText())
    }

    @Test
    fun `backup only ledger recovers rather than losing pending events`() {
        val file = File(tmp.root, "events.json")
        val store = AcquisitionEventStore.fromFile(file)
        assertEquals(AcquisitionEventStore.AppendResult.Stored, store.append(event(1, AcquisitionEventType.SESSION_STARTED)))
        val backup = File(file.parentFile, file.name + ".bak")
        assertTrue(file.renameTo(backup))

        assertEquals(1, AcquisitionEventStore.fromFile(file).pending("scan").size)
    }

    @Test
    fun `write failure marks scan incomplete and preserves the blocking evidence`() {
        val scanStore = PreSubmissionScanStore.fromDirectory(
            tmp.newFolder("captures"),
            tmp.newFolder("scan-ledger"),
        )
        val scan = scanStore.start(oneSlotPlan(), "front_flat")
        val blockingFile = tmp.newFile("not-an-event-directory").apply { writeText("preserve-me") }
        val recorder = AcquisitionTelemetryRecorder(
            scanStore,
            AcquisitionEventStore.fromFile(File(blockingFile, "events.json")),
        )

        assertFalse(recorder.record(scan.recordName, AcquisitionEventType.SESSION_STARTED))
        val restored = scanStore.restoreEditable() as PreSubmissionScanStore.RestoreResult.Restored
        assertTrue(restored.record.telemetryIncomplete)
        assertEquals("preserve-me", blockingFile.readText())
    }

    @Test
    fun `mutations serialize across store instances without losing events`() {
        val file = File(tmp.root, "shared-events.json")
        val first = AcquisitionEventStore.fromFile(file)
        val second = AcquisitionEventStore.fromFile(file)
        val failures = Collections.synchronizedList(mutableListOf<Throwable>())
        val threads = (1..64).map { sequence ->
            Thread {
                runCatching {
                    val store = if (sequence % 2 == 0) first else second
                    assertEquals(
                        AcquisitionEventStore.AppendResult.Stored,
                        store.append(event(sequence, AcquisitionEventType.SESSION_STARTED)),
                    )
                }.exceptionOrNull()?.let(failures::add)
            }.apply { start() }
        }
        threads.forEach(Thread::join)

        assertTrue(failures.toString(), failures.isEmpty())
        assertEquals((1L..64L).toList(), AcquisitionEventStore.fromFile(file)
            .pending("scan").map { it.sequence }.sorted())

        val acknowledge = Thread {
            first.acknowledge(
                "scan",
                (1..32).map { "event-$it-${AcquisitionEventType.SESSION_STARTED}" }.toSet(),
            )
        }
        val append = Thread {
            second.append(event(65, AcquisitionEventType.SESSION_STARTED))
        }
        acknowledge.start()
        append.start()
        acknowledge.join()
        append.join()
        assertEquals((33L..65L).toList(), AcquisitionEventStore.fromFile(file)
            .pending("scan").map { it.sequence }.sorted())
    }

    @Test
    fun `local replay must be exact and event semantics are enforced`() {
        val store = AcquisitionEventStore.fromFile(File(tmp.root, "events.json"))
        val original = event(1, AcquisitionEventType.SESSION_STARTED)
        assertEquals(AcquisitionEventStore.AppendResult.Stored, store.append(original))
        assertEquals(AcquisitionEventStore.AppendResult.Stored, store.append(original))
        assertThrows(IllegalArgumentException::class.java) {
            store.append(original.copy(sequence = 2))
        }
        assertThrows(IllegalArgumentException::class.java) {
            AcquisitionEvent(
                scanId = "scan",
                sequence = 3,
                eventType = AcquisitionEventType.REVIEW_REJECTED,
                slot = AcquisitionSlot.FRONT_FLAT,
                attempt = 1,
            )
        }
    }

    @Test
    fun `critical lifecycle event evicts advisory shutter before refusing`() {
        val store = AcquisitionEventStore.fromFile(File(tmp.root, "events.json"))
        repeat(AcquisitionEventStore.MAX_EVENTS - 1) { index ->
            assertEquals(AcquisitionEventStore.AppendResult.Stored, store.append(event(index + 1, AcquisitionEventType.SESSION_STARTED)))
        }
        assertEquals(AcquisitionEventStore.AppendResult.Stored, store.append(event(9999, AcquisitionEventType.SHUTTER_COMPLETED)))
        assertEquals(AcquisitionEventStore.AppendResult.Stored, store.append(event(10000, AcquisitionEventType.REQUIRED_COMPLETE)))
        val pending = store.pending("scan")
        assertEquals(AcquisitionEventStore.MAX_EVENTS, pending.size)
        assertFalse(pending.any { it.eventType == AcquisitionEventType.SHUTTER_COMPLETED })
        assertTrue(pending.any { it.eventType == AcquisitionEventType.REQUIRED_COMPLETE })
    }

    @Test
    fun `all current correction ids map to finite protocol values`() {
        val known = mapOf(
            "no_book" to CorrectionId.NO_BOOK, "square_on" to CorrectionId.SQUARE_ON,
            "roll_cw" to CorrectionId.ROLL_CW, "roll_ccw" to CorrectionId.ROLL_CCW,
            "tilt_book" to CorrectionId.TILT_BOOK, "more_angle" to CorrectionId.MORE_ANGLE,
            "less_angle" to CorrectionId.LESS_ANGLE, "needs_calibration" to CorrectionId.NEEDS_CALIBRATION,
            "centerfold_square_on" to CorrectionId.CENTERFOLD_SQUARE_ON, "show_gutter" to CorrectionId.SHOW_GUTTER,
            "gutter_high" to CorrectionId.GUTTER_HIGH, "gutter_low" to CorrectionId.GUTTER_LOW,
            "outside_target" to CorrectionId.OUTSIDE_TARGET, "edge_lock" to CorrectionId.EDGE_LOCK,
            "hold_steady" to CorrectionId.HOLD_STEADY, "floor" to CorrectionId.FLOOR,
            "detector_unavailable" to CorrectionId.DETECTOR_UNAVAILABLE,
        )
        known.forEach { (raw, expected) -> assertEquals(expected, acquisitionCorrectionId(raw)) }
        assertEquals(CorrectionId.UNKNOWN, acquisitionCorrectionId("future_protocol_value"))
    }

    @Test
    fun `facts use the pinned snake case wire contract`() {
        val wire = comicGraderJson.encodeToString(
            AcquisitionFacts(
                detectorState = DetectorState.AVAILABLE,
                correctionId = CorrectionId.SQUARE_ON,
                frameLatency = FrameLatencyBucket.LT_34MS,
                timeInSlot = TimeInSlotBucket.LT_10S,
                qualityScore = QualityScoreBucket.HIGH,
                reviewOutcome = ReviewOutcome.ACCEPTED_COMPLETE,
            ),
        )
        assertTrue(wire.contains("detector_state"))
        assertTrue(wire.contains("correction_id"))
        assertTrue(wire.contains("frame_latency"))
        assertTrue(wire.contains("time_in_slot"))
        assertTrue(wire.contains("quality_score"))
        assertTrue(wire.contains("review_outcome"))
        assertFalse(wire.contains("detectorState"))
    }

    private fun event(sequence: Int, type: AcquisitionEventType): AcquisitionEvent {
        val slotEvent = type in setOf(
            AcquisitionEventType.SHUTTER_COMPLETED,
            AcquisitionEventType.REVIEW_ACCEPTED,
            AcquisitionEventType.REVIEW_REJECTED,
            AcquisitionEventType.ARCHIVE_RECEIPT_VERIFIED,
            AcquisitionEventType.ARCHIVE_RECEIPT_MISMATCH,
        )
        val facts = when (type) {
            AcquisitionEventType.REVIEW_ACCEPTED -> AcquisitionFacts(
                reviewOutcome = ReviewOutcome.ACCEPTED_COMPLETE,
            )
            AcquisitionEventType.REVIEW_REJECTED -> AcquisitionFacts(
                retakeReason = RetakeReason.OTHER_UNSPECIFIED,
            )
            else -> AcquisitionFacts()
        }
        return AcquisitionEvent(
            eventId = "event-$sequence-$type",
            scanId = "scan",
            sequence = sequence.toLong(),
            eventType = type,
            slot = if (slotEvent) AcquisitionSlot.FRONT_FLAT else null,
            attempt = if (slotEvent) 1 else null,
            facts = facts,
        )
    }

    private fun oneSlotPlan() = SlotPlan(
        name = "five_view_acquisition_v1",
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
                guide = SlotGuide(title = "front", body = "guide"),
            ),
        ),
    )
}
