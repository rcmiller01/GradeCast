package com.comicgrader.app.resilience

import android.content.Context
import androidx.work.CoroutineWorker
import androidx.work.ForegroundInfo
import androidx.work.WorkerParameters
import androidx.work.workDataOf
import com.comicgrader.app.network.ComicGraderApi
import com.comicgrader.app.jobs.SubmissionRecordStore
import com.comicgrader.app.upload.UploadUseCase
import kotlinx.coroutines.CancellationException

/**
 * WorkManager carrier for one logical submission (android/CLAUDE.md uploads:
 * network constraint, survives process death, foreground service for long
 * transfers). Delegates all decisions to [SubmissionEngine] and maps the
 * outcome to WorkManager results with ONE retry layer per failure mode:
 *
 *   - Upload transient trouble -> Result.retry(): WorkManager's exponential
 *     backoff owns this failure mode, capped by MAX_WORKMANAGER_ATTEMPTS
 *     checked against runAttemptCount (WorkManager has no built-in cap).
 *   - Grade submit trouble -> handled inside the engine's bounded application
 *     loop; maps to Result.failure() here so WorkManager backoff NEVER stacks
 *     on top of it.
 *
 * The worker is stateless across runs; durability lives in DataStore
 * (record IDs, pending-submission marker), so process death loses nothing.
 */
