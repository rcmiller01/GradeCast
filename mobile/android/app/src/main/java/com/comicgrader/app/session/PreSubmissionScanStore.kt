package com.comicgrader.app.session

import android.content.Context
import android.util.AtomicFile
import com.comicgrader.app.jobs.CaptureFileEvidence
import com.comicgrader.app.network.SlotPlan
import com.comicgrader.app.network.comicGraderJson
import java.io.File
import java.io.FileOutputStream
import java.nio.file.Files
import java.nio.file.StandardCopyOption
import java.util.UUID
import java.util.concurrent.ConcurrentHashMap
import kotlinx.serialization.Serializable
import kotlinx.serialization.encodeToString

/**
 * Durable, app-private ownership record for an editable capture session.
 *
 * This intentionally precedes the WorkManager outbox.  It owns exactly one
 * scan while the user is capturing/reviewing images; after a verified local
 * handoff it becomes non-editable and the existing submission/link stores own
 * retries and receipt-gated cleanup.
 */
class PreSubmissionScanStore private constructor(
    private val captureRoot: File,
    private val ledgerDir: File,
    private val writer: LedgerWriter,
    private val reader: LedgerReader,
) {
    enum class Lifecycle { CAPTURING, READY, HANDOFF_PREPARED, ABANDONED, RECOVERY_BLOCKED }

    @Serializable
    data class PersistedSlot(
        val slotId: String,
        val capture: SlotCaptureState,
        /** Increments only after a native still is durably checkpointed. */
        val attemptOrdinal: Int = 0,
        val evidence: CaptureFileEvidence? = null,
        /** Durable user-authorized deletion intent for the retake crash window. */
        val retakePending: Boolean = false,
    )

    @Serializable
    data class Record(
        val recordName: String,
        val declaredPlan: SlotPlan,
        val effectivePlan: SlotPlan,
        val selectedSlotId: String,
        val slots: List<PersistedSlot>,
        val lifecycle: Lifecycle,
        /** Monotonic write sequence, reserved now for B6 telemetry linking. */
        val nextEventSequence: Long,
        /** True only when a bounded telemetry ledger could not retain a critical event. */
        val telemetryIncomplete: Boolean = false,
        val schemaVersion: Int = SCHEMA_VERSION,
    )

    sealed interface RestoreResult {
        data object None : RestoreResult
        data class Restored(val record: Record) : RestoreResult
        data class Blocked(val detail: String) : RestoreResult
    }

    /** Creates and durably owns a new scan before its first accepted still. */
    fun start(plan: SlotPlan, selectedSlotId: String): Record {
        when (val existing = restoreEditable()) {
            is RestoreResult.Restored -> error("an editable capture session already exists: ${existing.record.recordName}")
            is RestoreResult.Blocked -> error(existing.detail)
            RestoreResult.None -> Unit
        }
        require(plan.slots.any { it.id == selectedSlotId }) { "selected slot is not in plan" }
        val record = Record(
            recordName = "scan_${UUID.randomUUID()}",
            declaredPlan = plan,
            effectivePlan = plan,
            selectedSlotId = selectedSlotId,
            slots = plan.slots.sortedBy { it.order }.map { PersistedSlot(it.id, SlotCaptureState.Empty) },
            lifecycle = Lifecycle.CAPTURING,
            nextEventSequence = 1,
        )
        validate(record, record.recordName)
        write(record)
        return record
    }

    /**
     * Hashes a still only after proving it is a direct app-private capture
     * child. Call this off the main thread: JPEG hashing may be expensive.
     */
    fun evidenceForNativeCapture(file: File): CaptureFileEvidence {
        val root = captureRoot.canonicalFile
        val canonical = file.canonicalFile
        require(canonical.parentFile == root) { "capture file is outside the app-private capture root" }
        require(canonical.isFile && canonical.length() > 0L) { "capture file is missing or empty" }
        return CaptureFileEvidence.forPath(canonical.absolutePath).also { evidence ->
            require(evidence.exists && evidence.sizeBytes == canonical.length() && !evidence.sha256.isNullOrBlank()) {
                "could not establish capture evidence"
            }
        }
    }

    /** Writes the complete next snapshot. It never mutates a terminal record. */
    fun checkpoint(
        recordName: String,
        declaredPlan: SlotPlan,
        effectivePlan: SlotPlan,
        selectedSlotId: String,
        slots: List<PersistedSlot>,
        lifecycle: Lifecycle,
    ): Record = mutate(recordName) {
        val prior = load(recordName) ?: error("missing pre-submission scan record")
        require(prior.lifecycle == Lifecycle.CAPTURING || prior.lifecycle == Lifecycle.READY) {
            "capture record is no longer editable"
        }
        require(lifecycle == Lifecycle.CAPTURING || lifecycle == Lifecycle.READY) {
            "checkpoint cannot write terminal lifecycle"
        }
        val next = Record(
            recordName = recordName,
            declaredPlan = declaredPlan,
            effectivePlan = effectivePlan,
            selectedSlotId = selectedSlotId,
            slots = slots.sortedBy { slot -> effectivePlan.slots.first { it.id == slot.slotId }.order },
            lifecycle = lifecycle,
            nextEventSequence = prior.nextEventSequence + 1,
            telemetryIncomplete = prior.telemetryIncomplete,
        )
        validate(next, prior.recordName)
        write(next)
        next
    }

    /**
     * The handoff is durable only after the coordinator verified its manifest.
     * Rehash every owned original immediately before giving its lifecycle to
     * the outbox; otherwise a file changed after earlier review could be
     * uploaded under a terminal pre-submission receipt.
     */
    fun markHandoffPrepared(recordName: String): Record = mutate(recordName) {
        val prior = load(recordName) ?: error("missing pre-submission scan record")
        if (prior.lifecycle == Lifecycle.HANDOFF_PREPARED) return@mutate prior
        require(prior.lifecycle == Lifecycle.CAPTURING || prior.lifecycle == Lifecycle.READY) {
            "capture record is already terminal"
        }
        validateEvidence(prior)
        transitionTerminal(prior, Lifecycle.HANDOFF_PREPARED)
    }

    /**
     * Reserves, then durably advances, one event ordinal.  A process death
     * after this call may leave a gap, but can never reuse an ordinal for the
     * same scan.  B6 is allowed in all non-abandoned ownership phases because
     * upload receipts happen after handoff preparation.
     */
    fun reserveEventSequence(recordName: String): Long = mutate(recordName) {
        val prior = load(recordName) ?: error("missing pre-submission scan record")
        require(prior.lifecycle in setOf(Lifecycle.CAPTURING, Lifecycle.READY, Lifecycle.HANDOFF_PREPARED)) {
            "capture record cannot issue telemetry"
        }
        val reserved = prior.nextEventSequence
        write(prior.copy(nextEventSequence = reserved + 1))
        reserved
    }

    /** The receipt contract links an archive acknowledgement to the accepted
     * native-capture attempt without ever exposing a capture path or hash. */
    fun acceptedAttemptOrdinal(recordName: String, slotId: String): Int = mutate(recordName) {
        val record = load(recordName) ?: error("missing pre-submission scan record")
        val slot = record.slots.firstOrNull { it.slotId == slotId } ?: error("unknown capture slot")
        require(slot.capture == SlotCaptureState.Accepted && slot.attemptOrdinal > 0) {
            "archive receipt requires an accepted capture attempt"
        }
        slot.attemptOrdinal
    }

    /** Preserve an explicit uncertainty marker rather than silently dropping critical telemetry. */
    fun markTelemetryIncomplete(recordName: String): Record = mutate(recordName) {
        val prior = load(recordName) ?: error("missing pre-submission scan record")
        if (prior.telemetryIncomplete) return@mutate prior
        write(prior.copy(telemetryIncomplete = true, nextEventSequence = prior.nextEventSequence + 1))
        load(recordName) ?: error("telemetry marker was not persisted")
    }

    /** Abandonment preserves the evidence record and all JPEGs for later review. */
    fun markAbandoned(recordName: String): Record = transitionTerminal(recordName, Lifecycle.ABANDONED)

    /** Returns the one editable session, or blocks rather than guessing. */
    fun restoreEditable(): RestoreResult {
        val records = try {
            allRecords()
        } catch (error: Exception) {
            return RestoreResult.Blocked("Capture recovery evidence is unreadable. Keep all saved photos; do not delete or recapture them.")
        }
        val editable = records.filter { it.lifecycle == Lifecycle.CAPTURING || it.lifecycle == Lifecycle.READY }
        return when (editable.size) {
            0 -> RestoreResult.None
            1 -> {
                try {
                    val record = reconcileRetakeIntent(editable.single())
                    validateEvidence(record)
                    RestoreResult.Restored(record)
                } catch (_: Exception) {
                    // Do not rewrite a questionable ledger: any write failure or
                    // uncertain file is an evidence-preservation stop.
                    RestoreResult.Blocked("A saved capture file no longer matches its recovery record. Keep all photos and use saved-submission recovery; nothing was deleted.")
                }
            }
            else -> RestoreResult.Blocked("Multiple editable capture records exist. Keep all photos; choose recovery rather than starting another scan.")
        }
    }

    private fun transitionTerminal(recordName: String, lifecycle: Lifecycle): Record = mutate(recordName) {
        require(lifecycle == Lifecycle.HANDOFF_PREPARED || lifecycle == Lifecycle.ABANDONED)
        val prior = load(recordName) ?: error("missing pre-submission scan record")
        transitionTerminal(prior, lifecycle)
    }

    private fun transitionTerminal(prior: Record, lifecycle: Lifecycle): Record {
        require(lifecycle == Lifecycle.HANDOFF_PREPARED || lifecycle == Lifecycle.ABANDONED)
        // Coordinator recovery can replay a verified handoff callback after a
        // process death. It must be safe to acknowledge that same handoff
        // again, while every other terminal state remains immutable.
        if (lifecycle == Lifecycle.HANDOFF_PREPARED && prior.lifecycle == Lifecycle.HANDOFF_PREPARED) {
            return prior
        }
        require(prior.lifecycle == Lifecycle.CAPTURING || prior.lifecycle == Lifecycle.READY) {
            "capture record is already terminal"
        }
        val next = prior.copy(lifecycle = lifecycle, nextEventSequence = prior.nextEventSequence + 1)
        validate(next, prior.recordName)
        write(next)
        return next
    }

    private fun allRecords(): List<Record> {
        if (!ledgerDir.exists()) return emptyList()
        require(ledgerDir.isDirectory) { "capture ledger location is not a directory" }
        return reader.recordNames(ledgerDir)
            .sorted()
            .map { recordName ->
                comicGraderJson.decodeFromString<Record>(reader.read(fileFor(recordName))).also {
                    validate(it, recordName)
                }
            }
    }

    private fun load(recordName: String): Record? {
        val target = fileFor(recordName)
        val backup = File(target.parentFile, target.name + ".bak")
        if (!target.isFile && !backup.isFile) return null
        return comicGraderJson.decodeFromString<Record>(reader.read(target)).also { validate(it, recordName) }
    }

    private fun validate(record: Record, filenameRecordName: String) {
        require(record.schemaVersion == SCHEMA_VERSION) { "unsupported pre-submission capture schema" }
        require(record.recordName == filenameRecordName && SAFE_RECORD.matches(record.recordName)) {
            "capture record name mismatch"
        }
        require(record.nextEventSequence > 0) { "invalid capture event sequence" }
        val planIds = record.effectivePlan.slots.map { it.id }
        require(planIds.distinct().size == planIds.size && planIds.isNotEmpty()) { "invalid effective plan slots" }
        val persistedIds = record.slots.map { it.slotId }
        require(persistedIds.distinct().size == persistedIds.size) { "duplicate persisted capture slot" }
        require(persistedIds.toSet() == planIds.toSet()) { "capture slots do not match effective plan" }
        require(record.selectedSlotId in planIds) { "selected slot is not in effective plan" }
        record.slots.forEach { slot ->
            require(slot.attemptOrdinal >= 0) { "invalid attempt ordinal" }
            if (slot.capture == SlotCaptureState.Empty) {
                require(slot.evidence == null && !slot.retakePending) { "empty slot has capture evidence or retake intent" }
            } else {
                require(slot.evidence != null) { "captured slot is missing evidence" }
                val file = File(requireNotNull(slot.evidence).canonicalPath).canonicalFile
                require(file.parentFile == captureRoot.canonicalFile) { "capture evidence is outside the app-private capture root" }
                if (slot.retakePending) require(slot.capture == SlotCaptureState.Captured) {
                    "only a review-pending capture may have a retake intent"
                }
            }
        }
    }

    private fun validateEvidence(record: Record) {
        val root = captureRoot.canonicalFile
        record.slots.filter { it.capture != SlotCaptureState.Empty }.forEach { slot ->
            val evidence = requireNotNull(slot.evidence)
            val file = File(evidence.canonicalPath).canonicalFile
            require(file.parentFile == root && file.isFile && file.length() > 0L) { "unsafe or missing capture file" }
            val actual = CaptureFileEvidence.forPath(file.absolutePath)
            require(actual == evidence) { "capture file evidence changed" }
        }
    }

    /**
     * The only recovery path allowed to interpret a missing capture as a
     * completed deletion is an explicit, atomically written retake intent.
     */
    private fun reconcileRetakeIntent(record: Record): Record = mutate(record.recordName) {
        if (record.slots.none { it.retakePending }) return@mutate record
        val root = captureRoot.canonicalFile
        val reconciled = record.slots.map { slot ->
            if (!slot.retakePending) return@map slot
            val evidence = requireNotNull(slot.evidence)
            val file = File(evidence.canonicalPath).canonicalFile
            require(file.parentFile == root) { "unsafe retake capture path" }
            when {
                file.isFile -> {
                    require(CaptureFileEvidence.forPath(file.absolutePath) == evidence) {
                        "retake capture changed before recovery"
                    }
                    // The delete did not happen. Keep the exact image and
                    // reopen its review rather than silently discarding it.
                    slot.copy(retakePending = false)
                }
                file.exists() -> error("retake capture path is no longer a regular file")
                else -> {
                    // The delete completed before process death. The intent is
                    // the durable proof that Empty is safe to finalize.
                    slot.copy(capture = SlotCaptureState.Empty, evidence = null, retakePending = false)
                }
            }
        }
        val next = record.copy(slots = reconciled, nextEventSequence = record.nextEventSequence + 1)
        validate(next, record.recordName)
        write(next)
        next
    }

    private fun write(record: Record) {
        val target = fileFor(record.recordName)
        target.parentFile?.mkdirs()
        writer.write(target, comicGraderJson.encodeToString(record).encodeToByteArray())
    }

    /** Process-wide per-ledger lock: AtomicFile makes a write crash-safe, while this
     * lock makes read-modify-write sequence allocation serial across store instances. */
    private fun <T> mutate(recordName: String, block: () -> T): T =
        synchronized(MUTATION_LOCKS.getOrPut(fileFor(recordName).absolutePath) { Any() }, block)

    private fun fileFor(recordName: String): File {
        require(SAFE_RECORD.matches(recordName)) { "unsafe capture record name" }
        return File(ledgerDir, "$PREFIX$recordName$SUFFIX")
    }

    companion object {
        private const val SCHEMA_VERSION = 1
        private const val PREFIX = "capture_session_"
        private const val SUFFIX = ".json"
        private val SAFE_RECORD = Regex("scan_[a-f0-9-]{36}")
        private val MUTATION_LOCKS = ConcurrentHashMap<String, Any>()

        fun fromContext(context: Context): PreSubmissionScanStore =
            PreSubmissionScanStore(
                captureRoot = File(context.applicationContext.filesDir, "captures"),
                ledgerDir = File(context.applicationContext.filesDir, "capture_sessions"),
                writer = AndroidAtomicLedgerWriter,
                reader = AndroidAtomicLedgerReader,
            )

        /** JVM-test seam; uses fsync plus atomic rename rather than Android APIs. */
        fun fromDirectory(captureRoot: File, ledgerDir: File): PreSubmissionScanStore =
            PreSubmissionScanStore(captureRoot, ledgerDir, FsyncRenameLedgerWriter, BackupAwareLedgerReader)

        /** Instrumentation seam for an isolated subtree using production AtomicFile semantics. */
        fun fromDirectoryUsingAndroidAtomicFile(
            captureRoot: File,
            ledgerDir: File,
        ): PreSubmissionScanStore = PreSubmissionScanStore(
            captureRoot,
            ledgerDir,
            AndroidAtomicLedgerWriter,
            AndroidAtomicLedgerReader,
        )
    }
}

