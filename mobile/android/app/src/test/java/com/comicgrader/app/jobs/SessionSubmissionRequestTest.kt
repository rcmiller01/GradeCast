package com.comicgrader.app.jobs

// WO-G P1-1 tests: the submission request is built ONLY from ReadyToSubmit
// session truth. Non-ready sessions yield null (submission unavailable), and
// ready sessions declare the EFFECTIVE plan plus exactly the session's
// accepted slots, never raw captured-file keys.

import com.comicgrader.app.network.SlotGuide
import com.comicgrader.app.network.SlotPlan
import com.comicgrader.app.network.SlotPlanSlot
import com.comicgrader.app.session.ScanSessionRepository
import com.comicgrader.app.session.ScanSessionState
import com.comicgrader.app.session.SlotCaptureState
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class SessionSubmissionRequestTest {

    private fun slot(id: String, order: Int, requiredForFinalization: Boolean = true) =
        SlotPlanSlot(
            id = id,
            archetype = "flat",
            order = order,
            requiredForCapture = requiredForFinalization,
            requiredForFinalization = requiredForFinalization,
            guideTextKey = null,
            guide = SlotGuide(title = id, body = "guide $id"),
        )

    private fun plan(name: String, vararg slots: SlotPlanSlot) =
        SlotPlan(name = name, version = 1, deprecated = false, slabSwitchesTo = null, slots = slots.toList())

    private fun acceptedSession(): ScanSessionState {
        val repository = ScanSessionRepository()
        // Fixture session: raw_premium_v1 declared, slab_v1 effective after a
        // server plan switch; both slab slots captured then accepted.
        repository.start(
            plan("raw_premium_v1", slot("front_flat", 1), slot("back_flat", 2)),
        )
        repository.onUploadOutcome(
            com.comicgrader.app.session.UploadOutcome(
                effectivePlan = plan("slab_v1", slot("front_flat", 1), slot("back_flat", 2)),
                intakeClassificationBlocked = false,
            ),
        )
        listOf("front_flat", "back_flat").forEach { id ->
            repository.capture(id)
            repository.accept(id)
        }
        return repository.state.value
    }

    @Test
    fun readySessionYieldsEffectivePlanAndAcceptedSlots() = runTest {
        val snapshot = sessionSubmissionSnapshot(
            state = acceptedSession(),
            comicId = "comic-9",
            filesBySlot = mapOf(
                "front_flat" to "/f/front.jpg",
                "back_flat" to "/f/back.jpg",
                // A stray file key that was never an ACCEPTED slot must not
                // leak into the request.
                "centerfold" to "/f/stray.jpg",
            ),
        )!!
        assertEquals("slab_v1", snapshot.slotPlan)
        assertEquals(listOf("front_flat", "back_flat"), snapshot.acceptedSlotIds)
        assertEquals(
            mapOf("front_flat" to "/f/front.jpg", "back_flat" to "/f/back.jpg"),
            snapshot.filesBySlot,
        )
        val request = snapshot.toCoordinatorRequest()
        assertEquals("comic-9", request.comicId)
        assertEquals("slab_v1", request.slotPlan)
        assertEquals(listOf("front_flat", "back_flat"), request.acceptedSlotIds)
    }

    @Test
    fun nonReadySessionsAreRejected() = runTest {
        val repository = ScanSessionRepository()
        val plan = plan("slab_v1", slot("front_flat", 1))
        assertNull(
            sessionSubmissionSnapshot(ScanSessionState.Idle, "c", emptyMap()),
        )
        // Capturing with a captured-but-not-accepted slot: not submittable.
        repository.start(plan)
        repository.capture("front_flat")
        assertNull(sessionSubmissionSnapshot(repository.state.value, "c", emptyMap()))
        // Blocked pending format confirmation: not submittable.
        repository.reset()
        repository.start(plan)
        repository.capture("front_flat")
        repository.onUploadOutcome(
            com.comicgrader.app.session.UploadOutcome(null, true, "view-1"),
        )
        assertNull(sessionSubmissionSnapshot(repository.state.value, "c", emptyMap()))
    }

    @Test
    fun blankComicIdAndEmptyAcceptanceAreRejected() = runTest {
        assertNull(
            sessionSubmissionSnapshot(acceptedSession(), " ", emptyMap()),
        )
    }

    @Test
    fun everyAcceptedSlotRequiresANonblankBoundPath() = runTest {
        val state = acceptedSession()
        assertNull(
            sessionSubmissionSnapshot(
                state,
                "comic-9",
                mapOf("front_flat" to "/f/front.jpg", "back_flat" to " "),
            ),
        )
        assertNull(
            sessionSubmissionSnapshot(
                state,
                "comic-9",
                mapOf("front_flat" to "/f/front.jpg"),
            ),
        )
    }

    @Test
    fun slotCaptureStatesDriveAcceptanceNotFileKeys() = runTest {
        val repository = ScanSessionRepository()
        val twoRequired = plan("slab_v1", slot("front_flat", 1), slot("back_flat", 2))
        repository.start(twoRequired)
        // Only front accepted; back merely captured. Session stays Capturing.
        repository.capture("front_flat")
        repository.accept("front_flat")
        repository.capture("back_flat")
        assertNull(
            sessionSubmissionSnapshot(repository.state.value, "c", mapOf("front_flat" to "/f")),
        )
        org.junit.Assert.assertEquals(SlotCaptureState.Captured, repository.state.value.slotsOrEmpty["back_flat"]?.capture)
    }
}
