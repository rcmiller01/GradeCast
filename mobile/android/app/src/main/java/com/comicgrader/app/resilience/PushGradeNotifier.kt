package com.comicgrader.app.resilience

/**
 * Push side of the notification channel split (ADR Decision 10): poll while
 * foreground, push (FCM) when backgrounded. Never a user-facing setting for
 * the mechanism itself.
 *
 * TODO: real FCM integration requires server-side setup (Firebase project,
 * google-services.json, device-token registration endpoint). Stubbed behind
 * this interface so callers depend on the seam, not Firebase. No real
 * Firebase credentials ship with v1.
 */
interface GradePushNotifier {

    /**
     * Registers the device for "grade ready" pushes. Returns false while no
     * real FCM backend exists. Registration failure must NEVER affect an
     * in-flight or pending submission: foreground polling remains the
     * fallback and the guaranteed outcome stands without push.
     */
    suspend fun registerForGradePush(): Boolean
}

/** v1 stub. No Firebase SDK dependency, no credentials, no network calls. */
class NoopGradePushNotifier : GradePushNotifier {
    override suspend fun registerForGradePush(): Boolean = false
}