class SubmissionWorker(
    appContext: Context,
    params: WorkerParameters,
    private val engineFactory: (Context) -> SubmissionEngine,
    // WO-G P1-3: test seam for the job-id persistence store. Null uses the
    // application-scoped store.
    private val pendingStoreOverride: PendingSubmissionStore? = null,
) : CoroutineWorker(appContext, params) {

    @Suppress("TooGenericExceptionCaught")
    override suspend fun doWork(): Result {
        // WO-H P2: long transfers must not be killed by background
        // allowances, so promote to a foreground service for the duration of
        // the run. Failure to promote (e.g. in Robolectric tests or without
        // permission) never fails the work itself.
        try {
            setForeground(getForegroundInfo())
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (_: Exception) {
        }

        val recordName = inputData.getString(KEY_RECORD_NAME)?.takeIf { it.isNotBlank() }
            ?: return failure("The saved submission is missing its record ID. Keep your app data for support.")
        val comicId = inputData.getString(KEY_COMIC_ID)?.takeIf { it.isNotBlank() }
            ?: return failure("The saved submission is missing its comic ID. Keep your app data for support.")
        val telemetry = com.comicgrader.app.telemetry.NetworkTelemetry.fromContext(applicationContext)
        runCatching { telemetry.recordWorker("submission_worker_started", recordName, runAttemptCount) }

        // Cap WorkManager's own attempts. Without this the backoff loop is
        // unbounded, which is both a battery and a COGS problem.
        if (runAttemptCount >= GradeResubmissionPolicy.MAX_WORKMANAGER_ATTEMPTS) {
            return failure("Automatic upload attempts have stopped. Check this saved submission before trying again.", recordUploadFailure = true)
        }

        return try {
            val engine = engineFactory(applicationContext)
            when (
                val outcome = engine.run(
                    recordName = recordName,
                    comicId = comicId,
                    comicTitle = inputData.getString(KEY_COMIC_TITLE).orEmpty(),
                    issueNumber = inputData.getString(KEY_ISSUE_NUMBER).orEmpty(),
                    slotPlan = inputData.getString(KEY_SLOT_PLAN),
                    acceptedSlotIds = inputData.getStringArray(KEY_SLOTS)?.toList().orEmpty(),
                    bytesBySlot = emptyMap(), // bytes arrive via the upload seam's own storage
                )
            ) {
                is SubmissionEngine.Outcome.Submitted -> {
                    runCatching {
                        telemetry.recordWorker("submission_worker_succeeded", recordName, runAttemptCount)
                    }
                    // Grade ready (alpha plan M4.4): start looking for this comic's result.
                    runCatching { com.comicgrader.app.results.ReadyCheck.start(applicationContext) }
                    // WO-G P1-3: the engine has already persisted the job id;
                    // hand it to observers through WorkManager output data.
                    Result.success(workDataOf(KEY_JOB_ID to outcome.jobId))
                }
                // One layer: transient upload failure retries under
                // WorkManager backoff only.
                is SubmissionEngine.Outcome.UploadRetryWithBackoff -> {
                    if (runAttemptCount + 1 >= GradeResubmissionPolicy.MAX_WORKMANAGER_ATTEMPTS) {
                        runCatching { telemetry.recordWorker("submission_worker_failed", recordName, runAttemptCount) }
                        failure(outcome.detail, recordUploadFailure = true)
                    } else {
                        runCatching { telemetry.recordWorker("submission_worker_retry", recordName, runAttemptCount) }
                        Result.retry()
                    }
                }
                // Bounded app-level retries exhausted or terminal: stop.
                // WorkManager must not retry what the policy gave up on.
                is SubmissionEngine.Outcome.NotYetSubmitted -> {
                    runCatching {
                        telemetry.recordWorker("submission_worker_failed", recordName, runAttemptCount)
                    }
                    failure(outcome.detail)
                }
            }
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (e: Exception) {
            runCatching {
                telemetry.recordWorker("submission_worker_crashed", recordName, runAttemptCount)
            }
            // Unexpected crash: let the framework treat it as retryable up to
            // the same cap so a killed process resumes (survives process death).
            if (runAttemptCount + 1 < GradeResubmissionPolicy.MAX_WORKMANAGER_ATTEMPTS) {
                Result.retry()
            } else {
                failure("${e::class.java.simpleName}: ${e.message.orEmpty()}".trimEnd(), recordUploadFailure = true)
            }
        }
    }

    // WorkManager Data is bounded; an unusually long exception must not erase
    // the failure by causing another exception while constructing its result.
    private fun failure(detail: String, recordUploadFailure: Boolean = false): Result {
        if (recordUploadFailure) {
            inputData.getString(KEY_RECORD_NAME)?.takeIf { it.isNotBlank() }?.let { recordName ->
                // The original identity, pending marker and accepted files remain available
                // for a checked same-ID retry. Only transport completion is recorded here.
                runCatching {
                    com.comicgrader.app.history.HistoryStore.fromContext(applicationContext).record(
                        recordId = recordName,
                        planName = inputData.getString(KEY_SLOT_PLAN) ?: "unknown",
                        outcome = com.comicgrader.app.history.ScanOutcome.FAILED,
                    )
                }
            }
        }
        return Result.failure(workDataOf(KEY_ERROR_DETAIL to detail.take(2_000)))
    }

    /**
     * Foreground service binding for transfers that outlive background
     * allowances. dataSync type per manifest; failure to promote (e.g. in
     * tests) never fails the work itself.
     */
    override suspend fun getForegroundInfo(): ForegroundInfo =
        try {
            // WO-H gate fix: on targetSdk 35 the FGS type must be stated in
            // the ForegroundInfo itself, not only in the manifest. A typeless
            // info starts SystemForegroundService with type none and Android
            // kills the process asynchronously (InvalidForegroundServiceTypeException),
            // outside any try/catch in doWork().
            ForegroundInfo(
                NOTIFICATION_ID,
                NotificationContent.statusNotification(applicationContext),
                android.content.pm.ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC,
            )
        } catch (_: Exception) {
            ForegroundInfo(
                NOTIFICATION_ID,
                android.app.Notification(),
                android.content.pm.ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC,
            )
        }

    companion object {
        const val KEY_RECORD_NAME = "record_name"
        const val KEY_COMIC_ID = "comic_id"
        const val KEY_COMIC_TITLE = "comic_title"
        const val KEY_ISSUE_NUMBER = "issue_number"
        const val KEY_SLOT_PLAN = "slot_plan"
        const val KEY_SLOTS = "slots"
        /** WO-G P1-3: output data key carrying the backend job id on success. */
        const val KEY_JOB_ID = "job_id"
        const val KEY_ERROR_DETAIL = "error_detail"
        const val NOTIFICATION_ID = 4711

        /** Unique per logical submission; KEEP keeps an enqueued chain stable. */
        fun uniqueWorkName(recordName: String) = "submission_$recordName"
    }
}
