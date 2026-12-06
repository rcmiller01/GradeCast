package com.comicgrader.app.session

import com.comicgrader.app.network.SlotGuide
import com.comicgrader.app.network.SlotPlan
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

/**
 * Owns the client-side view of a grading session: declared plan, per-slot
 * capture state, the effective plan from server responses, and
 * intake_classification_blocked handling. Pure Kotlin, no Android framework
 * deps, so it stays unit-testable (ticket 04).
 *
 * State machine:
 *   Idle -> Capturing(plan, slotStates)
 *   Capturing -> Capturing (slot capture/accept, plan switch via effective_plan)
 *   Capturing -> BlockedPendingFormatConfirmation (intake_classification_blocked)
 *   BlockedPendingFormatConfirmation -> Capturing (user confirms format)
 *   Capturing -> ReadyToSubmit (all finalization-required slots Accepted)
 *   ReadyToSubmit -> Idle (session consumed by submit)
 *
 * Everything else is rejected and returned as [TransitionResult.Rejected];
 * the repository state never mutates on a rejection.
 */
class ScanSessionRepository {

    private val _state = MutableStateFlow<ScanSessionState>(ScanSessionState.Idle)
    val state: StateFlow<ScanSessionState> = _state.asStateFlow()

    // ------------------------------------------------------------------
    // Idle -> Capturing
    // ------------------------------------------------------------------

    /** Declares the plan and opens the session for capture. Legal only in Idle. */
    fun start(plan: SlotPlan): TransitionResult {
        val current = _state.value
        if (current !is ScanSessionState.Idle) {
            return rejected(current, "start", "a session is already open; reset first")
        }
        return transitioned(ScanSessionState.Capturing(plan, plan, emptySlots(plan)))
    }

    /**
     * Rehydrates a previously checkpointed capture session. The caller has
     * already validated its app-private file evidence; this method validates
     * only the pure state-machine shape and never guesses missing slots.
     */
    fun restore(
        declaredPlan: SlotPlan,
        effectivePlan: SlotPlan,
        capturesBySlot: Map<String, SlotCaptureState>,
    ): TransitionResult {
        val current = _state.value
        if (current !is ScanSessionState.Idle) {
            return rejected(current, "restore", "a session is already open; reset first")
        }
        val expected = effectivePlan.slots.map { it.id }.toSet()
        if (capturesBySlot.keys != expected) {
            return rejected(current, "restore", "saved slot states do not match the effective plan")
        }
        val restored = ScanSessionState.Capturing(
            declaredPlan,
            effectivePlan,
            effectivePlan.slots.associate { slot ->
                slot.id to SlotState(slot, requireNotNull(capturesBySlot[slot.id]))
            },
        )
        return if (allRequiredAccepted(restored)) transitioned(toReady(restored)) else transitioned(restored)
    }

    // ------------------------------------------------------------------
    // Capturing slot work
    // ------------------------------------------------------------------

    /** Binds a capture to a slot: Empty -> Captured (or stays Captured on retake). */
    fun capture(slotId: String): TransitionResult {
        val current = _state.value
        if (current !is ScanSessionState.Capturing) {
            return rejected(current, "capture($slotId)", "capture only happens while Capturing")
        }
        val slotState = current.slots[slotId]
            ?: return rejected(current, "capture($slotId)", "slot not in effective plan")
        when (slotState.capture) {
            SlotCaptureState.Accepted -> return rejected(
                current, "capture($slotId)", "slot already accepted; accepted slots are closed",
            )
            SlotCaptureState.Empty, SlotCaptureState.Captured -> Unit
        }
        return transitioned(
            current.copy(slots = current.slots.updated(slotId, slotState.copy(capture = SlotCaptureState.Captured))),
        )
    }

