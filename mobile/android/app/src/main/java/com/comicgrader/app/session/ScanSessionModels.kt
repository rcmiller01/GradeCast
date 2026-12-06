package com.comicgrader.app.session

import com.comicgrader.app.network.SlotPlan
import com.comicgrader.app.network.SlotPlanSlot
import kotlinx.serialization.Serializable

// Client-side view of one capture slot's lifecycle. Kept as an enum rather
// than booleans so illegal per-slot moves are unrepresentable.
@Serializable
enum class SlotCaptureState {
    /** No photo bound to this slot yet. */
    Empty,

    /** A captured image is bound but not yet accepted by the quality gate. */
    Captured,

    /** The slot passed its gate and counts toward readiness. */
    Accepted,
}

// Per-slot view state: the plan slot definition plus its capture state.
data class SlotState(
    val slot: SlotPlanSlot,
    val capture: SlotCaptureState = SlotCaptureState.Empty,
)

// Sealed state machine for a grading session. Exactly one variant is live at
// any time; there are never scattered booleans (ticket 04 requirement).
sealed interface ScanSessionState {

    /** No session exists yet. The only legal entry into Capturing starts here. */
    data object Idle : ScanSessionState

    /**
     * A plan is declared and slots are being filled. [declaredPlan] is what the
     * client asked for; [effectivePlan] is what the server says actually governs
     * after any slab auto-switch (wire contract wo20260822H). They differ only
     * when the server has switched plans under us.
     */
    data class Capturing(
        val declaredPlan: SlotPlan,
        val effectivePlan: SlotPlan,
        val slots: Map<String, SlotState>,
    ) : ScanSessionState

    /**
     * The intake VLM could not resolve raw-versus-slab and needs the user to
     * confirm the format. No capture work may proceed until confirmed.
     * NOT entered when a slab was merely confirmed; that is a plan switch and
     * stays in Capturing.
     */
    data class BlockedPendingFormatConfirmation(
        val declaredPlan: SlotPlan,
        val effectivePlan: SlotPlan,
        val slots: Map<String, SlotState>,
        val pendingViewId: String? = null,
    ) : ScanSessionState

    /**
     * Every slot the effective plan requires for finalization is Accepted.
     * Submission may proceed. Capture mutations are closed.
     */
    data class ReadyToSubmit(
        val declaredPlan: SlotPlan,
        val effectivePlan: SlotPlan,
        val slots: Map<String, SlotState>,
    ) : ScanSessionState

    val declaredPlanOrNull: SlotPlan?
        get() = when (this) {
            is Idle -> null
            is Capturing -> declaredPlan
            is BlockedPendingFormatConfirmation -> declaredPlan
            is ReadyToSubmit -> declaredPlan
        }

    val effectivePlanOrNull: SlotPlan?
        get() = when (this) {
            is Idle -> null
            is Capturing -> effectivePlan
            is BlockedPendingFormatConfirmation -> effectivePlan
            is ReadyToSubmit -> effectivePlan
        }

    val slotsOrEmpty: Map<String, SlotState>
        get() = when (this) {
            is Idle -> emptyMap()
            is Capturing -> slots
            is BlockedPendingFormatConfirmation -> slots
            is ReadyToSubmit -> slots
        }
}

// Outcome of attempting a transition. Rejected carries enough context to log
// or surface; it never mutates the repository.
sealed interface TransitionResult {
    data class Transitioned(val newState: ScanSessionState) : TransitionResult
    data class Rejected(
        val from: ScanSessionState,
        val command: String,
        val reason: String,
    ) : TransitionResult
}

// Why an upload response changed things, from the wire contract pins on
// POST /grading-pipeline/upload responses.
data class UploadOutcome(
    // The plan actually governing the session after any slab auto-switch.
    // Null means "unchanged"; the caller passes the parsed effective_plan.
    val effectivePlan: SlotPlan?,
    // True only when intake could not resolve raw-versus-slab and needs user
    // confirmation (intake_classification_blocked pin).
    val intakeClassificationBlocked: Boolean,
    val pendingViewId: String? = null,
)
