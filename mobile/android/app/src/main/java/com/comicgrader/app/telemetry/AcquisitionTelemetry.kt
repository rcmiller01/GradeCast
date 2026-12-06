package com.comicgrader.app.telemetry

import android.content.Context
import android.util.AtomicFile
import com.comicgrader.app.network.comicGraderJson
import com.comicgrader.app.session.PreSubmissionScanStore
import java.io.File
import java.io.FileOutputStream
import java.nio.file.Files
import java.nio.file.StandardCopyOption
import java.util.UUID
import java.util.concurrent.ConcurrentHashMap
import kotlinx.serialization.Serializable
import kotlinx.serialization.SerialName
import kotlinx.serialization.encodeToString

/** B6's deliberately small, allowlisted acquisition vocabulary. */
@Serializable
enum class AcquisitionEventType {
    SESSION_STARTED,
    SHUTTER_COMPLETED,
    REVIEW_ACCEPTED,
    REVIEW_REJECTED,
    REQUIRED_COMPLETE,
    ARCHIVE_RECEIPT_VERIFIED,
    ARCHIVE_RECEIPT_MISMATCH,
    SUBMISSION_COMPLETE_QUEUED,
    UPLOAD_RETRY,
    UPLOAD_TERMINAL_FAILURE,
}

@Serializable
enum class ReviewOutcome { ACCEPTED_COMPLETE, ACCEPTED_UNRATED }

@Serializable
enum class RetakeReason {
    EDGE_CLIPPED,
    BORDER_TOO_SMALL,
    GLARE_REFLECTION,
    BLUR_MOTION,
    ORIENTATION_COMPOSITION,
    OTHER_UNSPECIFIED,
}

@Serializable
enum class DetectorState { AVAILABLE, UNAVAILABLE, CAPABILITY_FLOOR }

@Serializable
enum class AcquisitionSlot { FRONT_FLAT, BACK_FLAT, FRONT_ANGLED, BACK_ANGLED, CENTERFOLD }

@Serializable
enum class CorrectionId {
    NO_BOOK,
    SQUARE_ON,
    ROLL_CW,
    ROLL_CCW,
    TILT_BOOK,
    MORE_ANGLE,
    LESS_ANGLE,
    NEEDS_CALIBRATION,
    CENTERFOLD_SQUARE_ON,
    SHOW_GUTTER,
    GUTTER_HIGH,
    GUTTER_LOW,
    OUTSIDE_TARGET,
    EDGE_LOCK,
    HOLD_STEADY,
    FLOOR,
    DETECTOR_UNAVAILABLE,
    UNKNOWN,
}

@Serializable
enum class RegistrationBucket { UNKNOWN, ALIGNED, MISALIGNED }

@Serializable
enum class FrameLatencyBucket { UNKNOWN, LT_34MS, MS_34_66, MS_67_133, GE_134MS }

@Serializable
enum class TimeInSlotBucket { LT_10S, S_10_29, S_30_59, GE_60S }

@Serializable
enum class QualityScoreBucket { UNKNOWN, LOW, MEDIUM, HIGH }

/**
 * Only coarse, non-identifying facts may cross the device boundary.  There is
 * intentionally no image path, file name, hash, title, OCR, raw geometry,
 * device identifier, network identifier, or request path in this type.
 */
@Serializable
data class AcquisitionFacts(
    @SerialName("detector_state")
    val detectorState: DetectorState? = null,
    @SerialName("correction_id")
    val correctionId: CorrectionId? = null,
    val registration: RegistrationBucket? = null,
    @SerialName("frame_latency")
    val frameLatency: FrameLatencyBucket? = null,
    @SerialName("time_in_slot")
    val timeInSlot: TimeInSlotBucket? = null,
    @SerialName("quality_score")
    val qualityScore: QualityScoreBucket? = null,
    @SerialName("review_outcome")
    val reviewOutcome: ReviewOutcome? = null,
    @SerialName("retake_reason")
    val retakeReason: RetakeReason? = null,
)