    /** Rejects the pending photo so the same slot can be captured again. */
    fun rejectCapture(slotId: String): TransitionResult {
        val current = _state.value
        if (current !is ScanSessionState.Capturing) {
            return rejected(current, "rejectCapture($slotId)", "rejection only happens while Capturing")
        }
        val slotState = current.slots[slotId]
            ?: return rejected(current, "rejectCapture($slotId)", "slot not in effective plan")
        if (slotState.capture != SlotCaptureState.Captured) {
            return rejected(
                current,
                "rejectCapture($slotId)",
                "only a Captured slot can be rejected (was ${slotState.capture})",
            )
        }
        return transitioned(
            current.copy(slots = current.slots.updated(slotId, slotState.copy(capture = SlotCaptureState.Empty))),
        )
    }

    /** Marks a captured slot as passed: Captured -> Accepted. */
    fun accept(slotId: String): TransitionResult {
        val current = _state.value
        if (current !is ScanSessionState.Capturing) {
            return rejected(current, "accept($slotId)", "acceptance only happens while Capturing")
        }
        val slotState = current.slots[slotId]
            ?: return rejected(current, "accept($slotId)", "slot not in effective plan")
        if (slotState.capture != SlotCaptureState.Captured) {
            return rejected(
                current, "accept($slotId)",
                "only a Captured slot can be Accepted (was ${slotState.capture})",
            )
        }
        val updated = current.copy(slots = current.slots.updated(slotId, slotState.copy(capture = SlotCaptureState.Accepted)))
        return if (allRequiredAccepted(updated)) {
            transitioned(toReady(updated))
        } else {
            transitioned(updated)
        }
    }

    /**
     * Applies an upload response's pins: effective_plan and
     * intake_classification_blocked. A differing effective plan is the slab
     * auto-switch obligation (wo20260822H): adopt it and remap carried-over
     * slot states by id. intake_classification_blocked routes to
     * BlockedPendingFormatConfirmation regardless of anything else.
     */
    fun onUploadOutcome(outcome: UploadOutcome): TransitionResult {
        val current = _state.value
        if (current !is ScanSessionState.Capturing) {
            return rejected(
                current, "onUploadOutcome",
                "upload outcomes apply only while Capturing",
            )
        }
        if (outcome.intakeClassificationBlocked) {
            return transitioned(
                ScanSessionState.BlockedPendingFormatConfirmation(
                    declaredPlan = current.declaredPlan,
                    effectivePlan = outcome.effectivePlan ?: current.effectivePlan,
                    slots = current.slots,
                    pendingViewId = outcome.pendingViewId,
                ),
            )
        }
        if (outcome.effectivePlan == null || outcome.effectivePlan.name == current.effectivePlan.name) {
            return transitioned(current)
        }
        val switched = ScanSessionState.Capturing(
            declaredPlan = current.declaredPlan,
            effectivePlan = outcome.effectivePlan,
            slots = remapSlots(current.slots, outcome.effectivePlan),
        )
        return if (allRequiredAccepted(switched)) {
            transitioned(toReady(switched))
        } else {
            transitioned(switched)
        }
    }

    // ------------------------------------------------------------------
    // BlockedPendingFormatConfirmation resolution
    // ------------------------------------------------------------------

