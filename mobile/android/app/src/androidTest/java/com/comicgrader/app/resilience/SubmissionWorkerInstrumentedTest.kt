package com.comicgrader.app.resilience

import android.content.Context
import android.graphics.Bitmap
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import androidx.work.BackoffPolicy
import androidx.work.Constraints
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.ExistingWorkPolicy
import androidx.work.WorkInfo
import androidx.work.WorkManager
import androidx.work.workDataOf
import com.comicgrader.app.BuildConfig
import com.comicgrader.app.auth.AppIdentity
import com.comicgrader.app.auth.AuthenticationClient
import com.comicgrader.app.config.ConfigRepository
import com.comicgrader.app.config.ConfigState
import com.comicgrader.app.network.NetworkModule
import com.comicgrader.app.network.SlotPlan
import com.comicgrader.app.network.SlotPlanSlot
import com.comicgrader.app.session.PreSubmissionScanStore
import com.comicgrader.app.session.SlotCaptureState
import com.comicgrader.app.telemetry.AcquisitionEventStore
import com.comicgrader.app.telemetry.AcquisitionEventType
import com.comicgrader.app.telemetry.AcquisitionFacts
import com.comicgrader.app.telemetry.AcquisitionSlot
import com.comicgrader.app.telemetry.AcquisitionTelemetryRecorder
import com.comicgrader.app.telemetry.ReviewOutcome
import com.comicgrader.app.upload.PendingUploadFileStore
import java.io.File
import java.io.FileOutputStream
import java.util.concurrent.TimeUnit
import java.net.Socket
import org.json.JSONObject
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith

/**
 * WO-H instrumented gate: proves the PRODUCTION WorkManager path enqueues and
 * runs SubmissionWorker on a real emulator against the live local backend.
 *
 * Unlike the Robolectric suite this test does NOT inject any test factory:
 * the app under test is [com.comicgrader.app.ComicGraderApp], a
 * Configuration.Provider whose workManagerConfiguration wires the production
 * [SubmissionWorkerFactory] resolving SubmissionWorker through
 * ProductionSubmissionGraph. WorkManager.getInstance(context) below therefore
 * exercises the exact initialization an installed build uses.
 *
 * No WorkManagerTestInitHelper is used anywhere in this file: it would replace
 * the production factory with a test driver, which is precisely what this
 * gate exists to disprove.
 */
@RunWith(AndroidJUnit4::class)
class SubmissionWorkerInstrumentedTest {

    private val context: Context =
        InstrumentationRegistry.getInstrumentation().targetContext

    private data class ServedGateContract(
        val plan: SlotPlan,
        val requiredSlots: List<SlotPlanSlot>,
    )

    /**
     * Fetches the live slot catalog through the same authenticated network
     * stack as the installed app, then chooses by capabilities rather than by
     * a compiled-in plan name or response position.
     *
     * The durable mobile archive accepts the five production capture slots.
     * Select the served plan by that exact capability set instead of compiling
     * in a plan name. If the catalog no longer offers the contract, the gate
     * fails closed with the received catalog in the assertion message.
     */
    private fun servedGateContract(): ServedGateContract {
        val api = NetworkModule.api(
            BuildConfig.SERVER_BASE_URL,
            NetworkModule.okHttp(AppIdentity.provider(context)),
        )
        if (!BuildConfig.ALLOW_DEV_AUTH) {
            val config = ConfigRepository(api)
            runBlocking { config.refresh() }
            assertTrue("production config bootstrap failed", config.state.value is ConfigState.Ready)
        }
        val plans = runBlocking { api.slotPlans().plans }
        val mobileCaptureSlots = setOf(
            "front_flat",
            "front_angled",
            "back_flat",
            "back_angled",
            "centerfold",
        )
        val selected = plans.asSequence()
            .filterNot { it.deprecated }
            .map { plan ->
                val requiredSlots = plan.slots
                    .filter { it.requiredForFinalization }
                    .sortedBy { it.order }
                ServedGateContract(plan, requiredSlots)
            }
            .sortedBy { it.plan.name }
            .firstOrNull { contract ->
                contract.requiredSlots.map { it.id }.toSet() == mobileCaptureSlots
            }

        assertNotNull(
            "served catalog has no non-deprecated five-slot mobile capture plan: " +
                plans.joinToString { plan ->
                    val required = plan.slots.filter { it.requiredForFinalization }
                    "${plan.name}(deprecated=${plan.deprecated}, required=${required.map { it.id }})"
                },
            selected,
        )
        return selected!!
    }

