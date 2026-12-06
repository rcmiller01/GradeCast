package com.comicgrader.app.jobs

// Client-side view of the grading job lifecycle. Exactly one variant is live
// at any time. Phase text lives ONLY in [JobProgressState.Polling.phaseLabel],
// which is copied verbatim from the server's message field; there is no local
// phase copy anywhere in this package.
sealed interface JobProgressState {

    /** Nothing submitted yet. */
    data object NotStarted : JobProgressState

    /** POST /grade is in flight. [idempotencyKey] is the durable record ID. */
    data class Submitting(val idempotencyKey: String) : JobProgressState

    /**
     * The job exists and polling is running. [phaseLabel] and [serverStatus]
     * are served copy displayed verbatim, never interpreted locally.
     */
    data class Polling(
        val jobId: String,
        val serverStatus: String,
        val phaseLabel: String?,
        val progress: Float,
    ) : JobProgressState

    /** Terminal success. [finalStatus] carries the full served payload. */
    data class Complete(val finalStatus: PremiumJobStatus) : JobProgressState

    /**
     * WO-H P1-6: a transient poll failure is being retried inside track().
     * Tracking is ALIVE; only bound exhaustion turns this terminal.
     */
    data class Reconnecting(
        val jobId: String,
        val attempt: Int,
        val nextRetryInMs: Long,
    ) : JobProgressState

    /** Terminal failure with a typed cause for the error surface. */
    data class Failed(val error: GradingJobError) : JobProgressState
}

/** Typed failures, one variant per distinct user-relevant outcome. */
sealed interface GradingJobError {

    /** Server rejected the submission (readiness gate, tier, auth, rate limit). */
    data class SubmitRejected(val code: Int, val bodySnippet: String?) : GradingJobError

    /** Job id unknown to the server (404 on poll). */
    data class JobNotFound(val jobId: String, val bodySnippet: String?) : GradingJobError

    /** The job ran but the server reported it failed. */
    data class JobFailed(val jobId: String, val servedMessage: String?, val failure: CaptureFailure? = null) : GradingJobError

    /** Transport-level trouble. */
    data class NetworkFailure(val step: Step, val detail: String?) : GradingJobError {
        enum class Step { Submit, Poll }
    }
}
