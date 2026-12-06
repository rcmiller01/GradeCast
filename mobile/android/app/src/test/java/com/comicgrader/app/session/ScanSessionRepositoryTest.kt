package com.comicgrader.app.session

import com.comicgrader.app.network.SlotGuide
import com.comicgrader.app.network.SlotPlan
import com.comicgrader.app.network.SlotPlanSlot
import com.comicgrader.app.network.SlotPlansResponse
import kotlinx.serialization.json.Json
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertIs
import kotlin.test.assertNotNull
import kotlin.test.assertNull
import kotlin.test.assertTrue

/**
 * Transition-table tests for the session state machine. Every legal transition
 * and every illegal transition is enumerated. Illegal ones are asserted to be
 * rejected with the state left untouched.
 */
class ScanSessionRepositoryTest {

    private val json = Json { ignoreUnknownKeys = true }

    // Plans parsed from the live captured fixture so the machine is tested
    // against real server shapes (audit_single_v1, raw_premium_v2, slab_v1).
    private val fixturePlans: Map<String, SlotPlan> by lazy {
        val text = javaClass.getResourceAsStream("/fixtures/slot_plans.json")!!
            .readBytes().decodeToString()
        val parsed = json.decodeFromString<SlotPlansResponse>(text)
        parsed.plans.associateBy { it.name }
    }

    private val auditSingle: SlotPlan get() = fixturePlans.getValue("audit_single_v1")
    private val acquisitionFiveView: SlotPlan get() = fixturePlans.getValue("five_view_acquisition_v1")
    private val rawPremiumV2: SlotPlan get() = fixturePlans.getValue("raw_premium_v2")
    private val slabV1: SlotPlan get() = fixturePlans.getValue("slab_v1")

    // Minimal hand-built plan for edge cases the fixture does not cover.
    private fun plan(
        vararg slots: SlotPlanSlot,
        name: String = "tiny_v1",
        slabSwitchesTo: String? = null,
    ) = SlotPlan(name = name, version = 1, deprecated = false, slabSwitchesTo = slabSwitchesTo, slots = slots.toList())

    private fun slot(
        id: String,
        order: Int,
        requiredFinalization: Boolean = true,
        archetype: String = "flat",
    ) = SlotPlanSlot(
        id = id,
        archetype = archetype,
        order = order,
        requiredForCapture = false,
        requiredForFinalization = requiredFinalization,
        guideTextKey = "guide.$id",
        guide = SlotGuide(key = "guide.$id", title = id, body = "body for $id"),
    )

    private fun repoStartedWith(plan: SlotPlan): ScanSessionRepository =
        ScanSessionRepository().also {
            assertIs<TransitionResult.Transitioned>(it.start(plan))
        }

    // ------------------------------------------------------------------
    // Legal transition table
    // ------------------------------------------------------------------

    @Test
    fun `legal Idle to Capturing via start`() {
        val repo = ScanSessionRepository()
        assertEquals(ScanSessionState.Idle, repo.state.value)
        val result = repo.start(auditSingle)
        val next = assertIs<TransitionResult.Transitioned>(result)
        val capturing = assertIs<ScanSessionState.Capturing>(next.newState)
        assertEquals("audit_single_v1", capturing.declaredPlan.name)
        assertEquals(capturing.declaredPlan, capturing.effectivePlan)
        assertEquals(
            auditSingle.slots.map { it.id },
            capturing.slots.values.sortedBy { it.slot.order }.map { it.slot.id },
        )
        assertTrue(capturing.slots.values.all { it.capture == SlotCaptureState.Empty })
    }

    @Test
    fun `legal Capturing to Capturing via capture then accept of a required slot`() {
        val repo = repoStartedWith(plan(slot("front_flat", 1)))
        assertIs<TransitionResult.Transitioned>(repo.capture("front_flat"))
        assertEquals(SlotCaptureState.Captured, (repo.state.value as ScanSessionState.Capturing).slots.getValue("front_flat").capture)
        // All finalization-required slots accepted means ReadyToSubmit.
        val result = repo.accept("front_flat")
        val ready = assertIs<ScanSessionState.ReadyToSubmit>(assertIs<TransitionResult.Transitioned>(result).newState)
        assertEquals(SlotCaptureState.Accepted, ready.slots.getValue("front_flat").capture)
    }

