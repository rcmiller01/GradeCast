package com.comicgrader.app.resilience

import android.content.Context
import android.util.AtomicFile
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import androidx.work.WorkInfo
import androidx.work.WorkManager
import com.comicgrader.app.upload.PendingUploadFileStore
import com.comicgrader.app.upload.UploadUseCase
import com.comicgrader.app.upload.WorkManagerUploadCarrier
import java.io.File
import java.nio.file.Files
import java.security.MessageDigest
import java.util.UUID
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.runBlocking
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Test
import org.junit.runner.RunWith

/**
 * Operator-only resume of ONE existing failed five-view scan. No new scan ID,
 * direct engine call, or credential export. Dry-run is the default. Before a
 * commit, the operator must independently establish server non-acceptance and
 * restore network access. Installing/running this test is a separate action.
 *
 * recoveryManifest names files/recovery_manifests/<name>.json. Required fields:
 * schema_version=1, manifest_id, record_name=scan_<uuid>,
 * slot_plan=five_view_acquisition_v1, expected_failed_work_id=<uuid>,
 * expected_run_attempt_count, and files={slot:{file,sha256}} for all five slots.
 * commitRecovery=true is the only commit switch. It stages verified copies,
 * preserves every existing upload-manifest field, and asks the installed
 * carrier to enqueue the SAME record. The original capture files are retained.
 */
@RunWith(AndroidJUnit4::class)
class FailedScanResumeInstrumentedTest {
    private val context: Context = InstrumentationRegistry.getInstrumentation().targetContext
    private val slots = listOf("front_flat", "front_angled", "back_flat", "back_angled", "centerfold")

