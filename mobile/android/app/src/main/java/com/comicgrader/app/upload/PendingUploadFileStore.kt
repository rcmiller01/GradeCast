package com.comicgrader.app.upload

import android.content.Context
import com.comicgrader.app.network.comicGraderJson
import kotlinx.serialization.Serializable
import kotlinx.serialization.encodeToString
import java.io.File

/**
 * Durable slot-file manifest for one logical submission (work order A).
 *
 * WorkManager input Data must not carry image bytes, and file paths survive
 * process death only if they live outside the work payload too. The carrier
 * writes the manifest here BEFORE enqueueing; the SubmissionEngine reads it
 * by record name at run time and hands real files to the canonical uploader.
 *
 * Plain JSON under context.filesDir: no DataStore instance contention with
 * the record/pending stores, atomic enough via write-to-temp-and-rename.
 */
class PendingUploadFileStore private constructor(private val dir: File) {

    @Serializable
    private data class Manifest(
        val filesBySlot: Map<String, String> = emptyMap(),
        // WO-H P1-5: durable representation of a plan switch observed during
        // upload. Survives process death with the rest of the manifest so the
        // remaining slot contract updates from the PERSISTED switch on retry.
        val effectivePlanName: String? = null,
        val intakeClassificationBlocked: Boolean = false,
        val pendingViewId: String? = null,
    )

    fun save(recordName: String, filesBySlot: Map<String, String>) {
        writeManifest(Manifest(filesBySlot = filesBySlot), recordName)
    }

    /**
     * WO-H P1-5: merges an observed upload outcome (effective plan pin,
     * intake classification block) into the record's durable manifest
     * without disturbing the file map.
     */
    fun recordOutcome(
        recordName: String,
        effectivePlanName: String?,
        intakeClassificationBlocked: Boolean,
        pendingViewId: String?,
    ) {
        val current = loadManifest(recordName)
        writeManifest(
            current.copy(
                effectivePlanName = effectivePlanName ?: current.effectivePlanName,
                intakeClassificationBlocked =
                    intakeClassificationBlocked || current.intakeClassificationBlocked,
                pendingViewId = pendingViewId ?: current.pendingViewId,
            ),
            recordName,
        )
    }

    fun load(recordName: String): Map<String, String> {
        val f = fileFor(recordName)
        if (!f.exists()) return emptyMap()
        return runCatching {
            comicGraderJson.decodeFromString<Manifest>(f.readText()).filesBySlot
        }.getOrDefault(emptyMap())
    }

    fun clear(recordName: String) {
        fileFor(recordName).delete()
    }

    private fun loadManifest(recordName: String): Manifest {
        val f = fileFor(recordName)
        if (!f.exists()) return Manifest()
        return runCatching {
            comicGraderJson.decodeFromString<Manifest>(f.readText())
        }.getOrDefault(Manifest())
    }

    /** WO-H P1-5: the durable switch pins for a record, if any. */
    fun loadOutcome(
        recordName: String,
    ): Triple<String?, Boolean, String?> = loadManifest(recordName).let {
        Triple(it.effectivePlanName, it.intakeClassificationBlocked, it.pendingViewId)
    }

    private fun writeManifest(manifest: Manifest, recordName: String) {
        val target = fileFor(recordName)
        target.parentFile?.mkdirs()
        val tmp = File(target.parentFile, target.name + ".tmp")
        tmp.writeText(comicGraderJson.encodeToString(Manifest.serializer(), manifest))
        if (!tmp.renameTo(target)) {
            target.writeBytes(tmp.readBytes())
            tmp.delete()
        }
    }

    private fun fileFor(recordName: String): File {
        // Record names come from ScanRecordIdAllocator (UUID-ish), but never
        // trust path construction with raw caller input.
        require(recordName.all { it.isLetterOrDigit() || it == '-' || it == '_' }) {
            "illegal record name"
        }
        return File(dir, "upload_files_$recordName.json")
    }

    companion object {
        fun fromContext(context: Context): PendingUploadFileStore =
            PendingUploadFileStore(File(context.filesDir, "pending_uploads"))

        /** Test seam over an arbitrary directory. */
        fun fromDirectory(dir: File): PendingUploadFileStore = PendingUploadFileStore(dir)
    }
}