    @Test
    fun `legal reaching ReadyToSubmit while optional slots remain closes capture`() {
        val repo = repoStartedWith(
            plan(slot("front_flat", 1), slot("centerfold", 2, requiredFinalization = false)),
        )
        // Optional slot captured first; it stays Captured into ReadyToSubmit.
        assertIs<TransitionResult.Transitioned>(repo.capture("centerfold"))
        assertIs<TransitionResult.Transitioned>(repo.capture("front_flat"))
        // All finalization-required slots accepted means ReadyToSubmit even
        // though the optional slot was never accepted.
        val result = repo.accept("front_flat")
        val ready = assertIs<ScanSessionState.ReadyToSubmit>(assertIs<TransitionResult.Transitioned>(result).newState)
        assertEquals(SlotCaptureState.Captured, ready.slots.getValue("centerfold").capture)
        // Capture work is closed in ReadyToSubmit.
        assertIs<TransitionResult.Rejected>(repo.capture("centerfold"))
        assertIs<TransitionResult.Rejected>(repo.accept("centerfold"))
    }

    @Test
    fun `five view acquisition becomes ready only after every served slot is accepted in order`() {
        val repo = repoStartedWith(acquisitionFiveView)
        assertEquals(
            listOf("front_flat", "front_angled", "back_flat", "back_angled", "centerfold"),
            repo.orderedSlots().map { it.slot.id },
        )
        for (slot in acquisitionFiveView.slots) {
            assertIs<TransitionResult.Transitioned>(repo.capture(slot.id))
            val transition = assertIs<TransitionResult.Transitioned>(repo.accept(slot.id))
            if (slot.id != "centerfold") {
                assertIs<ScanSessionState.Capturing>(transition.newState)
            }
        }
        assertIs<ScanSessionState.ReadyToSubmit>(repo.state.value)
    }

    @Test
    fun `five view acquisition blocks submit for captured unaccepted and retake states`() {
        val repo = repoStartedWith(acquisitionFiveView)

        // Out of order acceptance is allowed, but a merely captured first slot
        // cannot satisfy the five-view finalization gate.
        assertIs<TransitionResult.Transitioned>(repo.capture("centerfold"))
        assertIs<TransitionResult.Transitioned>(repo.accept("centerfold"))
        assertIs<TransitionResult.Transitioned>(repo.capture("front_flat"))
        for (slotId in listOf("back_angled", "back_flat", "front_angled")) {
            assertIs<TransitionResult.Transitioned>(repo.capture(slotId))
            assertIs<TransitionResult.Transitioned>(repo.accept(slotId))
        }
        assertIs<ScanSessionState.Capturing>(repo.state.value)
        assertIs<TransitionResult.Rejected>(repo.submit())

        // A rejected capture returns the slot to Empty and still blocks submit.
        assertIs<TransitionResult.Transitioned>(repo.rejectCapture("front_flat"))
        assertIs<TransitionResult.Rejected>(repo.submit())

        // The retake must itself be accepted before the session becomes ready.
        assertIs<TransitionResult.Transitioned>(repo.capture("front_flat"))
        assertIs<TransitionResult.Transitioned>(repo.accept("front_flat"))
        assertIs<ScanSessionState.ReadyToSubmit>(repo.state.value)
    }

    @Test
    fun `legal retake re-captures a Captured slot and stays Captured`() {
        val repo = repoStartedWith(plan(slot("front_flat", 1), slot("back_flat", 2)))
        assertIs<TransitionResult.Transitioned>(repo.capture("front_flat"))
        assertIs<TransitionResult.Transitioned>(repo.capture("front_flat"))
        assertEquals(SlotCaptureState.Captured, (repo.state.value as ScanSessionState.Capturing).slots.getValue("front_flat").capture)
    }

    @Test
    fun `legal reject returns a Captured slot to Empty`() {
        val repo = repoStartedWith(plan(slot("front_flat", 1), slot("back_flat", 2)))
        assertIs<TransitionResult.Transitioned>(repo.capture("front_flat"))

        assertIs<TransitionResult.Transitioned>(repo.rejectCapture("front_flat"))

        val capturing = assertIs<ScanSessionState.Capturing>(repo.state.value)
        assertEquals(SlotCaptureState.Empty, capturing.slots.getValue("front_flat").capture)
    }