private interface LedgerWriter {
    fun write(target: File, bytes: ByteArray)
}

/** Lists base or AtomicFile backup records and reads the authoritative bytes. */
private interface LedgerReader {
    fun recordNames(directory: File): Set<String>
    fun read(baseFile: File): String
}

private fun recordNamesIncludingBackups(directory: File): Set<String> {
    val files = directory.listFiles() ?: error("capture ledger directory could not be listed")
    return files.mapNotNull { file ->
        val baseName = file.name.removeSuffix(".bak")
        if (baseName.startsWith("capture_session_") && baseName.endsWith(".json")) {
            baseName.removePrefix("capture_session_").removeSuffix(".json")
        } else {
            null
        }
    }.toSet()
}

/** Production reader: AtomicFile.openRead restores a prior .bak before read. */
private object AndroidAtomicLedgerReader : LedgerReader {
    override fun recordNames(directory: File): Set<String> = recordNamesIncludingBackups(directory)

    override fun read(baseFile: File): String = AtomicFile(baseFile).openRead().bufferedReader().use { it.readText() }
}

/** JVM test reader mirrors AtomicFile.openRead recovery, including promotion. */
private object BackupAwareLedgerReader : LedgerReader {
    override fun recordNames(directory: File): Set<String> = recordNamesIncludingBackups(directory)

