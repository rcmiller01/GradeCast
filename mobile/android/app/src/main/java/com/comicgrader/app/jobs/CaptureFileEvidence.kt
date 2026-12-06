package com.comicgrader.app.jobs

import java.io.File
import java.io.FileInputStream
import java.security.MessageDigest
import kotlinx.serialization.Serializable

/**
 * Immutable evidence for a native capture file.  Both the pre-submission
 * ledger and the submission ownership ledger use this exact representation so
 * a hash computed while accepting a still means the same thing at handoff.
 */
@Serializable
data class CaptureFileEvidence(
    val canonicalPath: String,
    val exists: Boolean,
    val sizeBytes: Long? = null,
    val sha256: String? = null,
) {
    companion object {
        fun forPath(path: String): CaptureFileEvidence {
            val file = File(path)
            val canonicalPath = runCatching { file.canonicalPath }.getOrElse { file.absolutePath }
            if (!file.isFile) return CaptureFileEvidence(canonicalPath = canonicalPath, exists = false)
            return CaptureFileEvidence(
                canonicalPath = canonicalPath,
                exists = true,
                sizeBytes = file.length(),
                sha256 = file.sha256(),
            )
        }
    }
}

fun File.sha256(): String = FileInputStream(this).use { stream ->
    val digest = MessageDigest.getInstance("SHA-256")
    val buffer = ByteArray(DEFAULT_BUFFER_SIZE)
    while (true) {
        val count = stream.read(buffer)
        if (count < 0) break
        digest.update(buffer, 0, count)
    }
    digest.digest().joinToString("") { "%02x".format(it) }
}