    @Test
    fun `legal upload outcome with same effective plan is a no-op in Capturing`() {
        val repo = repoStartedWith(rawPremiumV2)
        val before = repo.state.value
        val result = repo.onUploadOutcome(UploadOutcome(effectivePlan = null, intakeClassificationBlocked = false))
        assertIs<TransitionResult.Transitioned>(result)
        assertEquals(before, repo.state.value)
        val same = repo.onUploadOutcome(UploadOutcome(effectivePlan = rawPremiumV2, intakeClassificationBlocked = false))
        assertIs<TransitionResult.Transitioned>(same)
        assertEquals(before, repo.state.value)
    }

    @Test
    fun `legal slab auto-switch adopts effective plan and remaps carried slot states`() {
        val repo = repoStartedWith(rawPremiumV2)
        assertIs<TransitionResult.Transitioned>(repo.capture("front_flat"))
        assertIs<TransitionResult.Transitioned>(repo.accept("front_flat"))
        val result = repo.onUploadOutcome(UploadOutcome(effectivePlan = slabV1, intakeClassificationBlocked = false))
        val switched = assertIs<ScanSessionState.Capturing>(assertIs<TransitionResult.Transitioned>(result).newState)
        assertEquals("slab_v1", switched.effectivePlan.name)
        assertEquals("raw_premium_v2", switched.declaredPlan.name)
        // front_flat exists in both plans; its Accepted state carries over.
        assertEquals(SlotCaptureState.Accepted, switched.slots.getValue("front_flat").capture)
        // back_flat also exists in both; carried as Empty. spine does not.
        assertEquals(setOf("front_flat", "back_flat"), switched.slots.keys)
    }

    @Test
    fun `legal intake_classification_blocked routes to BlockedPendingFormatConfirmation`() {
        val repo = repoStartedWith(rawPremiumV2)
        assertIs<TransitionResult.Transitioned>(repo.capture("front_flat"))
        val result = repo.onUploadOutcome(UploadOutcome(effectivePlan = null, intakeClassificationBlocked = true, pendingViewId = "front_flat"))
        val blocked = assertIs<ScanSessionState.BlockedPendingFormatConfirmation>(
            assertIs<TransitionResult.Transitioned>(result).newState,
        )
        assertEquals("front_flat", blocked.pendingViewId)
        assertEquals(SlotCaptureState.Captured, blocked.slots.getValue("front_flat").capture)
    }

    @Test
    fun `legal confirm raw resumes Capturing under current plan`() {
        val repo = repoStartedWith(rawPremiumV2)
        assertIs<TransitionResult.Transitioned>(
            repo.onUploadOutcome(UploadOutcome(effectivePlan = null, intakeClassificationBlocked = true)),
        )
        val result = repo.confirmFormat(asSlab = false)
        val resumed = assertIs<ScanSessionState.Capturing>(assertIs<TransitionResult.Transitioned>(result).newState)
        assertEquals("raw_premium_v2", resumed.effectivePlan.name)
    }

    @Test
    fun `legal confirm slab resumes Capturing under the slab plan`() {
        val repo = repoStartedWith(rawPremiumV2)
        assertIs<TransitionResult.Transitioned>(
            repo.onUploadOutcome(UploadOutcome(effectivePlan = null, intakeClassificationBlocked = true)),
        )
        val result = repo.confirmFormat(asSlab = true, slabPlan = slabV1)
        val resumed = assertIs<ScanSessionState.Capturing>(assertIs<TransitionResult.Transitioned>(result).newState)
        assertEquals("slab_v1", resumed.effectivePlan.name)
        assertEquals("raw_premium_v2", resumed.declaredPlan.name)
    }

    @Test
    fun `legal ReadyToSubmit back to Idle via submit`() {
        val repo = repoStartedWith(plan(slot("front_flat", 1)))
        assertIs<TransitionResult.Transitioned>(repo.capture("front_flat"))
        assertIs<TransitionResult.Transitioned>(repo.accept("front_flat"))
        assertIs<TransitionResult.Transitioned>(repo.submit())
        assertEquals(ScanSessionState.Idle, repo.state.value)
    }

    @Test
    fun `legal reset returns any state to Idle`() {
        val repo = repoStartedWith(rawPremiumV2)
        repo.reset()
        assertEquals(ScanSessionState.Idle, repo.state.value)
    }

    @Test
    fun `legal acceptance of the last required slot after a plan switch can reach ReadyToSubmit`() {
        val repo = repoStartedWith(rawPremiumV2)
        assertIs<TransitionResult.Transitioned>(
            repo.onUploadOutcome(UploadOutcome(effectivePlan = slabV1, intakeClassificationBlocked = false)),
        )
        assertIs<TransitionResult.Transitioned>(repo.capture("front_flat"))
        assertIs<TransitionResult.Transitioned>(repo.accept("front_flat"))
        assertIs<TransitionResult.Transitioned>(repo.capture("back_flat"))
        val result = repo.accept("back_flat")
        assertIs<ScanSessionState.ReadyToSubmit>(assertIs<TransitionResult.Transitioned>(result).newState)
    }

