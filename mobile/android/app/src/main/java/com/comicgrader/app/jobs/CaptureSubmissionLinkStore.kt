package com.comicgrader.app.jobs

import android.content.Context
import android.util.AtomicFile
import com.comicgrader.app.network.comicGraderJson
import java.io.File
import java.io.FileOutputStream
import java.security.MessageDigest
import java.nio.file.Files
import java.nio.file.StandardCopyOption
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.serialization.Serializable
import kotlinx.serialization.encodeToString

/**
 * Local ownership ledger between an accepted capture session and its durable
 * upload record.  It is deliberately separate from both the upload manifest
 * and PendingSubmissionStore: a process can die after the capture intent is
 * recorded but before WorkManager's pending marker is written.
 *
 * This store never submits, retries, deletes, or reopens a capture session.
 * Its only recovery operation is a read-only lookup of an immutable payload
 * fingerprint.  A PREPARED record is therefore an uncertainty stop, not a
 * permission to enqueue the same photos again.
 */
class CaptureSubmissionLinkStore private constructor(
    private val dir: File,
    private val beforeCommit: ((Link) -> Unit)? = null,
    private val writer: LinkWriter,
) {

    enum class Phase { PREPARED, ENQUEUED }

    @Serializable
    data class Payload(
        val comicId: String,
        val comicTitle: String,
        val issueNumber: String,
        val slotPlan: String?,
        /** Sorted so map iteration order can never create a new identity. */
        val acceptedSlotIds: List<String>,
        /** Slot id -> immutable-at-capture evidence, not just a mutable path. */
        val filesBySlot: Map<String, CaptureFileEvidence>,
        val fingerprint: String,
    )

    @Serializable
    data class Link(
        val recordName: String,
        val payload: Payload,
        val phase: Phase,
        val schemaVersion: Int = SCHEMA_VERSION,
    )

    @Serializable
    private data class FingerprintMaterial(
        val comicId: String,
        val comicTitle: String,
        val issueNumber: String,
        val slotPlan: String?,
        val acceptedSlotIds: List<String>,
        val filesBySlot: Map<String, CaptureFileEvidence>,
    )

    /** Builds the canonical request identity off the caller's dispatcher. */
    suspend fun payloadFor(request: ScanSubmissionCoordinator.Request): Payload =
        withContext(Dispatchers.IO) {
            val slots = request.acceptedSlotIds.distinct().sorted()
            val evidence = request.filesBySlot.toSortedMap().mapValues { (_, path) ->
                CaptureFileEvidence.forPath(path)
            }
            val material = FingerprintMaterial(
                request.comicId,
                request.comicTitle,
                request.issueNumber,
                request.slotPlan,
                slots,
                evidence,
            )
            Payload(
                comicId = request.comicId,
                comicTitle = request.comicTitle,
                issueNumber = request.issueNumber,
                slotPlan = request.slotPlan,
                acceptedSlotIds = slots,
                filesBySlot = evidence,
                fingerprint = fingerprintFor(material),
            )
        }

    /** Read-only lookup used before allocating any fresh record name. */
    suspend fun findByPayload(payload: Payload): Link? = withContext(Dispatchers.IO) {
        allInternal().firstOrNull { it.payload.fingerprint == payload.fingerprint }
    }

    /** Read-only ownership check for an in-memory coordinator record. */
    suspend fun findByRecord(recordName: String): Link? = withContext(Dispatchers.IO) {
        load(recordName)
    }

    /** A different request must never take ownership of the same original. */
    suspend fun findOverlappingPath(payload: Payload): Link? = withContext(Dispatchers.IO) {
        val paths = payload.filesBySlot.values.map(CaptureFileEvidence::canonicalPath).toSet()
        if (paths.isEmpty()) null else allInternal().firstOrNull { link ->
            link.payload.filesBySlot.values.any { it.canonicalPath in paths }
        }
    }

    /** Coordinates recreated coordinator instances inside the app process. */
    suspend fun <T> withOwnershipLock(block: suspend () -> T): T = ownershipMutex.withLock { block() }

    /** Read-only launch reconciliation source, independent of pending state. */
    suspend fun all(): List<Link> = withContext(Dispatchers.IO) { allInternal() }

    /**
     * Records an intent before the upload manifest.  A record name can only
     * ever point at one payload; attempting to rewrite it fails closed.
     */
    suspend fun prepare(recordName: String, payload: Payload): Link = withContext(Dispatchers.IO) {
        val existing = load(recordName)
        when {
            existing == null -> Link(recordName, payload, Phase.PREPARED).also(::write)
            existing.payload.fingerprint == payload.fingerprint -> existing
            else -> error("record $recordName already belongs to a different capture payload")
        }
    }

    /** Marks a carrier-confirmed enqueue; never mutates the payload. */
    suspend fun markEnqueued(recordName: String, payload: Payload): Link = withContext(Dispatchers.IO) {
        val existing = load(recordName)
            ?: error("missing prepared capture link for $recordName")
        check(existing.payload.fingerprint == payload.fingerprint) {
            "refusing to change capture payload for $recordName"
        }
        if (existing.phase == Phase.ENQUEUED) existing
        else existing.copy(phase = Phase.ENQUEUED).also(::write)
    }

    private fun allInternal(): List<Link> =
        when {
            !dir.exists() -> emptyArray()
            !dir.isDirectory -> error("capture link location is not a directory")
            else -> dir.listFiles { file -> file.name.startsWith(PREFIX) && file.name.endsWith(SUFFIX) }
                ?: error("capture link directory could not be listed")
        }
            .sortedBy { it.name }
            .map { file ->
                val link = comicGraderJson.decodeFromString<Link>(file.readText())
                validate(link, file.name.removePrefix(PREFIX).removeSuffix(SUFFIX))
                link
            }

    private fun load(recordName: String): Link? {
        val file = fileFor(recordName)
        if (!file.exists()) return null
        return comicGraderJson.decodeFromString<Link>(file.readText()).also {
            validate(it, recordName)
        }
    }

    private fun write(link: Link) {
        val target = fileFor(link.recordName)
        target.parentFile?.mkdirs()
        writer.write(target, comicGraderJson.encodeToString(link).encodeToByteArray()) {
            beforeCommit?.invoke(link)
        }
    }

    private fun validate(link: Link, filenameRecordName: String) {
        require(link.schemaVersion == SCHEMA_VERSION) { "unsupported capture link schema" }
        require(link.recordName == filenameRecordName) { "capture link filename does not match record" }
        require(link.recordName.all { it.isLetterOrDigit() || it == '-' || it == '_' }) {
            "illegal record name"
        }
        val material = FingerprintMaterial(
            link.payload.comicId,
            link.payload.comicTitle,
            link.payload.issueNumber,
            link.payload.slotPlan,
            link.payload.acceptedSlotIds,
            link.payload.filesBySlot.toSortedMap(),
        )
        require(link.payload.acceptedSlotIds == link.payload.acceptedSlotIds.distinct().sorted()) {
            "capture link slots are not canonical"
        }
        require(link.payload.fingerprint == fingerprintFor(material)) {
            "capture link fingerprint does not match payload"
        }
    }

    private fun fileFor(recordName: String): File {
        require(recordName.all { it.isLetterOrDigit() || it == '-' || it == '_' }) {
            "illegal record name"
        }
        return File(dir, "$PREFIX$recordName$SUFFIX")
    }

    companion object {
        private const val PREFIX = "capture_link_"
        private const val SUFFIX = ".json"
        private const val SCHEMA_VERSION = 1
        private val ownershipMutex = Mutex()

        private fun fingerprintFor(material: FingerprintMaterial): String =
            MessageDigest.getInstance("SHA-256")
                .digest(comicGraderJson.encodeToString(material).encodeToByteArray())
                .joinToString("") { "%02x".format(it) }

        fun fromContext(context: Context): CaptureSubmissionLinkStore =
            CaptureSubmissionLinkStore(
                File(context.filesDir, "capture_submission_links"),
                writer = AndroidAtomicLinkWriter,
            )

        /** Synthetic-JVM-test seam. */
        fun fromDirectory(
            dir: File,
            beforeCommit: ((Link) -> Unit)? = null,
        ): CaptureSubmissionLinkStore = CaptureSubmissionLinkStore(
            dir,
            beforeCommit,
            FsyncRenameLinkWriter,
        )

        /** Instrumentation-only seam for exercising the production AtomicFile writer. */
        fun fromDirectoryUsingAndroidAtomicFile(
            dir: File,
            beforeCommit: ((Link) -> Unit)? = null,
        ): CaptureSubmissionLinkStore = CaptureSubmissionLinkStore(
            dir,
            beforeCommit,
            AndroidAtomicLinkWriter,
        )
    }
}

