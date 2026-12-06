package com.comicgrader.app.upload

import android.content.Context
import androidx.work.BackoffPolicy
import androidx.work.Constraints
import androidx.work.Data
import androidx.work.ExistingWorkPolicy
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.WorkManager
import com.comicgrader.app.jobs.SubmissionRecordStore
import com.comicgrader.app.resilience.PendingSubmissionStore
import com.comicgrader.app.resilience.ScanRecordIdAllocator
import com.comicgrader.app.resilience.SubmissionEngine
import com.comicgrader.app.resilience.SubmissionWorker
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

/**
 * The WorkManager carrier around the upload use-case seam (ticket 11).
 *
 * Enqueues one uniquely named SubmissionWorker per logical submission with a
 * network constraint and exponential backoff; work survives process death by
 * construction. The record name is minted exactly once here (via
 * [ScanRecordIdAllocator]) when a NEW logical submission starts and is passed
 * through the payload so every retry reuses it and its idempotency key.
 *
 * Work order A: slot image FILE PATHS are persisted to the durable
 * [PendingUploadFileStore] manifest BEFORE enqueue, keyed by record name. The
 * engine reads that manifest at run time and hands real files to the upload
 * use case the carrier was built with: [capture] (/capture-submissions, the
 * production path) or [canonical] (the earlier per-view
 * /grading-pipeline/upload, not wired for a tester's comic). WorkManager input
 * Data never carries bytes.
 */
class WorkManagerUploadCarrier(
    private val context: Context,
    private val uploadUseCase: UploadUseCase,
) {

    /**
     * Starts (or resumes) submission for a logical scan. Pass [recordName]
     * only when retrying an existing logical submission; null mints a fresh
     * per-scan identity. Returns the record name to hold onto for retries.
     */
    suspend fun enqueueSubmission(
        comicId: String,
        comicTitle: String,
        issueNumber: String,
        slotPlan: String?,
        acceptedSlotIds: List<String>,
        recordName: String? = null,
        // Work order A: slot id to local image file path. Persisted to the
        // manifest store so retries after process death still find them.
        filesBySlot: Map<String, String> = emptyMap(),
    ): String {
        val stableName = ScanRecordIdAllocator(
            SubmissionRecordStore.fromContext(context),
        ).allocate(recordName)

        if (filesBySlot.isNotEmpty()) {
            PendingUploadFileStore.fromContext(context).save(stableName, filesBySlot)
        }

        val data = Data.Builder()
            .putString(SubmissionWorker.KEY_RECORD_NAME, stableName)
            // The capture archive contract uses the durable record name as its
            // idempotency key. Comic identity is populated later by OCR/audit.
            .putString(SubmissionWorker.KEY_COMIC_ID, stableName)
            .putString(SubmissionWorker.KEY_COMIC_TITLE, comicTitle)
            .putString(SubmissionWorker.KEY_ISSUE_NUMBER, issueNumber)
            .putString(SubmissionWorker.KEY_SLOT_PLAN, slotPlan)
            .putStringArray(SubmissionWorker.KEY_SLOTS, acceptedSlotIds.toTypedArray())
            .build()

        val request = OneTimeWorkRequestBuilder<SubmissionWorker>()
            .setInputData(data)
            .setConstraints(
                Constraints.Builder()
                    .setRequiredNetworkType(NetworkType.CONNECTED)
                    .build(),
            )
            .setBackoffCriteria(BackoffPolicy.EXPONENTIAL, 10, TimeUnit.SECONDS)
            .build()

        // Make the outbox visible before scheduling. The worker writes this
        // marker again when it starts, so a process death at either boundary
        // still leaves the logical submission discoverable at launch.
        PendingSubmissionStore.fromContext(context).markNotYetSubmitted(stableName)

        val operation = WorkManager.getInstance(context).enqueueUniqueWork(
            SubmissionWorker.uniqueWorkName(stableName),
            ExistingWorkPolicy.KEEP,
            request,
        )
        // enqueueUniqueWork is asynchronous. Do not tell Capture that its
        // photos are safely queued (or clear its session) until WorkManager's
        // database transaction has completed.
        withContext(Dispatchers.IO) {
            operation.result.get(ENQUEUE_CONFIRMATION_TIMEOUT_SECONDS, TimeUnit.SECONDS)
        }
        return stableName
    }

    companion object {
        private const val ENQUEUE_CONFIRMATION_TIMEOUT_SECONDS = 15L

        /** Production engine factory shared by the worker's default path. */
        fun defaultEngineFactory(uploadUseCase: UploadUseCase): (Context) -> SubmissionEngine =
            { context ->
                SubmissionEngine(
                    recordStore = SubmissionRecordStore.fromContext(context),
                    pendingStore = PendingSubmissionStore.fromContext(context),
                    uploadUseCase = uploadUseCase,
                    api = com.comicgrader.app.network.NetworkModule.api(
                        com.comicgrader.app.BuildConfig.SERVER_BASE_URL,
                        com.comicgrader.app.network.NetworkModule.okHttp(
                            com.comicgrader.app.auth.AppIdentity.provider(context),
                            com.comicgrader.app.auth.AppIdentity.authenticator(
                                context,
                                com.comicgrader.app.BuildConfig.SERVER_BASE_URL,
                            ),
                            com.comicgrader.app.telemetry.NetworkTelemetry.fromContext(context),
                        ),
                    ),
                    uploadFileStore = PendingUploadFileStore.fromContext(context),
                )
            }

        /**
         * Work order A factory: wires [GradingPipelineUploadUseCase]
         * (POST /grading-pipeline/upload multipart) into the carrier and the
         * engine's file-manifest resolution. Not used by the app since the
         * capture archive; [capture] is the production factory.
         */
        fun canonical(
            baseUrl: String,
            identityClient: okhttp3.OkHttpClient,
        ): (context: Context) -> WorkManagerUploadCarrier =
            { context ->
                WorkManagerUploadCarrier(
                    context,
                    GradingPipelineUploadUseCase.create(baseUrl, identityClient),
                )
            }

        /** Production capture-only archive path with durable server receipts. */
        fun capture(
            baseUrl: String,
            identityClient: okhttp3.OkHttpClient,
        ): (context: Context) -> WorkManagerUploadCarrier =
            { context ->
                WorkManagerUploadCarrier(
                    context,
                    CaptureUploadUseCase.create(
                        baseUrl,
                        identityClient,
                        com.comicgrader.app.telemetry.TelemetryEventStore.fromContext(context),
                        com.comicgrader.app.telemetry.AcquisitionTelemetryRecorder(
                            com.comicgrader.app.session.PreSubmissionScanStore.fromContext(context),
                            com.comicgrader.app.telemetry.AcquisitionEventStore.fromContext(context),
                        ),
                        captureStore = com.comicgrader.app.camera.StockCameraRequestStore(context.filesDir),
                    ),
                )
            }
    }
}