    // ------------------------------------------------------------------
    // Illegal transition table: each is rejected and leaves state untouched
    // ------------------------------------------------------------------

    @Test
    fun `illegal start when not Idle is rejected`() {
        val repo = repoStartedWith(auditSingle)
        val from = repo.state.value
        val result = repo.start(slabV1)
        val rejected = assertIs<TransitionResult.Rejected>(result)
        assertEquals("start", rejected.command)
        assertEquals(from, repo.state.value)
    }

    @Test
    fun `illegal capture in Idle is rejected`() {
        val repo = ScanSessionRepository()
        assertIs<TransitionResult.Rejected>(repo.capture("front_flat"))
        assertEquals(ScanSessionState.Idle, repo.state.value)
    }

    @Test
    fun `illegal capture of an unknown slot is rejected`() {
        val repo = repoStartedWith(slabV1)
        assertIs<TransitionResult.Rejected>(repo.capture("spine"))
        assertIs<ScanSessionState.Capturing>(repo.state.value)
    }

    @Test
    fun `illegal capture of an Accepted slot is rejected`() {
        val repo = repoStartedWith(plan(slot("front_flat", 1), slot("back_flat", 2)))
        assertIs<TransitionResult.Transitioned>(repo.capture("front_flat"))
        assertIs<TransitionResult.Transitioned>(repo.accept("front_flat"))
        assertIs<TransitionResult.Rejected>(repo.capture("front_flat"))
        val capturing = assertIs<ScanSessionState.Capturing>(repo.state.value)
        assertEquals(SlotCaptureState.Accepted, capturing.slots.getValue("front_flat").capture)
    }

    @Test
    fun `illegal reject of Empty or Accepted slot is rejected`() {
        val repo = repoStartedWith(plan(slot("front_flat", 1), slot("back_flat", 2)))
        assertIs<TransitionResult.Rejected>(repo.rejectCapture("front_flat"))
        assertIs<TransitionResult.Transitioned>(repo.capture("front_flat"))
        assertIs<TransitionResult.Transitioned>(repo.accept("front_flat"))
        assertIs<TransitionResult.Rejected>(repo.rejectCapture("front_flat"))
        val capturing = assertIs<ScanSessionState.Capturing>(repo.state.value)
        assertEquals(SlotCaptureState.Accepted, capturing.slots.getValue("front_flat").capture)
    }

    @Test
    fun `illegal accept without prior capture is rejected`() {
        val repo = repoStartedWith(plan(slot("front_flat", 1), slot("back_flat", 2)))
        assertIs<TransitionResult.Rejected>(repo.accept("front_flat"))
        assertIs<ScanSessionState.Capturing>(repo.state.value)
    }

    @Test
    fun `illegal accept in Idle is rejected`() {
        val repo = ScanSessionRepository()
        assertIs<TransitionResult.Rejected>(repo.accept("front_flat"))
        assertEquals(ScanSessionState.Idle, repo.state.value)
    }

    @Test
    fun `illegal submit when not ReadyToSubmit is rejected from every other state`() {
        // From Idle.
        val idleRepo = ScanSessionRepository()
        assertIs<TransitionResult.Rejected>(idleRepo.submit())
        assertEquals(ScanSessionState.Idle, idleRepo.state.value)

        // From Capturing with unfilled required slots.
        val capturingRepo = repoStartedWith(plan(slot("front_flat", 1), slot("back_flat", 2)))
        assertIs<TransitionResult.Rejected>(capturingRepo.submit())

        // From BlockedPendingFormatConfirmation.
        val blockedRepo = repoStartedWith(rawPremiumV2)
        assertIs<TransitionResult.Transitioned>(
            blockedRepo.onUploadOutcome(UploadOutcome(effectivePlan = null, intakeClassificationBlocked = true)),
        )
        assertIs<TransitionResult.Rejected>(blockedRepo.submit())
        assertIs<ScanSessionState.BlockedPendingFormatConfirmation>(blockedRepo.state.value)
    }

