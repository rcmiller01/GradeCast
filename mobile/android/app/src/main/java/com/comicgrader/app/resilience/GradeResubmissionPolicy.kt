package com.comicgrader.app.resilience

/**
 * Bounded automatic re-submission policy for POST /grading-pipeline/grade
 * (ADR Decision 11, "Submitted but never accepted").
 *
 * RETRY LAYERING (never stack application retries on WorkManager backoff):
 *
 *   - Upload transport failures (presign/PUT network trouble, 5xx): owned by
 *     WorkManager. The worker returns Result.retry() and WorkManager's
 *     exponential backoff schedules the next attempt, capped by
 *     [MAX_WORKMANAGER_ATTEMPTS] checked against runAttemptCount.
 *   - Grade submission transient failures (network, timeout, 5xx): owned by
 *     THIS policy at the application layer inside a single worker run. The
 *     worker deliberately does NOT Result.retry() for these; WorkManager's
 *     backoff is never applied on top of this loop.
 *   - Grade submission terminal rejections (4xx such as readiness 422 or
 *     auth 401): no retry anywhere. Retrying cannot change the outcome.
 *
 * Every automatic attempt of a given logical submission carries the SAME
 * idempotency key (the durable local record ID), so the backend deduplicates;
 * the cap exists because each retry that reaches grading executes VLM judge
 * lanes at real cost (ADR Decision 9).
 */
object GradeResubmissionPolicy {

    /** Automatic attempts per logical submission before user action is required. */
    const val MAX_AUTO_RESUBMITS = 3

    /**
     * Cap on WorkManager-driven attempts for the upload leg. Checked against
     * runAttemptCount in [com.comicgrader.app.resilience.SubmissionWorker];
     * WorkManager itself has no built-in attempt limit.
     */
    const val MAX_WORKMANAGER_ATTEMPTS = 5

    /** One failure mode class, decided by the caller that saw the exception. */
    enum class FailureKind { Transient, Terminal }

    sealed interface Decision {
        /** Try again now (application-layer retry, same idempotency key). */
        data object RetryNow : Decision

        /** Stop: surface the persistent not-yet-submitted state to the user. */
        data object GiveUpToUser : Decision
    }

    /**
     * Decides what happens after [attempt] (1-based) failed with [kind].
     * Attempt numbers are per logical submission, never per process.
     */
    fun decide(attempt: Int, kind: FailureKind): Decision = when {
        kind == FailureKind.Terminal -> Decision.GiveUpToUser
        attempt >= MAX_AUTO_RESUBMITS -> Decision.GiveUpToUser
        else -> Decision.RetryNow
    }
}
