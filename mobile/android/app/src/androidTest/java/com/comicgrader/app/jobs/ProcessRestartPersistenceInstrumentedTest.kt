package com.comicgrader.app.jobs

import android.os.Process
import android.util.AtomicFile
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.comicgrader.app.upload.PendingUploadFileStore
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Test
import org.junit.runner.RunWith
import java.io.File
import java.io.FileInputStream
import java.io.FileOutputStream
import java.util.Properties

/**
 * Two separate direct instrumentation invocations exercise target-app-private
 * storage across an orderly runner boundary plus an external force-stop of the
 * debug target package.  The tests deliberately use only synthetic files and
 * fake enqueue seams; they do not create WorkManager work or network traffic.
 */
@RunWith(AndroidJUnit4::class)
class ProcessRestartPersistenceInstrumentedTest {

    @Test
    fun phaseOnePersistsSyntheticPreparedAndQueuedLinks() = runBlocking {
        val root = rootForCurrentToken()
        assertFalse("refusing to reuse an existing process restart token directory", root.exists())
        assertTrue(root.mkdirs())
        val photo = File(root, "synthetic_front.txt").apply { writeText("process-restart-synthetic") }
        val request = request(photo)

        val preparedLinks = CaptureSubmissionLinkStore.fromDirectoryUsingAndroidAtomicFile(
            File(root, "prepared-links"),
        )
        var preparedEnqueues = 0
        val prepared = ScanSubmissionCoordinator(
            SubmissionRecordStore.fromFile(File(root, "prepared-records.preferences_pb")),
            PendingUploadFileStore.fromDirectory(File(root, "prepared-manifests")),
            preparedLinks,
        ) { _, _ ->
            preparedEnqueues++
            error("synthetic interruption after PREPARED")
        }
        val preparedResult = prepared.submitScan(request)
        assertTrue(preparedResult is ScanSubmissionCoordinator.EnqueueResult.Uncertain)
        assertEquals(1, preparedEnqueues)

        val queuedLinks = CaptureSubmissionLinkStore.fromDirectoryUsingAndroidAtomicFile(
            File(root, "queued-links"),
        )
        var queuedEnqueues = 0
        val queued = ScanSubmissionCoordinator(
            SubmissionRecordStore.fromFile(File(root, "queued-records.preferences_pb")),
            PendingUploadFileStore.fromDirectory(File(root, "queued-manifests")),
            queuedLinks,
        ) { _, _ -> queuedEnqueues++ }
        val queuedResult = queued.submitScan(request)
        assertTrue(queuedResult is ScanSubmissionCoordinator.EnqueueResult.Queued)
        assertEquals(1, queuedEnqueues)

        val preparedLink = preparedLinks.all().single()
        val queuedLink = queuedLinks.all().single()
        writeReceipt(
            File(root, RECEIPT_NAME),
            Properties().apply {
                setProperty("phase_one_pid", Process.myPid().toString())
                setProperty("prepared_record", preparedLink.recordName)
                setProperty("prepared_fingerprint", preparedLink.payload.fingerprint)
                setProperty("prepared_file_hash", preparedLink.payload.filesBySlot.getValue("front_flat").sha256!!)
                setProperty("queued_record", queuedLink.recordName)
                setProperty("queued_fingerprint", queuedLink.payload.fingerprint)
                setProperty("queued_file_hash", queuedLink.payload.filesBySlot.getValue("front_flat").sha256!!)
            },
        )
    }