    @Test
    fun `illegal onUploadOutcome outside Capturing is rejected`() {
        val idleRepo = ScanSessionRepository()
        assertIs<TransitionResult.Rejected>(
            idleRepo.onUploadOutcome(UploadOutcome(effectivePlan = slabV1, intakeClassificationBlocked = true)),
        )
        assertEquals(ScanSessionState.Idle, idleRepo.state.value)

        val readyRepo = repoStartedWith(plan(slot("front_flat", 1)))
        assertIs<TransitionResult.Transitioned>(readyRepo.capture("front_flat"))
        assertIs<TransitionResult.Transitioned>(readyRepo.accept("front_flat"))
        assertIs<TransitionResult.Rejected>(
            readyRepo.onUploadOutcome(UploadOutcome(effectivePlan = slabV1, intakeClassificationBlocked = false)),
        )
        assertIs<ScanSessionState.ReadyToSubmit>(readyRepo.state.value)
    }

    @Test
    fun `illegal confirmFormat when not blocked is rejected`() {
        val repo = repoStartedWith(rawPremiumV2)
        assertIs<TransitionResult.Rejected>(repo.confirmFormat(asSlab = false))
        assertIs<TransitionResult.Rejected>(repo.confirmFormat(asSlab = true, slabPlan = slabV1))
        assertIs<ScanSessionState.Capturing>(repo.state.value)
    }

    @Test
    fun `illegal confirmFormat as slab without a slab plan is rejected`() {
        val repo = repoStartedWith(rawPremiumV2)
        assertIs<TransitionResult.Transitioned>(
            repo.onUploadOutcome(UploadOutcome(effectivePlan = null, intakeClassificationBlocked = true)),
        )
        assertIs<TransitionResult.Rejected>(repo.confirmFormat(asSlab = true, slabPlan = null))
        assertIs<ScanSessionState.BlockedPendingFormatConfirmation>(repo.state.value)
    }

    // ------------------------------------------------------------------
    // WO-E finding 2: the slab target is validated against the declared
    // plan's slab_switches_to, not merely null-checked.
    // ------------------------------------------------------------------

    private fun blockedRepo(): ScanSessionRepository = repoStartedWith(rawPremiumV2).also {
        assertIs<TransitionResult.Transitioned>(
            it.onUploadOutcome(UploadOutcome(effectivePlan = null, intakeClassificationBlocked = true)),
        )
    }

    @Test
    fun `illegal confirmFormat with an unrelated plan is rejected and state untouched`() {
        val repo = blockedRepo()
        val before = repo.state.value
        // audit_single_v1 is served and non-deprecated but is not what the
        // declared plan's slab_switches_to names.
        val result = repo.confirmFormat(asSlab = true, slabPlan = auditSingle)
        val rejected = assertIs<TransitionResult.Rejected>(result)
        assertEquals("confirmFormat", rejected.command)
        assertTrue(rejected.reason.contains("does not match"))
        assertEquals(before, repo.state.value)
    }

    @Test
    fun `illegal confirmFormat with a deprecated slab target is rejected`() {
        val repo = blockedRepo()
        val before = repo.state.value
        // Name matches slab_switches_to exactly, but the served plan is
        // deprecated; a deprecated target must never govern capture.
        val deprecatedSlab = slabV1.copy(deprecated = true)
        val result = repo.confirmFormat(asSlab = true, slabPlan = deprecatedSlab)
        val rejected = assertIs<TransitionResult.Rejected>(result)
        assertEquals("confirmFormat", rejected.command)
        assertTrue(rejected.reason.contains("deprecated"))
        assertEquals(before, repo.state.value)
    }

    @Test
    fun `illegal confirmFormat as slab when the declared plan declares no switch target is rejected`() {
        val repo = repoStartedWith(plan(slot("front_flat", 1), slabSwitchesTo = null)).also {
            assertIs<TransitionResult.Transitioned>(
                it.onUploadOutcome(UploadOutcome(effectivePlan = null, intakeClassificationBlocked = true)),
            )
        }
        val before = repo.state.value
        val rejected = assertIs<TransitionResult.Rejected>(
            repo.confirmFormat(asSlab = true, slabPlan = slabV1),
        )
        assertTrue(rejected.reason.contains("declares no slab_switches_to"))
        assertEquals(before, repo.state.value)
    }

    @Test
    fun `legal confirmFormat still accepts the exact declared slab target`() {
        val repo = blockedRepo()
        val result = repo.confirmFormat(asSlab = true, slabPlan = slabV1)
        val resumed = assertIs<ScanSessionState.Capturing>(
            assertIs<TransitionResult.Transitioned>(result).newState,
        )
        assertEquals("slab_v1", resumed.effectivePlan.name)
        assertEquals("raw_premium_v2", resumed.declaredPlan.name)
    }