@Serializable
data class AcquisitionEvent(
    val eventId: String = UUID.randomUUID().toString(),
    /** Device-local routing key; omitted from the server wire. */
    val scanId: String,
    val sequence: Long,
    val eventType: AcquisitionEventType,
    val slot: AcquisitionSlot? = null,
    val attempt: Int? = null,
    val contractVersion: String = CONTRACT_VERSION,
    val facts: AcquisitionFacts = AcquisitionFacts(),
) {
    init {
        require(sequence >= 0L) { "acquisition event sequence must be non-negative" }
        require(contractVersion == CONTRACT_VERSION) { "unsupported acquisition event contract" }
        require(attempt == null || attempt in 1..100) { "invalid acquisition attempt" }
        val slotEvent = eventType in SLOT_EVENTS
        require(slotEvent == (slot != null && attempt != null)) {
            "slot acquisition events require slot and attempt; scan events forbid them"
        }
        when (eventType) {
            AcquisitionEventType.REVIEW_ACCEPTED -> require(
                facts.reviewOutcome != null && facts.retakeReason == null,
            ) { "accepted review requires only review outcome" }
            AcquisitionEventType.REVIEW_REJECTED -> require(
                facts.retakeReason != null && facts.reviewOutcome == null,
            ) { "rejected review requires only retake reason" }
            else -> require(facts.reviewOutcome == null && facts.retakeReason == null) {
                "review facts are only allowed on review events"
            }
        }
    }

    companion object {
        const val CONTRACT_VERSION = "acquisition_event_v1"
        private val SLOT_EVENTS = setOf(
            AcquisitionEventType.SHUTTER_COMPLETED,
            AcquisitionEventType.REVIEW_ACCEPTED,
            AcquisitionEventType.REVIEW_REJECTED,
            AcquisitionEventType.ARCHIVE_RECEIPT_VERIFIED,
            AcquisitionEventType.ARCHIVE_RECEIPT_MISMATCH,
        )
    }
}

/**
 * Atomic, bounded, app-private event ledger.  It records only transition
 * events, so a normal five-view scan is tiny.  If all retained events are
 * critical, the newest one is refused and the owning scan is marked
 * telemetry-incomplete rather than silently discarding evidence.
 */
class AcquisitionEventStore private constructor(
    private val file: File,
    private val writer: EventWriter,
    private val reader: EventReader,
) {
    sealed interface AppendResult {
        data object Stored : AppendResult
        data object AdvisoryDropped : AppendResult
        data object CapacityExceeded : AppendResult
    }

    fun append(event: AcquisitionEvent): AppendResult = withLedgerLock {
        val events = readEvents()
        events.firstOrNull { it.eventId == event.eventId }?.let { existing ->
            require(existing == event) { "acquisition event id replay conflict" }
            return@withLedgerLock AppendResult.Stored
        }
        var next = events + event
        while ((next.size > MAX_EVENTS || encodedSize(next) > MAX_BYTES) && next.any { it.isAdvisory }) {
            next = next.toMutableList().apply { removeAt(indexOfFirst { it.isAdvisory }) }
        }
        if (next.size > MAX_EVENTS || encodedSize(next) > MAX_BYTES) {
            return@withLedgerLock if (event.isAdvisory) AppendResult.AdvisoryDropped else AppendResult.CapacityExceeded
        }
        write(next)
        AppendResult.Stored
    }

    fun pending(scanId: String, limit: Int = MAX_EVENTS): List<AcquisitionEvent> =
        withLedgerLock {
            readEvents().asSequence().filter { it.scanId == scanId }.take(limit).toList()
        }

    fun acknowledge(scanId: String, eventIds: Set<String>) = withLedgerLock {
        if (eventIds.isEmpty()) return@withLedgerLock
        write(readEvents().filterNot { it.scanId == scanId && it.eventId in eventIds })
    }

    private fun <T> withLedgerLock(block: () -> T): T =
        synchronized(LEDGER_LOCKS.getOrPut(file.canonicalPath) { Any() }, block)

    private fun readEvents(): List<AcquisitionEvent> {
        val backup = File(file.parentFile, file.name + ".bak")
        if (!file.isFile && !backup.isFile) return emptyList()
        return comicGraderJson.decodeFromString(reader.read(file))
    }

    private fun encodedSize(events: List<AcquisitionEvent>): Int =
        comicGraderJson.encodeToString(events).encodeToByteArray().size

    private fun write(events: List<AcquisitionEvent>) {
        file.parentFile?.mkdirs()
        writer.write(file, comicGraderJson.encodeToString(events).encodeToByteArray())
    }

    companion object {
        const val MAX_EVENTS = 1_000
        const val MAX_BYTES = 512 * 1024
        private val LEDGER_LOCKS = ConcurrentHashMap<String, Any>()

        fun fromContext(context: Context): AcquisitionEventStore = AcquisitionEventStore(
            File(context.applicationContext.filesDir, "telemetry/acquisition_events.json"),
            AndroidAtomicEventWriter,
            AndroidAtomicEventReader,
        )

        fun fromFile(file: File): AcquisitionEventStore = AcquisitionEventStore(
            file,
            FsyncRenameEventWriter,
            BackupAwareEventReader,
        )
    }
}