    /**
     * Resolves the blocked intake classification. [asSlab] true means the user
     * confirmed the book is a slab; [slabPlan] must then be the plan named by
     * the declared plan's slab_switches_to (or the server-provided plan).
     * False means raw was confirmed and capture resumes under the current plan.
     * Carried-over slot states survive where slot ids match.
     */
    fun confirmFormat(asSlab: Boolean, slabPlan: SlotPlan? = null): TransitionResult {
        val current = _state.value
        if (current !is ScanSessionState.BlockedPendingFormatConfirmation) {
            return rejected(current, "confirmFormat", "no format confirmation is pending")
        }
        if (asSlab && slabPlan == null) {
            return rejected(current, "confirmFormat", "confirming slab requires the slab plan")
        }
        // WO-E finding 2: the slab target is validated against what the
        // declared plan actually serves, not just null-checked. It must be an
        // exact name match on slab_switches_to and must not be deprecated.
        if (asSlab) {
            val declaredTarget = current.declaredPlan.slabSwitchesTo
            when {
                declaredTarget == null -> return rejected(
                    current, "confirmFormat",
                    "declared plan ${current.declaredPlan.name} declares no slab_switches_to",
                )
                slabPlan!!.name != declaredTarget -> return rejected(
                    current, "confirmFormat",
                    "slab plan ${slabPlan.name} does not match slab_switches_to $declaredTarget",
                )
                slabPlan.deprecated -> return rejected(
                    current, "confirmFormat",
                    "slab plan ${slabPlan.name} is deprecated",
                )
            }
        }
        val targetPlan = if (asSlab) slabPlan!! else current.effectivePlan
        val resumed = ScanSessionState.Capturing(
            declaredPlan = current.declaredPlan,
            effectivePlan = targetPlan,
            slots = remapSlots(current.slots, targetPlan),
        )
        return if (allRequiredAccepted(resumed)) {
            transitioned(toReady(resumed))
        } else {
            transitioned(resumed)
        }
    }

    // ------------------------------------------------------------------
    // ReadyToSubmit exit
    // ------------------------------------------------------------------

    /** Consumes the session on submit. The only legal move out of ReadyToSubmit. */
    fun submit(): TransitionResult {
        val current = _state.value
        if (current !is ScanSessionState.ReadyToSubmit) {
            return rejected(current, "submit", "session is not ReadyToSubmit")
        }
        return transitioned(ScanSessionState.Idle)
    }

    /** Abandons any session from any state back to Idle. Always legal. */
    fun reset() {
        _state.value = ScanSessionState.Idle
    }

    // ------------------------------------------------------------------
    // Reads for the capture UI
    // ------------------------------------------------------------------

    /** Guide strings per slot for the future capture UI. Null when unknown. */
    fun guideFor(slotId: String): SlotGuide? =
        _state.value.slotsOrEmpty[slotId]?.slot?.guide

    /** Ordered slots of the effective plan, for tab strips and checklists. */
    fun orderedSlots(): List<SlotState> =
        _state.value.slotsOrEmpty.values.sortedBy { it.slot.order }

    // ------------------------------------------------------------------
    // Internals
    // ------------------------------------------------------------------

    private fun transitioned(newState: ScanSessionState): TransitionResult {
        _state.value = newState
        return TransitionResult.Transitioned(newState)
    }

    private fun rejected(from: ScanSessionState, command: String, reason: String) =
        TransitionResult.Rejected(from, command, reason)

    private fun emptySlots(plan: SlotPlan): Map<String, SlotState> =
        plan.slots.associate { it.id to SlotState(it, SlotCaptureState.Empty) }

    // Carry over capture states whose slot ids exist in the new plan; new ids
    // start Empty. This is the plan-switch remap, not a mutation of the plan.
    private fun remapSlots(
        old: Map<String, SlotState>,
        newPlan: SlotPlan,
    ): Map<String, SlotState> = newPlan.slots.associate { slot ->
        val carried = old[slot.id]
        slot.id to (carried?.copy(slot = slot) ?: SlotState(slot, SlotCaptureState.Empty))
    }

    private fun allRequiredAccepted(state: ScanSessionState.Capturing): Boolean =
        state.effectivePlan.slots
            .filter { it.requiredForFinalization }
            .all { state.slots[it.id]?.capture == SlotCaptureState.Accepted }

    private fun toReady(state: ScanSessionState.Capturing): ScanSessionState.ReadyToSubmit =
        ScanSessionState.ReadyToSubmit(state.declaredPlan, state.effectivePlan, state.slots)

    private fun <K, V> Map<K, V>.updated(key: K, value: V): Map<K, V> =
        this.toMutableMap().apply { put(key, value) }
}
