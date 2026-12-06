package com.comicgrader.app.camera

import android.util.AtomicFile
import java.io.File
import java.security.MessageDigest
import java.util.UUID
import java.io.InputStream
import java.time.Instant
import java.time.ZoneId
import android.media.ExifInterface
import kotlinx.serialization.Serializable
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json

/** Durable ownership for a system-camera handoff, independent of the activity lifetime. */
@Serializable
data class StockCameraRequest(
    val token: String,
    val recordName: String,
    val slotId: String,
    val path: String,
    val state: String = "awaiting_camera",
    val source: String = "android_system_camera",
    val sha256: String? = null,
    val openedAtMs: Long? = null,
    val launchOffsetSeconds: Int = 0,
    val cameraReturnedAtMs: Long? = null,
    val selectedAtMs: Long? = null,
    val captureAtMs: Long? = null,
    val recencyPolicy: String? = null,
    val exifCaptureLocal: String? = null,
    val exifCaptureOffset: String? = null,
    val suppliedPhotoId: String? = null,
)

class StockCameraRequestStore internal constructor(
    private val filesDir: File,
    private val durability: CaptureFileDurability = AndroidCaptureFileDurability,
    private val nowMs: () -> Long = System::currentTimeMillis,
) {
    private val root = File(filesDir, "stock_camera_requests").apply { mkdirs() }
    private val pending = AtomicFile(File(root, "pending.json"))
    private val json = Json { ignoreUnknownKeys = true; encodeDefaults = true }

    @Synchronized
    fun read(): StockCameraRequest? =
        if (!pending.baseFile.exists() && !File(root, "pending.json.bak").exists()) null
        else json.decodeFromString<StockCameraRequest>(pending.readFully().decodeToString())
            .also { validatePath(it.path) }

    /** A completed selection may survive a crash before the activity delivers its result. */
    @Synchronized
    fun recoverSelectedResult(): StockCameraRequest? {
        val request = read() ?: return null
        if (request.state != "awaiting_selection") return null
        val file = validatePath(request.path)
        if (!file.isFile) return null
        // The original is moved before selectedAtMs is journaled. A crash between
        // those steps must recover the valid bytes with selection time unknown.
        // Revalidate and sync the target before recording a successful return.
        JpegOrientationValidator.validate(file, normalizeMissingOrientation = false).getOrThrow()
        durability.seal(file)
        return result(request.token, true)
    }

    fun validatePath(path: String): File {
        val file = File(path).canonicalFile
        val parent = file.parentFile
        // Scans write into captures/; a retake writes into its own plan's asset folder
        // (RetakePlanStore.captureDir), one level below retake_plans_v1/assets/.
        val inRetakePlan = parent?.parentFile == File(filesDir, "retake_plans_v1/assets").canonicalFile
        require(parent == File(filesDir, "captures").canonicalFile || inRetakePlan) {
            "camera output must belong to capture storage"
        }
        require(file.name.startsWith("slot_") && file.extension == "jpg")
        return file
    }

    @Synchronized
    fun begin(recordName: String, slotId: String, file: File, suppliedPhoto: Boolean = false, suppliedPhotoId: String? = null): StockCameraRequest {
        check(read() == null) { "a camera capture is already pending" }
        require(recordName.isNotBlank() && slotId.isNotBlank())
        validatePath(file.path)
        check(!file.exists()) { "camera target already exists" }
        file.parentFile?.mkdirs()
        val now = nowMs()
        return StockCameraRequest(UUID.randomUUID().toString(), recordName, slotId, file.canonicalPath,
            state = if (suppliedPhoto) "awaiting_selection" else "awaiting_camera",
            source = "android_photo_library",
            openedAtMs = if (suppliedPhoto) null else now,
            launchOffsetSeconds = ZoneId.systemDefault().rules.getOffset(Instant.ofEpochMilli(now)).totalSeconds,
            recencyPolicy = null, suppliedPhotoId = suppliedPhotoId)
            .also { write(pending, it) }
    }

    /** A late or duplicate camera return cannot complete a different attempt. */
    @Synchronized
    fun result(token: String, saved: Boolean): StockCameraRequest? {
        val request = read() ?: return null
        if (request.token != token || request.state !in setOf("awaiting_camera", "awaiting_selection")) return null
        return request.copy(state = if (saved) "returned" else "cancelled").also { write(pending, it) }
    }

    @Synchronized
    fun cameraReturned(token: String): StockCameraRequest {
        val request = requireNotNull(read())
        check(request.token == token && request.state in setOf("awaiting_camera", "awaiting_selection"))
        return request.copy(state = "awaiting_selection", cameraReturnedAtMs = nowMs()).also { write(pending, it) }
    }

    /** Copy the selected original unchanged. Invalid candidates remain private; retry never overwrites one. */
    @Synchronized
    fun selectOriginal(token: String, input: InputStream, selectedAtMs: Long = nowMs()): StockCameraRequest {
        val request = requireNotNull(read())
        check(request.token == token && request.state == "awaiting_selection")
        val candidates = File(root, "selected_originals").apply { mkdirs() }
        val candidate = File(candidates, "${request.token}_${UUID.randomUUID()}.jpg")
        candidate.outputStream().use { output -> input.copyTo(output) }
        JpegOrientationValidator.validate(candidate, normalizeMissingOrientation = false).getOrThrow()
        val captured = captureTimestamp(candidate)
        durability.seal(candidate)
        val target = validatePath(request.path)
        check(!target.exists()) { "The selected original is already retained" }
        java.nio.file.Files.move(candidate.toPath(), target.toPath())
        return request.copy(selectedAtMs = selectedAtMs, captureAtMs = captured).also { write(pending, it) }
    }

    private fun captureTimestamp(file: File): Long? {
        val exif = ExifInterface(file.path)
        // A local EXIF clock without an offset cannot establish an absolute instant.
        val offset = exif.getAttribute("OffsetTimeOriginal")?.takeIf { it.isNotBlank() } ?: return null
        return CaptureRecency.parseExif(exif.getAttribute(ExifInterface.TAG_DATETIME_ORIGINAL), offset, 0)
    }

    /** The caller supplies the hash computed from the actual upload bytes. Old receipts are not upgraded. */
    fun receiptFor(file: File, hash: String): StockCameraRequest? = root.listFiles().orEmpty()
        .filter { it.extension == "json" && it.name != "pending.json" }
        .map { json.decodeFromString<StockCameraRequest>(it.readText()) }
        .firstOrNull { it.path == file.canonicalPath && it.state == "sealed" }
        ?.also { require(it.sha256 == hash) { "The photo changed after selection. Please retake it." } }

    /** Seals byte provenance before the session ledger can reference the file. */
    @Synchronized
    fun seal(request: StockCameraRequest): JpegOrientationEvidence {
        check(read() == request && request.state == "returned")
        val file = validatePath(request.path)
        val evidence = JpegOrientationValidator.validate(file, normalizeMissingOrientation = false).getOrThrow()
        val captured = captureTimestamp(file)
        val exif = ExifInterface(file.path)
        durability.seal(file)
        val digest = MessageDigest.getInstance("SHA-256")
        file.inputStream().use { input ->
            val buffer = ByteArray(64 * 1024)
            while (true) {
                val count = input.read(buffer)
                if (count < 0) break
                digest.update(buffer, 0, count)
            }
        }
        val hash = digest.digest().joinToString("") { "%02x".format(it) }
        val receipt = AtomicFile(File(root, "${request.token}.json"))
        val existing = readReceipt(receipt)
        if (existing != null) {
            require(existing.state == "sealed" && existing.token == request.token &&
                existing.recordName == request.recordName && existing.slotId == request.slotId &&
                existing.path == request.path) { "The retained photo receipt belongs to a different attempt." }
            require(existing.sha256 == hash) { "The photo changed after selection. Select its original again." }
            // Replaying a completed seal acknowledges the original receipt; never rebaseline its hash or metadata.
        } else {
            write(receipt, request.copy(state = "sealed", sha256 = hash, captureAtMs = captured,
                exifCaptureLocal = exif.getAttribute(ExifInterface.TAG_DATETIME_ORIGINAL),
                exifCaptureOffset = exif.getAttribute("OffsetTimeOriginal")))
        }
        return evidence
    }

    /** Only call after durable slot binding or explicit cancellation; never delete photo bytes. */
    @Synchronized
    fun clear(token: String, terminal: String) {
        val request = read() ?: return
        if (request.token != token) return
        // Keep sealed provenance even when replay fails integrity validation and the UI cancels this attempt.
        val receipt = AtomicFile(File(root, "${request.token}.json"))
        if (readReceipt(receipt)?.state != "sealed") {
            write(receipt, request.copy(state = terminal))
        }
        pending.delete()
    }

    private fun readReceipt(file: AtomicFile): StockCameraRequest? =
        if (!file.baseFile.exists() && !File(file.baseFile.path + ".bak").exists()) null
        else json.decodeFromString<StockCameraRequest>(file.readFully().decodeToString())

    private fun write(file: AtomicFile, request: StockCameraRequest) {
        val output = file.startWrite()
        try {
            output.write(json.encodeToString(request).encodeToByteArray())
            output.fd.sync()
            file.finishWrite(output)
        } catch (error: Exception) {
            file.failWrite(output)
            throw error
        }
    }
}
