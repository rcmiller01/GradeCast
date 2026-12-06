package com.comicgrader.app.jobs

// WO-G P1-3: app-side observer for the WorkManager submission leg. When the
// SubmissionWorker succeeds it carries the backend job id in its output data;
// this observer reads that id, hands it to GradingJobController.track(), and
// the controller's state flow drives JobProgressScreen, which routes terminal
// complete (with the served result payload) to the Audit/results screen.

import androidx.work.WorkInfo
import androidx.work.WorkManager
import com.comicgrader.app.resilience.SubmissionWorker
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.withContext
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.flow
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.catch
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.emitAll
import kotlinx.coroutines.flow.transformWhile

/** Acceptance, terminal failure and an observation timeout are different facts. */
sealed interface SubmissionObservation {
    data class Accepted(val jobId: String) : SubmissionObservation
    data class Failed(val detail: String) : SubmissionObservation
    data object Cancelled : SubmissionObservation
    data class Pending(val reason: PendingReason) : SubmissionObservation

    enum class PendingReason { WorkActive, WorkMissing, StatusUnavailable, AcceptanceUnconfirmed }
}

internal fun submissionObservation(
    infos: List<WorkInfo>,
    persistedJobId: String?,
): SubmissionObservation {
    val jobId = persistedJobId?.takeIf { it.isNotBlank() }
        ?: infos.asSequence().filter { it.state == WorkInfo.State.SUCCEEDED }
            .mapNotNull { it.outputData.getString(SubmissionWorker.KEY_JOB_ID) }
            .firstOrNull { it.isNotBlank() }
    if (jobId != null) return SubmissionObservation.Accepted(jobId)
    // A newer active attempt must not be mistaken for an old terminal run.
    if (infos.any { !it.state.isFinished }) {
        return SubmissionObservation.Pending(SubmissionObservation.PendingReason.WorkActive)
    }
    infos.firstOrNull { it.state == WorkInfo.State.FAILED }?.let {
        return SubmissionObservation.Failed(
            it.outputData.getString(SubmissionWorker.KEY_ERROR_DETAIL)
                ?.trim()?.takeIf(String::isNotEmpty)?.take(2_000)
                ?: "The upload stopped without an error detail. Server acceptance is not confirmed.",
        )
    }
    if (infos.any { it.state == WorkInfo.State.CANCELLED }) return SubmissionObservation.Cancelled
    return SubmissionObservation.Pending(
        if (infos.isEmpty()) SubmissionObservation.PendingReason.WorkMissing
        else SubmissionObservation.PendingReason.AcceptanceUnconfirmed,
    )
}

/**
 * Watches the WorkManager operation outcome for one logical submission.
 *
 * [awaitJobIdAndTrack] polls the unique work's info until a SUCCEEDED run is
 * visible, extracts KEY_JOB_ID from the output data, and calls
 * [GradingJobController.track] so progress lands on the job-progress surface.
 * Falls back to the job id persisted in PendingSubmissionStore (process-death
 * recovery), then to null when no successful outcome exists yet.
 */
class SubmissionJobObserver(
    // Null in headless slices/tests where only the persisted job id is read.
    private val workManager: WorkManager?,
    private val jobController: GradingJobController,
    private val jobIdLookup: suspend (recordName: String) -> String?,
    private val pollDelayMs: Long = 500L,
    private val workInfoLookup: suspend (String) -> List<WorkInfo> = { recordName ->
        // Never block the UI dispatcher on WorkManager's database future.
        withContext(Dispatchers.IO) {
            workManager?.getWorkInfosForUniqueWork(SubmissionWorker.uniqueWorkName(recordName))
                ?.get(5, TimeUnit.SECONDS).orEmpty()
        }
    },
    private val workInfoUpdates: (String) -> Flow<List<WorkInfo>> = { recordName ->
        workManager?.getWorkInfosForUniqueWorkFlow(SubmissionWorker.uniqueWorkName(recordName))
            ?: flow { emit(workInfoLookup(recordName)) }
    },
) {
    /**
     * Database-driven UI observation, scoped to its collector. It stays subscribed
     * across retry backoff and failed attempts so a same-ID replacement is visible.
     * Confirmed server acceptance ends the subscription; no network polling occurs.
     */
    @OptIn(kotlinx.coroutines.ExperimentalCoroutinesApi::class)
    fun observeOutcomes(recordName: String): Flow<SubmissionObservation> = flow {
        require(recordName.isNotBlank())
        val persisted = try {
            jobIdLookup(recordName)
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (_: Exception) {
            null
        }
        if (!persisted.isNullOrBlank()) {
            emit(SubmissionObservation.Accepted(persisted))
        } else {
            emitAll(workInfoUpdates(recordName).map { infos ->
                val jobId = try {
                    jobIdLookup(recordName)
                } catch (cancelled: CancellationException) {
                    throw cancelled
                } catch (_: Exception) {
                    null
                }
                submissionObservation(infos, jobId)
            })
        }
    }.catch { error ->
        if (error is CancellationException) throw error
        emit(SubmissionObservation.Pending(SubmissionObservation.PendingReason.StatusUnavailable))
    }.distinctUntilChanged().transformWhile { outcome ->
        emit(outcome)
        outcome !is SubmissionObservation.Accepted
    }

    /**
     * Observe server acceptance or a terminal transport outcome. Exhausting
     * [maxPolls] returns Pending, never a fabricated failure or acceptance.
     * This does not submit anything or poll server grading to completion.
     */
    suspend fun awaitOutcome(
        recordName: String,
        maxPolls: Int = DEFAULT_MAX_POLLS,
    ): SubmissionObservation {
        require(recordName.isNotBlank())
        require(maxPolls > 0)
        var latest: SubmissionObservation = SubmissionObservation.Pending(
            SubmissionObservation.PendingReason.StatusUnavailable,
        )
        repeat(maxPolls) { poll ->
            // Read the durable acceptance first, even when WorkManager is unavailable.
            val persistedId = try {
                jobIdLookup(recordName)
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (_: Exception) {
                null
            }
            if (!persistedId.isNullOrBlank()) return SubmissionObservation.Accepted(persistedId)
            latest = try {
                submissionObservation(workInfoLookup(recordName), persistedId)
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (_: Exception) {
                SubmissionObservation.Pending(SubmissionObservation.PendingReason.StatusUnavailable)
            }
            // Only an observed active worker warrants continued polling. Missing
            // or unreadable status needs an honest review surface immediately.
            if ((latest as? SubmissionObservation.Pending)?.reason !=
                SubmissionObservation.PendingReason.WorkActive
            ) return latest
            if (poll + 1 < maxPolls) delay(pollDelayMs)
        }
        return latest
    }

    /** Compatibility for callers interested only in an accepted backend job. */
    suspend fun awaitJobId(recordName: String, maxPolls: Int = DEFAULT_MAX_POLLS): String? =
        (awaitOutcome(recordName, maxPolls) as? SubmissionObservation.Accepted)?.jobId

    /**
     * Legacy/result-screen path: wait for server acceptance, then keep
     * tracking the job to its terminal state.
     */
    suspend fun awaitJobIdAndTrack(
        recordName: String,
        maxPolls: Int = DEFAULT_MAX_POLLS,
    ): JobProgressState? = awaitJobId(recordName, maxPolls)?.let { jobController.track(it) }

    companion object {
        const val DEFAULT_MAX_POLLS = 240
    }
}
