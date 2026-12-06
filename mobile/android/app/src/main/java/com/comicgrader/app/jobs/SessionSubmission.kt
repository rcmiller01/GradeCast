package com.comicgrader.app.jobs

// WO-G P1-1: builds the submission request ONLY from session truth. The
// accepted slots and the slot plan come from the session state machine's
// ReadyToSubmit state, never from raw captured-file keys, so the backend
// applies exactly the plan the capture session ran (including any slab
// auto-switch) instead of undeclared legacy front/back requiredness.

/**
 * A ReadyToSubmit snapshot carrying everything a submission needs.
 */
data class SessionSubmissionSnapshot(
    val comicId: String,
    val slotPlan: String,
    val acceptedSlotIds: List<String>,
    val filesBySlot: Map<String, String>,
    val recordName: String? = null,
)

/**
 * Extracts a [SessionSubmissionSnapshot] from a [com.comicgrader.app.session.ScanSessionState].
 * Returns null when the session is not ReadyToSubmit: submission is then
 * unavailable and callers must surface that state rather than submit garbage
 * derived from loose file maps.
 */
fun sessionSubmissionSnapshot(
    state: com.comicgrader.app.session.ScanSessionState?,
    comicId: String,
    filesBySlot: Map<String, String>,
    recordName: String? = null,
): SessionSubmissionSnapshot? {
    if (state !is com.comicgrader.app.session.ScanSessionState.ReadyToSubmit) return null
    if (comicId.isBlank()) return null
    val accepted = state.slots
        .filterValues { it.capture == com.comicgrader.app.session.SlotCaptureState.Accepted }
        .keys.toList()
    if (accepted.isEmpty()) return null
    // Every accepted slot must retain the exact nonblank path bound by the
    // capture session. A stray file key is harmless and is filtered below,
    // but a missing accepted binding must fail closed before enqueue.
    if (accepted.any { filesBySlot[it].isNullOrBlank() }) return null
    return SessionSubmissionSnapshot(
        recordName = recordName,
        comicId = comicId,
        // The EFFECTIVE plan governs after any slab switch; declared would
        // mis-declare requiredness on the wire.
        slotPlan = state.effectivePlan.name,
        acceptedSlotIds = accepted,
        filesBySlot = filesBySlot.filterKeys { it in accepted },
    )
}

/** Maps a snapshot to the coordinator request shape sent to the backend. */
fun SessionSubmissionSnapshot.toCoordinatorRequest(): ScanSubmissionCoordinator.Request =
    ScanSubmissionCoordinator.Request(
        recordName = recordName,
        comicId = comicId,
        slotPlan = slotPlan,
        acceptedSlotIds = acceptedSlotIds,
        filesBySlot = filesBySlot,
    )
