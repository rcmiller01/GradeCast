package com.comicgrader.app.debug

import android.app.Service
import android.content.Intent
import android.os.IBinder
import android.os.Process
import android.util.AtomicFile
import com.comicgrader.app.jobs.CaptureSubmissionLinkStore
import com.comicgrader.app.jobs.ScanSubmissionCoordinator
import com.comicgrader.app.jobs.SubmissionRecordStore
import com.comicgrader.app.upload.PendingUploadFileStore
import java.io.File
import java.io.FileOutputStream
import java.util.Properties
import kotlinx.coroutines.runBlocking

/**
 * Debug-only fixture for an intentional process death after a durable PREPARED
 * ownership link exists and before its synthetic carrier returns. It accepts
 * only a validated UUID and owns no path outside that exact UUID subtree.
 */
class SyntheticInterruptionService : Service() {

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        require(intent?.action == ACTION_RUN) { "unexpected synthetic interruption action" }
        val token = requireNotNull(intent.getStringExtra(EXTRA_TOKEN)) {
            "synthetic interruption token is required"
        }
        require(TOKEN_PATTERN.matches(token)) { "invalid synthetic interruption token" }
        Thread({ runFixture(token) }, "synthetic-interruption").start()
        return START_NOT_STICKY
    }

    override fun onBind(intent: Intent?): IBinder? = null

    private fun runFixture(token: String): Unit = runBlocking {
        val root = rootFor(token)
        check(!root.exists()) { "refusing to reuse synthetic interruption root" }
        check(root.mkdirs()) { "could not create synthetic interruption root" }
        val photo = File(root, "synthetic_front.txt").apply { writeText("synthetic-mid-operation") }
        val links = CaptureSubmissionLinkStore.fromDirectoryUsingAndroidAtomicFile(
            File(root, "capture-links"),
        )
        val coordinator = ScanSubmissionCoordinator(
            SubmissionRecordStore.fromFile(File(root, "records.preferences_pb")),
            PendingUploadFileStore.fromDirectory(File(root, "manifests")),
            links,
        ) { recordName, _ ->
            val link = requireNotNull(links.findByRecord(recordName)) {
                "PREPARED link was not readable at synthetic interruption point"
            }
            check(link.phase == CaptureSubmissionLinkStore.Phase.PREPARED) {
                "synthetic interruption must occur at PREPARED"
            }
            writeReceipt(
                File(root, RECEIPT_NAME),
                Properties().apply {
                    setProperty("service_pid", Process.myPid().toString())
                    setProperty("record_name", recordName)
                    setProperty("fingerprint", link.payload.fingerprint)
                    setProperty("file_sha256", link.payload.filesBySlot.getValue("front_flat").sha256!!)
                },
            )
            // This is deliberately the dedicated debug-service process only.
            Process.killProcess(Process.myPid())
            error("synthetic interruption process survived killProcess")
        }
        coordinator.submitScan(
            ScanSubmissionCoordinator.Request(
                comicId = "synthetic-mid-operation",
                slotPlan = "raw_premium_v2",
                acceptedSlotIds = listOf("front_flat"),
                filesBySlot = mapOf("front_flat" to photo.absolutePath),
            ),
        )
        error("synthetic interruption carrier returned")
    }

    private fun rootFor(token: String): File {
        val parent = File(filesDir, ROOT_DIRECTORY).canonicalFile
        val root = File(parent, token).canonicalFile
        require(root.parentFile == parent) { "synthetic interruption root escaped its parent" }
        return root
    }

    private fun writeReceipt(file: File, properties: Properties) {
        val atomic = AtomicFile(file)
        var stream: FileOutputStream? = null
        try {
            stream = atomic.startWrite()
            properties.store(stream, "synthetic mid-operation interruption receipt")
            stream.fd.sync()
            atomic.finishWrite(stream)
            stream = null
        } catch (error: Exception) {
            stream?.let(atomic::failWrite)
            throw error
        }
    }

    companion object {
        const val ACTION_RUN = "com.comicgrader.app.debug.SYNTHETIC_INTERRUPTION"
        const val EXTRA_TOKEN = "syntheticInterruptionToken"
        const val ROOT_DIRECTORY = "synthetic_mid_operation"
        const val RECEIPT_NAME = "prepared-kill-receipt.properties"
        val TOKEN_PATTERN = Regex("[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}")
    }
}
