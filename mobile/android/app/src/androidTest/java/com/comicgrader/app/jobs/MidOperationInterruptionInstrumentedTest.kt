package com.comicgrader.app.jobs

import android.content.Context
import android.content.Intent
import android.os.SystemClock
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.comicgrader.app.debug.SyntheticInterruptionService
import com.comicgrader.app.upload.PendingUploadFileStore
import java.io.File
import java.io.FileInputStream
import java.util.Properties
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Test
import org.junit.runner.RunWith

/**
 * Manual two-phase proof of a real dedicated debug-process kill during a
 * synthetic carrier call. No camera, WorkManager work, network, or app UI is
 * started. The phase-two recovery never permits a replacement enqueue.
 */
@RunWith(AndroidJUnit4::class)
class MidOperationInterruptionInstrumentedTest {

    @Test
    fun phaseOneKillsDedicatedDebugProcessAfterPreparedReceipt() {
        val token = requiredToken()
        val root = rootFor(token)
        assertFalse("refusing to reuse a synthetic interruption root", root.exists())
        val started = context.startService(
            Intent(context, SyntheticInterruptionService::class.java)
                .setAction(SyntheticInterruptionService.ACTION_RUN)
                .putExtra(SyntheticInterruptionService.EXTRA_TOKEN, token),
        )
        assertNotNull("debug-only interruption service was not started", started)

        val receipt = await {
            readReceiptOrNull(File(root, SyntheticInterruptionService.RECEIPT_NAME))
        }
        assertNotNull("dedicated process did not publish a durable receipt", receipt)
        receipt!!
        val servicePid = receipt.getProperty("service_pid").toIntOrNull()
        assertNotNull("receipt lacks a valid dedicated-process PID", servicePid)
        assertTrue("receipt record is missing", receipt.getProperty("record_name").isNotBlank())
        assertTrue("receipt fingerprint is missing", receipt.getProperty("fingerprint").isNotBlank())
        assertTrue("receipt file hash is missing", receipt.getProperty("file_sha256").isNotBlank())

        // Receipt durability and process exit are deliberately checked as
        // distinct facts. This fixed command accepts no caller-controlled text.
        val exited = await {
            servicePid!!.takeIf { it !in dedicatedProcessPids() }
        }
        assertNotNull("dedicated debug process remained alive after killProcess", exited)
    }

    @Test
    fun phaseTwoRecoversPreparedLinkWithoutFreshEnqueue() = runBlocking {
        val token = requiredToken()
        val root = rootFor(token)
        try {
            val receipt = requireNotNull(
                readReceiptOrNull(File(root, SyntheticInterruptionService.RECEIPT_NAME)),
            ) { "phase-one durable receipt is missing" }
            val photo = File(root, "synthetic_front.txt")
            assertTrue("phase-one synthetic file is missing", photo.isFile)
            val links = CaptureSubmissionLinkStore.fromDirectoryUsingAndroidAtomicFile(
                File(root, "capture-links"),
            )
            val link = links.all().single()
            assertEquals(receipt.getProperty("record_name"), link.recordName)
            assertEquals(receipt.getProperty("fingerprint"), link.payload.fingerprint)
            assertEquals(receipt.getProperty("file_sha256"), link.payload.filesBySlot.getValue("front_flat").sha256)
            assertEquals(CaptureSubmissionLinkStore.Phase.PREPARED, link.phase)
            var enqueueCalls = 0
            val recovered = ScanSubmissionCoordinator(
                SubmissionRecordStore.fromFile(File(root, "phase-two-records.preferences_pb")),
                PendingUploadFileStore.fromDirectory(File(root, "manifests")),
                links,
            ) { _, _ -> enqueueCalls++ }
            val result = recovered.submitScan(request(photo))
            assertTrue(result is ScanSubmissionCoordinator.EnqueueResult.Uncertain)
            assertEquals(receipt.getProperty("record_name"), result.recordName)
            assertEquals(0, enqueueCalls)
        } finally {
            assertTrue("could not clean exact synthetic interruption root", root.deleteRecursively())
        }
    }

    private fun requiredToken(): String {
        val supplied = InstrumentationRegistry.getArguments().getString(TOKEN_ARGUMENT)
        assumeTrue(
            "manual interruption test requires -e $TOKEN_ARGUMENT <fresh UUID>",
            supplied != null,
        )
        val token = requireNotNull(supplied)
        require(SyntheticInterruptionService.TOKEN_PATTERN.matches(token)) {
            "invalid synthetic interruption token"
        }
        return token
    }

    private fun rootFor(token: String): File {
        val parent = File(context.filesDir, SyntheticInterruptionService.ROOT_DIRECTORY).canonicalFile
        val root = File(parent, token).canonicalFile
        require(root.parentFile == parent) { "synthetic interruption root escaped its parent" }
        return root
    }

    private fun request(photo: File) = ScanSubmissionCoordinator.Request(
        comicId = "synthetic-mid-operation",
        slotPlan = "raw_premium_v2",
        acceptedSlotIds = listOf("front_flat"),
        filesBySlot = mapOf("front_flat" to photo.absolutePath),
    )

    private fun dedicatedProcessPids(): Set<Int> =
        InstrumentationRegistry.getInstrumentation().uiAutomation
            .executeShellCommand("pidof com.comicgrader.app:synthetic_interruption")
            .use { descriptor ->
                FileInputStream(descriptor.fileDescriptor).bufferedReader().readText()
                    .trim().split(Regex("\\s+")).mapNotNull(String::toIntOrNull).toSet()
            }

    private fun <T> await(condition: () -> T?): T? {
        val deadline = SystemClock.elapsedRealtime() + WAIT_TIMEOUT_MILLIS
        while (SystemClock.elapsedRealtime() < deadline) {
            condition()?.let { return it }
            SystemClock.sleep(POLL_INTERVAL_MILLIS)
        }
        return condition()
    }

    private fun readReceiptOrNull(file: File): Properties? =
        runCatching { Properties().also { props -> FileInputStream(file).use(props::load) } }.getOrNull()

    private companion object {
        const val TOKEN_ARGUMENT = "syntheticInterruptionToken"
        const val WAIT_TIMEOUT_MILLIS = 10_000L
        const val POLL_INTERVAL_MILLIS = 50L
        val context: Context
            get() = InstrumentationRegistry.getInstrumentation().targetContext
    }
}