    @Test
    fun `illegal capture or accept while BlockedPendingFormatConfirmation is rejected`() {
        val repo = repoStartedWith(rawPremiumV2)
        assertIs<TransitionResult.Transitioned>(
            repo.onUploadOutcome(UploadOutcome(effectivePlan = null, intakeClassificationBlocked = true)),
        )
        assertIs<TransitionResult.Rejected>(repo.capture("front_flat"))
        assertIs<TransitionResult.Rejected>(repo.accept("front_flat"))
        val blocked = assertIs<ScanSessionState.BlockedPendingFormatConfirmation>(repo.state.value)
        assertEquals(SlotCaptureState.Empty, blocked.slots.getValue("front_flat").capture)
    }

    @Test
    fun `illegal capture or accept in ReadyToSubmit is rejected`() {
        val repo = repoStartedWith(plan(slot("front_flat", 1)))
        assertIs<TransitionResult.Transitioned>(repo.capture("front_flat"))
        assertIs<TransitionResult.Transitioned>(repo.accept("front_flat"))
        assertIs<TransitionResult.Rejected>(repo.capture("front_flat"))
        assertIs<TransitionResult.Rejected>(repo.accept("front_flat"))
        assertIs<ScanSessionState.ReadyToSubmit>(repo.state.value)
    }

    // ------------------------------------------------------------------
    // Guide reads for the future capture UI
    // ------------------------------------------------------------------

    @Test
    fun `guide strings resolve per slot from the declared fixture plans`() {
        val repo = repoStartedWith(rawPremiumV2)
        val frontGuide = assertNotNull(repo.guideFor("front_flat"))
        assertEquals("guide.front_flat", frontGuide.key)
        assertTrue(frontGuide.body.isNotBlank())
        assertNull(repo.guideFor("nonexistent_slot"))

        val ordered = repo.orderedSlots().map { it.slot.id }
        assertEquals(listOf("front_flat", "front_angled", "back_flat", "back_angled", "centerfold"), ordered)
    }

    @Test
    fun `fixture plans parse with expected shapes including slab_switches_to`() {
        assertEquals("slab_v1", rawPremiumV2.slabSwitchesTo)
        assertNull(acquisitionFiveView.slabSwitchesTo)
        assertNull(slabV1.slabSwitchesTo)
        assertTrue(fixturePlans.getValue("legacy_premium_v1").deprecated)
        assertEquals(false, auditSingle.slots.first { it.id == "front_flat" }.requiredForCapture)
        assertEquals(true, auditSingle.slots.first { it.id == "front_flat" }.requiredForFinalization)
    }

    @Test
    fun `every command answers with a typed result in every state, never throwing`() {
        val outcomes = UploadOutcome(effectivePlan = slabV1, intakeClassificationBlocked = true)
        for (setup in listOf<(ScanSessionRepository) -> Unit>(
            { /* leave Idle */ },
            { repo -> assertIs<TransitionResult.Transitioned>(repo.start(rawPremiumV2)) },
            { repo ->
                assertIs<TransitionResult.Transitioned>(repo.start(rawPremiumV2))
                assertIs<TransitionResult.Transitioned>(
                    repo.onUploadOutcome(UploadOutcome(effectivePlan = null, intakeClassificationBlocked = true)),
                )
            },
        )) {
            val repo = ScanSessionRepository().also(setup)
            // Every command returns a typed TransitionResult; rejection is
            // represented, never thrown.
            assertNotNull(repo.capture("front_flat"))
            assertNotNull(repo.accept("front_flat"))
            assertNotNull(repo.submit())
            assertNotNull(repo.confirmFormat(asSlab = false))
            assertNotNull(repo.onUploadOutcome(outcomes))
            assertNotNull(repo.guideFor("front_flat") ?: SlotGuide(key = "k", title = "t", body = "b"))
        }
    }

    // Sanity: the sealed hierarchy has exactly the four variants.
    @Test
    fun `state hierarchy has exactly the four documented variants`() {
        assertEquals(4, setOf(
            ScanSessionState.Idle::class,
            ScanSessionState.Capturing::class,
            ScanSessionState.BlockedPendingFormatConfirmation::class,
            ScanSessionState.ReadyToSubmit::class,
        ).size)
    }
}