    /**
     * Writes a genuinely valid, backend-passable JPEG via the platform
     * encoder. The backend rejects any photo whose long side is under 800px
     * (premium_pipeline.MIN_LONG_SIDE), and its quality gate rejects flat or
     * featureless frames. Native-resolution, low-amplitude sensor-like noise
     * keeps the quality gate meaningful without creating hundreds of fake
     * detector proposals when resized. Each of the five slots has distinct bytes.
     */
    private fun writeCapture(name: String, seed: Long): File {
        val dir = File(context.filesDir, "captures").apply { mkdirs() }
        val file = File(dir, name)
        val w = if (name.contains("centerfold")) 1800 else 1200
        val h = if (name.contains("centerfold")) 1200 else 1800
        val bmp = Bitmap.createBitmap(w, h, Bitmap.Config.ARGB_8888)
        val noise = java.util.Random(seed)
        // Even illumination (uniform mid-bright base) with fine-grain texture:
        // the backend quality gate rejects uneven lighting (quadrant mean
        // deviation) and featureless frames, so a flat uniform field fails
        // too. Per-pixel luminance jitter keeps quadrant means equal while
        // giving the frame real high-frequency content.
        for (y in 0 until h) {
            for (x in 0 until w) {
                val v = (128 + noise.nextGaussian() * 3).toInt().coerceIn(0, 255)
                val c = android.graphics.Color.rgb(v, v, v)
                bmp.setPixel(x, y, c)
            }
        }
        FileOutputStream(file).use { out ->
            assertTrue("JPEG encode failed for $name", bmp.compress(Bitmap.CompressFormat.JPEG, 94, out))
        }
        bmp.recycle()
        assertTrue("capture too small: $file", file.length() > 10_000)
        return file
    }