private val AcquisitionEvent.isAdvisory: Boolean
    get() = eventType == AcquisitionEventType.SHUTTER_COMPLETED

/** Couples B5's durable sequence reservation with B6's event persistence. */
class AcquisitionTelemetryRecorder(
    private val scanStore: PreSubmissionScanStore,
    private val eventStore: AcquisitionEventStore,
) {
    fun record(
        scanId: String,
        eventType: AcquisitionEventType,
        slot: AcquisitionSlot? = null,
        attempt: Int? = null,
        facts: AcquisitionFacts = AcquisitionFacts(),
    ): Boolean {
        return try {
            val sequence = scanStore.reserveEventSequence(scanId)
            when (eventStore.append(
                AcquisitionEvent(
                    scanId = scanId,
                    sequence = sequence,
                    eventType = eventType,
                    slot = slot,
                    attempt = attempt,
                    facts = facts,
                ),
            )) {
                AcquisitionEventStore.AppendResult.Stored -> true
                AcquisitionEventStore.AppendResult.AdvisoryDropped -> false
                AcquisitionEventStore.AppendResult.CapacityExceeded -> {
                    scanStore.markTelemetryIncomplete(scanId)
                    false
                }
            }
        } catch (_: Exception) {
            // A malformed ledger is an evidence-preservation stop: never
            // reinterpret it as empty or overwrite it on the next transition.
            runCatching { scanStore.markTelemetryIncomplete(scanId) }
            false
        }
    }

    fun pending(scanId: String): List<AcquisitionEvent> = eventStore.pending(scanId)

    fun acknowledge(scanId: String, eventIds: Set<String>) = eventStore.acknowledge(scanId, eventIds)

    /** Best-effort lookup used only for receipt linkage; failure must not block upload. */
    fun acceptedAttemptOrdinal(scanId: String, slotId: String): Int? =
        runCatching { scanStore.acceptedAttemptOrdinal(scanId, slotId) }.getOrNull()

    /** Marks missing critical telemetry without allowing that marker to affect capture/upload. */
    fun markIncomplete(scanId: String) {
        runCatching { scanStore.markTelemetryIncomplete(scanId) }
    }
}

private interface EventWriter { fun write(target: File, bytes: ByteArray) }
private interface EventReader { fun read(target: File): String }

private object AndroidAtomicEventWriter : EventWriter {
    override fun write(target: File, bytes: ByteArray) {
        val atomic = AtomicFile(target)
        var stream: FileOutputStream? = null
        try {
            stream = atomic.startWrite()
            stream.write(bytes)
            stream.fd.sync()
            atomic.finishWrite(stream)
            stream = null
        } catch (error: Exception) {
            stream?.let(atomic::failWrite)
            throw error
        }
    }
}

private object AndroidAtomicEventReader : EventReader {
    override fun read(target: File): String = AtomicFile(target).openRead().bufferedReader().use { it.readText() }
}

private object FsyncRenameEventWriter : EventWriter {
    override fun write(target: File, bytes: ByteArray) {
        val temporary = File(target.parentFile, target.name + ".new")
        try {
            FileOutputStream(temporary).use { stream -> stream.write(bytes); stream.fd.sync() }
            Files.move(temporary.toPath(), target.toPath(), StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING)
        } finally {
            temporary.delete()
        }
    }
}

private object BackupAwareEventReader : EventReader {
    override fun read(target: File): String {
        val backup = File(target.parentFile, target.name + ".bak")
        if (backup.isFile) {
            if (target.exists() && !target.delete()) error("could not discard interrupted telemetry ledger")
            Files.move(backup.toPath(), target.toPath(), StandardCopyOption.REPLACE_EXISTING)
        }
        return target.readText()
    }
}