    @Test
    fun validateOrResumeExistingFailedScan() = runBlocking {
        val args = InstrumentationRegistry.getArguments()
        val manifestName = safeName(requireNotNull(args.getString("recoveryManifest")))
        val commitArg = args.getString("commitRecovery")
        require(commitArg == null || commitArg == "false" || commitArg == "true")
        val commit = commitArg == "true"
        val manifest = readJson(privateFile("recovery_manifests", "$manifestName.json"))
        require(manifest.getInt("schema_version") == 1)
        val manifestId = safeName(manifest.getString("manifest_id"))
        val recordName = manifest.getString("record_name")
        require(recordName.startsWith("scan_"))
        require("scan_${UUID.fromString(recordName.removePrefix("scan_"))}" == recordName)
        val planName = manifest.getString("slot_plan")
        require(planName == "five_view_acquisition_v1")
        val expectedWork = UUID.fromString(manifest.getString("expected_failed_work_id"))
        val expectedAttempts = manifest.getInt("expected_run_attempt_count")
        require(expectedAttempts in 1..100)

        val descriptors = manifest.getJSONObject("files")
        require(descriptors.keys().asSequence().toSet() == slots.toSet())
        val captureRoot = File(context.filesDir, "captures").canonicalFile
        val sources = slots.associateWith { slot ->
            val descriptor = descriptors.getJSONObject(slot)
            val name = descriptor.getString("file")
            require(name.matches(Regex("slot_${slot}_[0-9]+\\.jpg")))
            val file = File(captureRoot, name).canonicalFile
            require(file.parentFile == captureRoot && file.isFile && file.length() > 0)
            val hash = descriptor.getString("sha256")
            require(hash.matches(Regex("[0-9a-f]{64}")))
            require(file.digest() == hash) { "original hash mismatch: $slot" }
            file
        }
        require(sources.values.toSet().size == slots.size)
        val store = PendingUploadFileStore.fromContext(context)
        val uploadFile = privateFile("pending_uploads", "upload_files_$recordName.json")
        val uploadBefore = uploadFile.readBytes()
        val uploadJson = JSONObject(uploadBefore.toString(Charsets.UTF_8))
        val existingPaths = store.load(recordName)
        require(existingPaths.keys == slots.toSet()) { "existing upload map has different slots" }
        slots.forEach { slot ->
            require(Files.isSameFile(File(existingPaths.getValue(slot)).toPath(), sources.getValue(slot).toPath())) {
                "existing upload map differs from approved original: $slot"
            }
        }
        require(uploadJson.getJSONObject("filesBySlot").keys().asSequence().toSet() == slots.toSet())
        val outcome = store.loadOutcome(recordName)
        require(outcome.first == null || outcome.first == planName) { "different effective plan is pinned" }
        require(!outcome.second && outcome.third == null) { "intake block requires separate resolution" }

        // These existing ledgers bind the proposed retry to the actual accepted
        // scan and original handoff; a filename-only manifest is insufficient.
        val scanFile = privateFile("capture_sessions", "capture_session_$recordName.json")
        val scanBefore = scanFile.readBytes()
        val scan = JSONObject(scanBefore.toString(Charsets.UTF_8))
        require(scan.getString("recordName") == recordName)
        require(scan.getString("lifecycle") == "HANDOFF_PREPARED")
        val plan = scan.getJSONObject("effectivePlan")
        require(plan.getString("name") == planName && plan.getInt("version") == 1)
        require(plan.isNull("slab_switches_to"))
        val planSlots = objects(plan.getJSONArray("slots"))
        require(planSlots.size == 5 && planSlots.map { it.getString("id") }.toSet() == slots.toSet())
        require(planSlots.all { it.getBoolean("required_for_capture") && it.getBoolean("required_for_finalization") })
        val accepted = objects(scan.getJSONArray("slots"))
        require(accepted.size == 5 && accepted.map { it.getString("slotId") }.toSet() == slots.toSet())
        accepted.forEach { saved ->
            val slot = saved.getString("slotId")
            require(saved.getString("capture") == "Accepted" && !saved.optBoolean("retakePending", false))
            requireEvidence(saved.getJSONObject("evidence"), sources.getValue(slot), descriptors.getJSONObject(slot))
        }
        val linkFile = privateFile("capture_submission_links", "capture_link_$recordName.json")
        val linkBefore = linkFile.readBytes()
        val link = JSONObject(linkBefore.toString(Charsets.UTF_8))
        require(link.getString("recordName") == recordName && link.getString("phase") == "ENQUEUED")
        val payload = link.getJSONObject("payload")
        require(payload.getString("comicId") == recordName && payload.getString("slotPlan") == planName)
        val acceptedIds = payload.getJSONArray("acceptedSlotIds")
        require(acceptedIds.length() == 5 && (0 until 5).map { acceptedIds.getString(it) }.toSet() == slots.toSet())
        val linkedFiles = payload.getJSONObject("filesBySlot")
        require(linkedFiles.keys().asSequence().toSet() == slots.toSet())
        slots.forEach { requireEvidence(linkedFiles.getJSONObject(it), sources.getValue(it), descriptors.getJSONObject(it)) }

        val pending = PendingSubmissionStore.fromContext(context)
        val manager = WorkManager.getInstance(context)
        suspend fun assertFailedOnly(): List<WorkInfo> {
            require(pending.stateOf(recordName) == PendingSubmissionState.NotYetSubmitted) { "record already accepted or missing" }
            require(pending.jobIdOf(recordName) == null) { "existing job ID forbids upload retry" }
            val work = manager.getWorkInfosForUniqueWork(SubmissionWorker.uniqueWorkName(recordName))
                .get(15, TimeUnit.SECONDS)
            require(work.isNotEmpty() && work.all { it.state == WorkInfo.State.FAILED }) {
                "only terminal FAILED work may resume; active, succeeded, cancelled or absent work requires separate review"
            }
            require(work.single { it.id == expectedWork }.runAttemptCount == expectedAttempts) { "failed work attempt count changed" }
            return work
        }
        val oldIds = assertFailedOnly().map { it.id }.toSet()
        val result = JSONObject().put("manifest_id", manifestId).put("record_name", recordName)
            .put("slot_plan", planName).put("commit", commit).put("validated_slots", slots.size)
            .put("expected_failed_work_id", expectedWork.toString()).put("expected_run_attempt_count", expectedAttempts)
            .put("upload_manifest_before_sha256", digest(uploadBefore)).put("status", "dry_run_validated")

        if (commit) {
            val stageRoot = File(context.filesDir, "failed_scan_resume_stage/$manifestId/$recordName").canonicalFile
            require(stageRoot.path.startsWith(File(context.filesDir, "failed_scan_resume_stage").canonicalPath + File.separator))
            require(stageRoot.mkdirs() || stageRoot.isDirectory)
            val staged = slots.associateWith { slot ->
                val target = File(stageRoot, "$slot.jpg").canonicalFile
                require(target.parentFile == stageRoot)
                if (!target.exists()) sources.getValue(slot).copyTo(target, overwrite = false)
                require(target.digest() == descriptors.getJSONObject(slot).getString("sha256")) { "staged hash mismatch" }
                target.absolutePath
            }
            // Recheck all state after copying, immediately before publication.
            assertFailedOnly()
            require(uploadFile.readBytes().contentEquals(uploadBefore)) { "upload manifest changed while validating" }
            require(scanFile.readBytes().contentEquals(scanBefore) && linkFile.readBytes().contentEquals(linkBefore)) {
                "scan/handoff changed while validating"
            }
            slots.forEach { require(sources.getValue(it).digest() == descriptors.getJSONObject(it).getString("sha256")) }
            val backup = File(stageRoot, "upload_manifest_before.json")
            if (!backup.exists()) atomicWrite(backup, uploadBefore)
            require(backup.readBytes().contentEquals(uploadBefore))
            // Do not use save(): that clears effective-plan/intake pins. Keep
            // every field (including unknown future fields), replacing only paths.
            uploadJson.put("filesBySlot", JSONObject(staged))
            atomicWrite(uploadFile, uploadJson.toString().toByteArray())
            require(store.load(recordName) == staged && store.loadOutcome(recordName) == outcome)
            result.put("status", "staged_before_enqueue")
            writeResult(manifestId, commit, result)
            assertFailedOnly()
            // The carrier only schedules; the installed app's worker factory
            // supplies its production uploader. Never inject a test engine.
            val carrier = WorkManagerUploadCarrier(context, UploadUseCase { _, _, _, _, _ ->
                error("enqueue-only operator helper must never upload directly")
            })
            val returned = carrier.enqueueSubmission(
                comicId = recordName,
                comicTitle = payload.getString("comicTitle"),
                issueNumber = payload.getString("issueNumber"),
                slotPlan = planName,
                acceptedSlotIds = slots,
                recordName = recordName,
                filesBySlot = emptyMap(), // leave the verified staged manifest and its pins intact
            )
            require(returned == recordName)
            val after = manager.getWorkInfosForUniqueWork(SubmissionWorker.uniqueWorkName(recordName))
                .get(15, TimeUnit.SECONDS)
            val resumed = after.filter { it.id !in oldIds }
            require(resumed.size == 1) { "enqueue did not create exactly one new work record; inspect state before retrying" }
            result.put("status", "same_scan_enqueued").put("resumed_work_id", resumed.single().id.toString())
                .put("resumed_work_state", resumed.single().state.name)
            slots.forEach { require(sources.getValue(it).digest() == descriptors.getJSONObject(it).getString("sha256")) }
        }
        writeResult(manifestId, commit, result)
    }