    @Test
    fun phaseTwoAfterForceStopFindsLinksWithoutFreshEnqueue() = runBlocking {
        val root = rootForCurrentToken()
        val receipt = readReceipt(File(root, RECEIPT_NAME))
        // Each direct `am instrument` invocation has its own runner process.
        assertNotEquals(receipt.getProperty("phase_one_pid"), Process.myPid().toString())
        val photo = File(root, "synthetic_front.txt")
        assertTrue("phase one synthetic file is missing", photo.isFile)
        val request = request(photo)
        try {
            val preparedLinks = CaptureSubmissionLinkStore.fromDirectoryUsingAndroidAtomicFile(
                File(root, "prepared-links"),
            )
            val preparedLink = preparedLinks.all().single()
            assertEquals(receipt.getProperty("prepared_record"), preparedLink.recordName)
            assertEquals(receipt.getProperty("prepared_fingerprint"), preparedLink.payload.fingerprint)
            assertEquals(receipt.getProperty("prepared_file_hash"), preparedLink.payload.filesBySlot.getValue("front_flat").sha256)
            var preparedEnqueues = 0
            val prepared = ScanSubmissionCoordinator(
                SubmissionRecordStore.fromFile(File(root, "prepared-phase-two.preferences_pb")),
                PendingUploadFileStore.fromDirectory(File(root, "prepared-manifests")),
                preparedLinks,
            ) { _, _ -> preparedEnqueues++ }
            val preparedResult = prepared.submitScan(request)
            assertTrue(preparedResult is ScanSubmissionCoordinator.EnqueueResult.Uncertain)
            assertEquals(receipt.getProperty("prepared_record"), preparedResult.recordName)
            assertEquals(0, preparedEnqueues)

            val queuedLinks = CaptureSubmissionLinkStore.fromDirectoryUsingAndroidAtomicFile(
                File(root, "queued-links"),
            )
            val queuedLink = queuedLinks.all().single()
            assertEquals(receipt.getProperty("queued_record"), queuedLink.recordName)
            assertEquals(receipt.getProperty("queued_fingerprint"), queuedLink.payload.fingerprint)
            assertEquals(receipt.getProperty("queued_file_hash"), queuedLink.payload.filesBySlot.getValue("front_flat").sha256)
            var queuedEnqueues = 0
            val queued = ScanSubmissionCoordinator(
                SubmissionRecordStore.fromFile(File(root, "queued-phase-two.preferences_pb")),
                PendingUploadFileStore.fromDirectory(File(root, "queued-manifests")),
                queuedLinks,
            ) { _, _ -> queuedEnqueues++ }
            val queuedResult = queued.submitScan(request)
            assertTrue(queuedResult is ScanSubmissionCoordinator.EnqueueResult.AlreadyQueued)
            assertEquals(receipt.getProperty("queued_record"), queuedResult.recordName)
            assertEquals(0, queuedEnqueues)
        } finally {
            // Only this validated UUID subtree is ever removed.
            assertTrue("could not clean exact synthetic test root", root.deleteRecursively())
        }
    }

    private fun rootForCurrentToken(): File {
        val suppliedToken = InstrumentationRegistry.getArguments().getString(TOKEN_ARGUMENT)
        assumeTrue(
            "manual two-phase process-restart test requires -e $TOKEN_ARGUMENT <fresh UUID>",
            suppliedToken != null,
        )
        val token = requireNotNull(suppliedToken)
        require(TOKEN_PATTERN.matches(token)) { "invalid process restart test token" }
        val filesDir = InstrumentationRegistry.getInstrumentation().targetContext.filesDir
        return File(File(filesDir, ROOT_DIRECTORY), token)
    }

    private fun request(photo: File) = ScanSubmissionCoordinator.Request(
        comicId = "synthetic-process-restart",
        slotPlan = "raw_premium_v2",
        acceptedSlotIds = listOf("front_flat"),
        filesBySlot = mapOf("front_flat" to photo.absolutePath),
    )

    private fun writeReceipt(file: File, properties: Properties) {
        val atomic = AtomicFile(file)
        var stream: FileOutputStream? = null
        try {
            stream = atomic.startWrite()
            properties.store(stream, "synthetic process-restart receipt")
            stream.fd.sync()
            atomic.finishWrite(stream)
            stream = null
        } catch (error: Exception) {
            stream?.let(atomic::failWrite)
            throw error
        }
    }

    private fun readReceipt(file: File): Properties =
        Properties().also { properties -> FileInputStream(file).use(properties::load) }

    private companion object {
        const val TOKEN_ARGUMENT = "processRestartToken"
        const val ROOT_DIRECTORY = "process_restart_synthetic"
        const val RECEIPT_NAME = "phase-one-receipt.properties"
        val TOKEN_PATTERN = Regex("[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}")
    }
}