    @Test
    fun productionFactoryRunsSubmissionWorkerOnDeviceAgainstLiveBackend() {
        if (!BuildConfig.ALLOW_DEV_AUTH) loginWithProductionIdentity()
        val contract = servedGateContract()
        val failureJob = InstrumentationRegistry.getArguments().getString("qualityFailureJobId")
        if (!failureJob.isNullOrBlank()) {
            require(!BuildConfig.ALLOW_DEV_AUTH)
            runBlocking {
                val client = NetworkModule.okHttp(AppIdentity.provider(context), AppIdentity.authenticator(context, BuildConfig.SERVER_BASE_URL))
                val status = NetworkModule.api(BuildConfig.SERVER_BASE_URL, client).jobStatus(failureJob)
                assertEquals("failed", status.status)
                assertEquals("input_quality", status.failure?.code)
                assertTrue("quality evidence must name affected originals", !status.failure?.issues.isNullOrEmpty())
                val recovery = NetworkModule.retrofit(BuildConfig.SERVER_BASE_URL, client)
                    .create(com.comicgrader.app.network.CaptureRecoveryApi::class.java)
                assertEquals(failureJob, recovery.latestJob().jobId)
                try {
                    recovery.retryJob(failureJob, com.comicgrader.app.jobs.CaptureRetryRequest())
                    throw AssertionError("Retry without acknowledgment was accepted")
                } catch (expected: retrofit2.HttpException) {
                    assertEquals(422, expected.code())
                }
                assertEquals(failureJob, recovery.latestJob().jobId)
                android.util.Log.i("ComicGraderGate", "production_quality_recovery_gate=passed job_id=$failureJob")
            }
            return // Read-only recovery gate: no new images or inference run.
        }
        val acceptedSlotIds = contract.requiredSlots.map { it.id }

        // Mint the same B5 identity a real foreground capture owns. This lets
        // the production worker prove B6 receipt linkage and event ACK cleanup.
        val preSubmissionStore = PreSubmissionScanStore.fromContext(context)
        val durableRecord = preSubmissionStore.start(contract.plan, contract.requiredSlots.first().id)
        val recordName = durableRecord.recordName
        val acquisitionEventStore = AcquisitionEventStore.fromContext(context)
        val acquisitionTelemetry = AcquisitionTelemetryRecorder(preSubmissionStore, acquisitionEventStore)
        assertTrue(acquisitionTelemetry.record(recordName, AcquisitionEventType.SESSION_STARTED))

        val filesBySlot = contract.requiredSlots.mapIndexed { index, slot ->
            slot.id to writeCapture(
                name = "${recordName}_${slot.id}.jpg",
                seed = 0xC0FFEEL + index,
            ).absolutePath
        }.toMap()
        assertEquals(acceptedSlotIds.toSet(), filesBySlot.keys)
        assertEquals(filesBySlot.size, filesBySlot.values.toSet().size)

        val evidenceBySlot = filesBySlot.mapValues { (_, path) ->
            preSubmissionStore.evidenceForNativeCapture(File(path))
        }
        preSubmissionStore.checkpoint(
            recordName,
            contract.plan,
            contract.plan,
            contract.requiredSlots.last().id,
            contract.plan.slots.map { slot ->
                val evidence = evidenceBySlot[slot.id]
                if (evidence == null) {
                    PreSubmissionScanStore.PersistedSlot(slot.id, SlotCaptureState.Empty)
                } else {
                    PreSubmissionScanStore.PersistedSlot(
                        slot.id,
                        SlotCaptureState.Accepted,
                        attemptOrdinal = 1,
                        evidence = evidence,
                    )
                }
            },
            PreSubmissionScanStore.Lifecycle.READY,
        )
        contract.requiredSlots.forEach { slot ->
            assertTrue(
                acquisitionTelemetry.record(
                    recordName,
                    AcquisitionEventType.REVIEW_ACCEPTED,
                    slot.id.toAcquisitionSlot(),
                    attempt = 1,
                    facts = AcquisitionFacts(reviewOutcome = ReviewOutcome.ACCEPTED_COMPLETE),
                ),
            )
        }
        assertTrue(acquisitionTelemetry.record(recordName, AcquisitionEventType.REQUIRED_COMPLETE))
        preSubmissionStore.markHandoffPrepared(recordName)

        // Persist the pending submission marker through the REAL app-scoped
        // store, exactly as a foreground submission would leave it.
        val pendingStore = PendingSubmissionStore.fromContext(context)
        runBlocking { pendingStore.markNotYetSubmitted(recordName) }

        // Durable slot-file manifest written BEFORE enqueue, as the carrier
        // does; the engine resolves real files from it at run time.
        PendingUploadFileStore.fromContext(context).save(
            recordName,
            filesBySlot,
        )

        // Enqueue EXACTLY as WorkManagerUploadCarrier.enqueueSubmission does:
        // same input data keys, CONNECTED constraint, exponential backoff,
        // unique work named submission_<record> with KEEP. The WorkManager
        // singleton comes from the production Configuration.Provider config.
        val workManager = WorkManager.getInstance(context)
        val request = OneTimeWorkRequestBuilder<SubmissionWorker>()
            .setInputData(
                workDataOf(
                    SubmissionWorker.KEY_RECORD_NAME to recordName,
                    SubmissionWorker.KEY_COMIC_ID to recordName,
                    SubmissionWorker.KEY_COMIC_TITLE to "Gate Cover",
                    SubmissionWorker.KEY_ISSUE_NUMBER to "1",
                    SubmissionWorker.KEY_SLOT_PLAN to contract.plan.name,
                    SubmissionWorker.KEY_SLOTS to acceptedSlotIds.toTypedArray(),
                ),
            )
            .setConstraints(
                Constraints.Builder()
                    .setRequiredNetworkType(NetworkType.CONNECTED)
                    .build(),
            )
            .setBackoffCriteria(BackoffPolicy.EXPONENTIAL, 10, TimeUnit.SECONDS)
            .build()

        val operation = workManager.enqueueUniqueWork(
            SubmissionWorker.uniqueWorkName(recordName),
            ExistingWorkPolicy.KEEP,
            request,
        )
        operation.result.get(60, TimeUnit.SECONDS)

        // Await termination of the worker on the emulator.
        val deadline = System.currentTimeMillis() + TimeUnit.MINUTES.toMillis(4)
        var info: WorkInfo? = null
        while (System.currentTimeMillis() < deadline) {
            info = workManager.getWorkInfosForUniqueWork(
                SubmissionWorker.uniqueWorkName(recordName),
            ).get()[0]
            if (info.state.isFinished) break
            Thread.sleep(1000)
        }

        assertNotNull("no finished WorkInfo within timeout", info)
        val errorDetail = info!!.outputData.getString(SubmissionWorker.KEY_ERROR_DETAIL)
        assertEquals(
            "worker did not SUCCEED; last state ${info.state}; detail=$errorDetail",
            WorkInfo.State.SUCCEEDED,
            info.state,
        )
        val jobId = info.outputData.getString(SubmissionWorker.KEY_JOB_ID)
        assertNotNull("SUCCEEDED output data missing KEY_JOB_ID", jobId)
        android.util.Log.i("ComicGraderGate", "production_submission_job_id=$jobId record=$recordName")

        // Cross-check durability: engine persisted the same job id and cleared
        // the pending marker.
        runBlocking {
            assertEquals(jobId, pendingStore.jobIdOf(recordName))
            assertEquals(PendingSubmissionState.Submitted, pendingStore.stateOf(recordName))
            assertTrue(
                "server ACKs must clear every acquisition event from the durable ledger",
                acquisitionEventStore.pending(recordName).isEmpty(),
            )
            if (!BuildConfig.ALLOW_DEV_AUTH) {
                val api = NetworkModule.api(
                    BuildConfig.SERVER_BASE_URL,
                    NetworkModule.okHttp(AppIdentity.provider(context), AppIdentity.authenticator(context, BuildConfig.SERVER_BASE_URL)),
                )
                kotlinx.coroutines.withTimeout(TimeUnit.MINUTES.toMillis(8)) {
                    while (true) {
                        val status = api.jobStatus(jobId!!)
                        assertTrue("durable grading job failed", status.status != "failed")
                        if (status.status == "complete") {
                            assertNotNull("completed job lacks its workspace result", status.result)
                            android.util.Log.i("ComicGraderGate", "production_result_poll=passed job_id=$jobId")
                            break
                        }
                        kotlinx.coroutines.delay(3_000)
                    }
                }
            }
        }
    }