/** Production writer: Android AtomicFile retains the prior complete ledger. */
private object AndroidAtomicLinkWriter : LinkWriter {
    override fun write(target: File, bytes: ByteArray, beforeCommit: () -> Unit) {
        val atomic = AtomicFile(target)
        var stream: FileOutputStream? = null
        try {
            stream = atomic.startWrite()
            stream.write(bytes)
            stream.fd.sync()
            beforeCommit()
            atomic.finishWrite(stream)
            stream = null
        } catch (error: Exception) {
            stream?.let(atomic::failWrite)
            throw error
        }
    }
}

/**
 * JVM-test writer with the same durability contract: fsync temp data then one
 * atomic replace.  It intentionally has no copy/overwrite fallback.
 */
private object FsyncRenameLinkWriter : LinkWriter {
    override fun write(target: File, bytes: ByteArray, beforeCommit: () -> Unit) {
        val temp = File(target.parentFile, target.name + ".new")
        try {
            FileOutputStream(temp).use { stream ->
                stream.write(bytes)
                stream.fd.sync()
            }
            beforeCommit()
            Files.move(
                temp.toPath(),
                target.toPath(),
                StandardCopyOption.ATOMIC_MOVE,
                StandardCopyOption.REPLACE_EXISTING,
            )
        } finally {
            temp.delete()
        }
    }
}

private interface LinkWriter {
    fun write(target: File, bytes: ByteArray, beforeCommit: () -> Unit)
}