    private fun requireEvidence(saved: JSONObject, file: File, expected: JSONObject) {
        // Android exposes app-private data through /data/data and /data/user/0
        // aliases. Require the same actual file; do not rewrite ledger paths.
        require(Files.isSameFile(File(saved.getString("canonicalPath")).toPath(), file.toPath()))
        require(saved.getBoolean("exists"))
        require(saved.getLong("sizeBytes") == file.length() && saved.getString("sha256") == expected.getString("sha256"))
    }

    private fun privateFile(directory: String, name: String): File {
        val root = File(context.filesDir, directory).canonicalFile
        val file = File(root, name).canonicalFile
        require(file.parentFile == root && file.isFile) { "required app-private record is absent" }
        require(!File(file.path + ".bak").exists() && !File(file.path + ".new").exists()) { "unfinished atomic record requires separate recovery" }
        return file
    }

    private fun safeName(value: String): String = value.also {
        require(it.matches(Regex("[A-Za-z0-9_-]{1,100}")))
    }
    private fun readJson(file: File) = JSONObject(file.readText())
    private fun objects(array: JSONArray) = (0 until array.length()).map { array.getJSONObject(it) }
    private fun File.digest(): String = inputStream().use { input ->
        val md = MessageDigest.getInstance("SHA-256")
        val buffer = ByteArray(64 * 1024)
        while (true) { val count = input.read(buffer); if (count < 0) break; md.update(buffer, 0, count) }
        md.digest().joinToString("") { "%02x".format(it) }
    }
    private fun digest(bytes: ByteArray) = MessageDigest.getInstance("SHA-256").digest(bytes).joinToString("") { "%02x".format(it) }
    private fun atomicWrite(file: File, bytes: ByteArray) {
        file.parentFile?.mkdirs()
        val atomic = AtomicFile(file)
        val stream = atomic.startWrite()
        try { stream.write(bytes); atomic.finishWrite(stream) } catch (error: Throwable) { atomic.failWrite(stream); throw error }
    }
    private fun writeResult(id: String, commit: Boolean, result: JSONObject) = atomicWrite(
        File(context.filesDir, "recovery_results/${id}_${if (commit) "commit" else "dry_run"}.json"),
        result.toString(2).toByteArray(),
    )
}
