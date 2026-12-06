package com.comicgrader.app.camera

import android.util.AtomicFile
import java.io.File
import java.io.InputStream
import java.security.MessageDigest
import java.util.UUID
import kotlinx.serialization.Serializable
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json

@Serializable
data class SuppliedPhoto(val id: String, val recordName: String, val path: String, val sha256: String, val selectedAtMs: Long)

/** Private, byte-exact selections survive recreation before the user assigns each served view. */
class SuppliedPhotoStore internal constructor(
    filesDir: File,
    private val durability: CaptureFileDurability = AndroidCaptureFileDurability,
    private val nowMs: () -> Long = System::currentTimeMillis,
) {
    private val root = File(filesDir, "supplied_photos").apply { mkdirs() }
    private val journal = AtomicFile(File(root, "selection.json"))
    private val json = Json { ignoreUnknownKeys = true }

    @Synchronized
    private fun all(): List<SuppliedPhoto> =
        if (!journal.baseFile.exists() && !File(root, "selection.json.bak").exists()) emptyList()
        else json.decodeFromString(journal.readFully().decodeToString())

    @Synchronized
    fun forScan(recordName: String): List<SuppliedPhoto> = all().filter { it.recordName == recordName }

    @Synchronized
    fun add(recordName: String, input: InputStream): SuppliedPhoto {
        require(recordName.isNotBlank())
        val id = UUID.randomUUID().toString()
        val file = File(root, "$id.jpg")
        file.outputStream().use { input.copyTo(it) }
        JpegOrientationValidator.validate(file, normalizeMissingOrientation = false).getOrThrow()
        durability.seal(file)
        val photo = SuppliedPhoto(id, recordName, file.canonicalPath, hash(file), nowMs())
        write(all() + photo)
        return photo
    }

    fun verifiedFile(photo: SuppliedPhoto, recordName: String): File {
        require(photo.recordName == recordName) { "These photos belong to a different scan." }
        val file = File(photo.path).canonicalFile
        require(file.parentFile == root.canonicalFile && file.name == "${photo.id}.jpg")
        require(file.isFile && hash(file) == photo.sha256) { "The selected photo changed. Choose its original again." }
        return file
    }

    /** Remove only the assignment entry; the original remains retained. Safe to replay after a crash. */
    @Synchronized
    fun assigned(id: String) { write(all().filterNot { it.id == id }) }

    private fun hash(file: File): String {
        val digest = MessageDigest.getInstance("SHA-256")
        file.inputStream().use { input ->
            val buffer = ByteArray(64 * 1024)
            while (true) {
                val size = input.read(buffer)
                if (size < 0) break
                digest.update(buffer, 0, size)
            }
        }
        return digest.digest().joinToString("") { "%02x".format(it) }
    }

    private fun write(photos: List<SuppliedPhoto>) {
        val output = journal.startWrite()
        try {
            output.write(json.encodeToString(photos).encodeToByteArray())
            output.fd.sync()
            journal.finishWrite(output)
        } catch (error: Exception) { journal.failWrite(output); throw error }
    }
}