    override fun read(baseFile: File): String {
        val backup = File(baseFile.parentFile, baseFile.name + ".bak")
        if (backup.isFile) {
            // AtomicFile.openRead first discards the interrupted base and
            // restores the backup. Do the same here so a later fsync write is
            // not permanently shadowed by a stale backup.
            if (baseFile.exists() && !baseFile.delete()) error("could not discard interrupted capture ledger")
            try {
                Files.move(
                    backup.toPath(),
                    baseFile.toPath(),
                    StandardCopyOption.ATOMIC_MOVE,
                    StandardCopyOption.REPLACE_EXISTING,
                )
            } catch (_: java.nio.file.AtomicMoveNotSupportedException) {
                Files.move(backup.toPath(), baseFile.toPath(), StandardCopyOption.REPLACE_EXISTING)
            }
        }
        return baseFile.readText()
    }
}

private object AndroidAtomicLedgerWriter : LedgerWriter {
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

private object FsyncRenameLedgerWriter : LedgerWriter {
    override fun write(target: File, bytes: ByteArray) {
        val temporary = File(target.parentFile, target.name + ".new")
        try {
            FileOutputStream(temporary).use { stream ->
                stream.write(bytes)
                stream.fd.sync()
            }
            Files.move(
                temporary.toPath(),
                target.toPath(),
                StandardCopyOption.ATOMIC_MOVE,
                StandardCopyOption.REPLACE_EXISTING,
            )
        } finally {
            temporary.delete()
        }
    }
}
