package com.comicgrader.app.resilience

import android.content.Context
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.comicgrader.app.BuildConfig
import com.comicgrader.app.auth.AppIdentity
import com.comicgrader.app.network.NetworkModule
import com.comicgrader.app.upload.PendingUploadFileStore
import java.io.File
import java.security.MessageDigest
import kotlinx.coroutines.runBlocking
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith

/**
 * Operator-only recovery gate for receipt-verified captures that were left on
 * a debuggable installed build after their original submission failed.
 *
 * The manifest lives in app-private storage and contains filenames + SHA-256
 * only. Dry-run validation is the default. A commit invocation processes one
 * explicitly selected record, stages copies so originals are never deleted,
 * and uses the installed app's normal bearer identity without reading or
 * exporting credentials.
 */
@RunWith(AndroidJUnit4::class)
class OrphanCaptureRecoveryInstrumentedTest {

    private val instrumentation = InstrumentationRegistry.getInstrumentation()
    private val context: Context = instrumentation.targetContext
    private val requiredSlots = listOf(
        "front_flat",
        "front_angled",
        "back_flat",
        "back_angled",
        "centerfold",
    )

    @Test
    fun validateOrRecoverReceiptVerifiedCapture() = runBlocking {
        val args = InstrumentationRegistry.getArguments()
        val manifestName = requireSafeName(
            args.getString("recoveryManifest")
                ?: error("recoveryManifest instrumentation argument is required"),
        )
        val commit = args.getString("commitRecovery") == "true"
        val selectedIndex = args.getString("recoveryRecordIndex")?.toIntOrNull()

        val manifest = loadManifest(manifestName)
        val manifestId = requireSafeName(manifest.getString("manifest_id"))
        val records = manifest.getJSONArray("records")
        require(records.length() in 1..10) { "recovery manifest must contain 1..10 records" }
        if (commit) {
            require(selectedIndex != null && selectedIndex in 0 until records.length()) {
                "commit requires one valid recoveryRecordIndex"
            }
        }

        val validated = (0 until records.length()).map { index ->
            validateRecord(records.getJSONObject(index))
        }
        assertEquals(
            validated.flatMap { it.sources.values }.size,
            validated.flatMap { it.sources.values }.toSet().size,
        )

        val results = JSONArray()
        validated.forEachIndexed { index, record ->
            if (!commit || index != selectedIndex) {
                results.put(
                    JSONObject()
                        .put("record_name", record.recordName)
                        .put("status", "validated"),
                )
                return@forEachIndexed
            }

            val pending = PendingSubmissionStore.fromContext(context)
            val existingJobId = pending.jobIdOf(record.recordName)
            if (existingJobId != null &&
                pending.stateOf(record.recordName) == PendingSubmissionState.Submitted
            ) {
                val status = captureApi().jobStatus(existingJobId)
                assertTrue("existing recovery job failed: $existingJobId", status.status != "failed")
                results.put(
                    JSONObject()
                        .put("record_name", record.recordName)
                        .put("status", "already_submitted")
                        .put("job_id", existingJobId)
                        .put("server_status", status.status),
                )
                return@forEachIndexed
            }

            val stagedFiles = stageCopies(record)
            PendingUploadFileStore.fromContext(context).save(record.recordName, stagedFiles)
            val outcome = ProductionSubmissionGraph.engine(context).run(
                recordName = record.recordName,
                comicId = record.recordName,
                comicTitle = record.comicTitle,
                issueNumber = record.issueNumber,
                slotPlan = "raw_premium_v2",
                acceptedSlotIds = requiredSlots,
                filesBySlot = stagedFiles,
            )
            assertTrue("recovery failed for ${record.recordName}: $outcome", outcome is SubmissionEngine.Outcome.Submitted)
            val submitted = outcome as SubmissionEngine.Outcome.Submitted
            val status = captureApi().jobStatus(submitted.jobId)
            assertTrue("recovery job failed immediately: ${submitted.jobId}", status.status != "failed")
            results.put(
                JSONObject()
                    .put("record_name", record.recordName)
                    .put("status", "submitted")
                    .put("job_id", submitted.jobId)
                    .put("server_status", status.status),
            )
        }

        writeResults(manifestId, commit, selectedIndex, results)
    }

    private data class RecoveryRecord(
        val recordName: String,
        val comicTitle: String,
        val issueNumber: String,
        val sources: Map<String, File>,
        val hashes: Map<String, String>,
    )

