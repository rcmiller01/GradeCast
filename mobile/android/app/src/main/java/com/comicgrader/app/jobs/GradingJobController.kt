package com.comicgrader.app.jobs

import com.comicgrader.app.network.ComicGraderApi
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import retrofit2.HttpException
import java.io.IOException

/**
 * Drives one grading job end to end (ticket 08):
 *
 *   1. POST /grading-pipeline/grade (form-urlencoded comic_id) with an
 *      Idempotency-Key header carrying the durable local record ID from
 *      [SubmissionRecordStore]. Retries of the same record reuse the same key,
 *      so the backend can deduplicate.
 *   2. Polls GET /grading-pipeline/job/{job_id} on a fixed interval until the
 *      server reports a terminal status (complete | failed), surfacing only
 *      server-provided phase labels along the way.
 *   3. Terminal states land as [JobProgressState.Complete] (results placeholder,
 *      ticket 09 renders for real) or [JobProgressState.Failed].
 *
 * WO-H P1-6: transient poll trouble (IOException, read timeouts, 5xx) no
 * longer kills tracking on first sight. The loop enters an explicit
 * [JobProgressState.Reconnecting] state and retries with exponential backoff;
 * only bound exhaustion or a definitive 4xx (404 job unknown, other client
 * rejections) is terminal.
 *
 * Cancellation of the calling scope stops polling cleanly.
 */
class GradingJobController(
    private val api: ComicGraderApi,
    private val recordStore: SubmissionRecordStore,
    private val pollIntervalMs: Long = DEFAULT_POLL_INTERVAL_MS,
    // WO-H P1-6: how many consecutive transient poll failures are tolerated
    // before tracking gives up.
    private val pollRetryLimit: Int = DEFAULT_POLL_RETRY_LIMIT,
    // WO-H P1-6: backoff base between reconnect attempts; attempt n waits
    // retryBackoffMs * 2^(n-1), capped at maxRetryBackoffMs.
    private val retryBackoffMs: Long = DEFAULT_RETRY_BACKOFF_MS,
    private val maxRetryBackoffMs: Long = DEFAULT_MAX_RETRY_BACKOFF_MS,
    // Test seam: override the delay source so backoff tests do not sleep.
    internal val sleeper: suspend (Long) -> Unit = { delay(it) },
) {

    private val _state = MutableStateFlow<JobProgressState>(JobProgressState.NotStarted)
    val state: StateFlow<JobProgressState> = _state.asStateFlow()

    /**
     * Submits the session identified by [comicId] under the durable record ID
     * for [recordName], then polls to a terminal state. Suspends until
     * terminal or cancelled.
     */
    suspend fun submitAndTrack(comicId: String, recordName: String): JobProgressState {
        // Resolve the key BEFORE any network call so every retry of this
        // logical submission carries an identical Idempotency-Key.
        val idempotencyKey = recordStore.getOrCreateRecordId(recordName)
        _state.value = JobProgressState.Submitting(idempotencyKey)

        val submitted = try {
            api.submitGrade(comicId = comicId, idempotencyKey = idempotencyKey)
        } catch (e: HttpException) {
            return fail(JobProgressState.Failed(GradingJobError.SubmitRejected(e.code(), e.errorBodySnippet())))
        } catch (e: IOException) {
            return fail(
                JobProgressState.Failed(
                    GradingJobError.NetworkFailure(GradingJobError.NetworkFailure.Step.Submit, e.message),
                ),
            )
        }

        return track(submitted.jobId)
    }

    /**
     * Attaches the poll loop to an already-known job id (for example after a
     * process restart with a persisted job). Same terminal routing.
     */
    suspend fun track(jobId: String): JobProgressState {
        var consecutiveFailures = 0
        while (true) {
            val status = try {
                api.jobStatus(jobId)
            } catch (e: HttpException) {
                if (e.code() == 404) {
                    return fail(JobProgressState.Failed(GradingJobError.JobNotFound(jobId, e.errorBodySnippet())))
                }
                if (e.code() in 500..599) {
                    // WO-H P1-6: server-side blips are transient.
                    val exhausted = !awaitReconnect(jobId, consecutiveFailures++)
                    if (exhausted) {
                        return fail(pollNetworkFailure("HTTP ${e.code()} after $consecutiveFailures failure(s)"))
                    }
                    continue
                }
                // Definitive client-side rejection: never retried.
                return fail(
                    JobProgressState.Failed(
                        GradingJobError.NetworkFailure(GradingJobError.NetworkFailure.Step.Poll, "HTTP ${e.code()}"),
                    ),
                )
            } catch (e: IOException) {
                // Connection resets, DNS blips, read timeouts: transient by
                // definition. Retry within the bound instead of failing.
                val exhausted = !awaitReconnect(jobId, consecutiveFailures++)
                if (exhausted) {
                    return fail(pollNetworkFailure(e.message ?: "IOException after $consecutiveFailures failure(s)"))
                }
                continue
            }
            // A successful poll resets the transient counter: one bad minute
            // must not consume the budget of a later outage.
            consecutiveFailures = 0
            when (status.status) {
                STATUS_COMPLETE -> return transition(JobProgressState.Complete(status))
                STATUS_FAILED -> return fail(JobProgressState.Failed(GradingJobError.JobFailed(jobId, status.message, status.failure)))
                else -> _state.value = JobProgressState.Polling(
                    jobId = status.jobId,
                    serverStatus = status.status,
                    phaseLabel = status.message,
                    progress = status.progress,
                )
            }
            sleeper(pollIntervalMs)
        }
    }

    /**
     * WO-H P1-6: surfaces the explicit Reconnecting state and backs off.
     * Returns false when the retry bound is exhausted (caller terminates).
     */
    private suspend fun awaitReconnect(jobId: String, failuresSoFar: Int): Boolean {
        if (failuresSoFar >= pollRetryLimit) return false
        val backoff = minOf(retryBackoffMs shl failuresSoFar.coerceAtMost(16), maxRetryBackoffMs)
        _state.value = JobProgressState.Reconnecting(
            jobId = jobId,
            attempt = failuresSoFar + 1,
            nextRetryInMs = backoff,
        )
        sleeper(backoff)
        return true
    }

    private fun pollNetworkFailure(detail: String) = JobProgressState.Failed(
        GradingJobError.NetworkFailure(GradingJobError.NetworkFailure.Step.Poll, detail),
    )

    private fun fail(next: JobProgressState.Failed): JobProgressState {
        _state.value = next
        return next
    }

    private fun transition(next: JobProgressState): JobProgressState {
        _state.value = next
        return next
    }

    private fun HttpException.errorBodySnippet(): String? =
        try { response()?.errorBody()?.string()?.take(200) } catch (_: Exception) { null }

    companion object {
        const val DEFAULT_POLL_INTERVAL_MS = 1_000L
        const val DEFAULT_POLL_RETRY_LIMIT = 5
        const val DEFAULT_RETRY_BACKOFF_MS = 500L
        const val DEFAULT_MAX_RETRY_BACKOFF_MS = 8_000L
        const val STATUS_PENDING = "pending"
        const val STATUS_PROCESSING = "processing"
        const val STATUS_COMPLETE = "complete"
        const val STATUS_FAILED = "failed"
        const val IDEMPOTENCY_HEADER = "Idempotency-Key"
    }
}