    private fun String.toAcquisitionSlot(): AcquisitionSlot = when (this) {
        "front_flat" -> AcquisitionSlot.FRONT_FLAT
        "back_flat" -> AcquisitionSlot.BACK_FLAT
        "front_angled" -> AcquisitionSlot.FRONT_ANGLED
        "back_angled" -> AcquisitionSlot.BACK_ANGLED
        "centerfold" -> AcquisitionSlot.CENTERFOLD
        else -> error("unsupported acquisition slot in served gate: $this")
    }

    /**
     * Credentials arrive once over a nonce-authenticated USB reverse socket.
     * No password/token is compiled in, passed in instrumentation arguments,
     * written to a fixture, or logged. Only the real encrypted token store is
     * retained. This hook exists in the test APK, never the application APK.
     */
    private fun loginWithProductionIdentity() {
        val args = InstrumentationRegistry.getArguments()
        val port = args.getString("credentialPort")?.toIntOrNull()
        val nonce = args.getString("credentialNonce")
        require(port != null && port in 1024..65535 && !nonce.isNullOrBlank()) {
            "Production gate requires its local credential broker"
        }
        val payload = Socket("127.0.0.1", port).use { socket ->
            socket.soTimeout = 15_000
            socket.getOutputStream().write((nonce + "\n").encodeToByteArray())
            socket.getOutputStream().flush()
            JSONObject(socket.getInputStream().bufferedReader().readLine())
        }
        val store = AppIdentity.tokenStore(context)
        val auth = AuthenticationClient(BuildConfig.SERVER_BASE_URL, store)
        val tokens = runBlocking {
            auth.login(payload.getString("email"), payload.getString("password"), "pixel-production-preflight")
        }
        assertEquals(tokens.subject, store.load()?.subject)
        assertTrue("beta must not use development identity", !AppIdentity.provider(context).isDevFallback)
        assertTrue(AppIdentity.provider(context).authHeaders().all { it.name == "Authorization" })
        val refreshed = auth.refreshBlocking()
        assertNotNull("production token refresh failed", refreshed)
        assertEquals(tokens.subject, refreshed!!.subject)
        assertTrue("refresh token must rotate", tokens.refreshToken != refreshed.refreshToken)
        android.util.Log.i("ComicGraderGate", "production_login_and_refresh=passed")
    }
}