    private fun loadManifest(name: String): JSONObject {
        val root = File(context.filesDir, "recovery_manifests").canonicalFile
        val file = File(root, "$name.json").canonicalFile
        require(file.parentFile == root && file.isFile) { "recovery manifest not found" }
        return JSONObject(file.readText())
    }

    private fun validateRecord(json: JSONObject): RecoveryRecord {
        val recordName = requireSafeName(json.getString("record_name"))
        require(recordName.startsWith("recovery_")) { "recovery record name must start with recovery_" }
        val files = json.getJSONObject("files")
        assertEquals(requiredSlots.toSet(), files.keys().asSequence().toSet())

        val captureRoot = File(context.filesDir, "captures").canonicalFile
        val sources = linkedMapOf<String, File>()
        val hashes = linkedMapOf<String, String>()
        requiredSlots.forEach { slot ->
            val descriptor = files.getJSONObject(slot)
            val fileName = requireSafeFileName(descriptor.getString("file"))
            require(fileName.startsWith("slot_${slot}_") && fileName.endsWith(".jpg")) {
                "filename does not match slot $slot"
            }
            val expectedHash = descriptor.getString("sha256").lowercase()
            require(expectedHash.matches(Regex("[0-9a-f]{64}"))) { "invalid SHA-256 for $slot" }
            val source = File(captureRoot, fileName).canonicalFile
            require(source.parentFile == captureRoot && source.isFile && source.length() > 0) {
                "capture source missing for $slot"
            }
            assertEquals("capture hash mismatch for $slot", expectedHash, source.sha256())
            sources[slot] = source
            hashes[slot] = expectedHash
        }
        assertEquals(requiredSlots.size, sources.values.toSet().size)
        return RecoveryRecord(
            recordName = recordName,
            comicTitle = json.optString("comic_title", "Recovered capture"),
            issueNumber = json.optString("issue_number", ""),
            sources = sources,
            hashes = hashes,
        )
    }

    private fun stageCopies(record: RecoveryRecord): Map<String, String> {
        val root = File(context.filesDir, "recovery_stage").canonicalFile
        val recordDir = File(root, record.recordName).canonicalFile
        require(recordDir.parentFile == root) { "invalid recovery staging path" }
        recordDir.mkdirs()
        return requiredSlots.associateWith { slot ->
            val target = File(recordDir, "$slot.jpg")
            record.sources.getValue(slot).copyTo(target, overwrite = true)
            assertEquals("staged hash mismatch for $slot", record.hashes.getValue(slot), target.sha256())
            target.absolutePath
        }
    }

    private fun captureApi() = NetworkModule.api(
        BuildConfig.SERVER_BASE_URL,
        NetworkModule.okHttp(
            AppIdentity.provider(context),
            AppIdentity.authenticator(context, BuildConfig.SERVER_BASE_URL),
        ),
    )

    private fun writeResults(
        manifestId: String,
        commit: Boolean,
        selectedIndex: Int?,
        results: JSONArray,
    ) {
        val dir = File(context.filesDir, "recovery_results").apply { mkdirs() }
        val suffix = if (commit) "commit_${selectedIndex}" else "dry_run"
        val target = File(dir, "${manifestId}_$suffix.json")
        val tmp = File(dir, target.name + ".tmp")
        tmp.writeText(
            JSONObject()
                .put("manifest_id", manifestId)
                .put("commit", commit)
                .put("selected_index", selectedIndex)
                .put("results", results)
                .toString(2),
        )
        check(tmp.renameTo(target) || run {
            target.writeBytes(tmp.readBytes())
            tmp.delete()
            true
        })
    }

    private fun requireSafeName(value: String): String {
        require(value.isNotBlank() && value.all { it.isLetterOrDigit() || it == '-' || it == '_' }) {
            "unsafe recovery identifier"
        }
        return value
    }

    private fun requireSafeFileName(value: String): String {
        require(
            value.isNotBlank() &&
                value.matches(Regex("[A-Za-z0-9_.-]+")) &&
                value != "." &&
                value != "..",
        ) { "unsafe recovery filename" }
        return value
    }
}

private fun File.sha256(): String {
    val digest = MessageDigest.getInstance("SHA-256")
    inputStream().use { input ->
        val buffer = ByteArray(1024 * 1024)
        while (true) {
            val count = input.read(buffer)
            if (count < 0) break
            digest.update(buffer, 0, count)
        }
    }
    return digest.digest().joinToString("") { "%02x".format(it) }
}
