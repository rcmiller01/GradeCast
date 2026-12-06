package com.comicgrader.app.ui.progress

import com.comicgrader.app.jobs.ScanSubmissionCoordinator
import com.comicgrader.app.jobs.SubmissionObservation
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.setMain
import org.junit.After
import org.junit.Before
import org.junit.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertTrue

@OptIn(ExperimentalCoroutinesApi::class)
class SubmissionHandoffViewModelTest {
    private val dispatcher = StandardTestDispatcher()

    @Before
    fun setUp() {
        Dispatchers.setMain(dispatcher)
    }

    @After
    fun tearDown() {
        Dispatchers.resetMain()
    }

    @Test
    fun `terminal worker update replaces cached waiting state after observation window without resubmission`() = runTest(dispatcher) {
        val updates = kotlinx.coroutines.flow.MutableStateFlow<SubmissionObservation>(
            SubmissionObservation.Pending(SubmissionObservation.PendingReason.WorkActive),
        )
        var submits = 0
        val vm = SubmissionHandoffViewModel(
            submitBlock = { _, _ -> submits++; ScanSubmissionCoordinator.EnqueueResult.Queued("scan-late") },
            awaitSubmission = { updates.value },
            observeSubmission = { updates },
        )
        vm.submit(ScanSubmissionCoordinator.Request(comicId = "comic", acceptedSlotIds = listOf("front_flat")), { true }, {})
        runCurrent()
        advanceTimeBy(121_000)
        updates.value = SubmissionObservation.Failed("upload front_flat UnknownHostException; automatic attempts stopped")
        runCurrent()
        assertEquals(updates.value, vm.savedSubmissions.value["scan-late"]!!.outcome)
        assertEquals(SubmissionHandoffPhase.Failed, vm.uiState.value.phase)
        assertEquals(1, submits)
        assertFalse(vm.savedSubmissions.value["scan-late"]!!.checking)
        assertTrue(vm.uiState.value.canStartNext)
    }

    @Test
    fun `retained owner advances from secure through durable queue`() = runTest(dispatcher) {
        val milestones = mutableListOf<String>()
        val viewModel = SubmissionHandoffViewModel(
            submitBlock = { _, onFilesSecured ->
                milestones += "submit"
                onFilesSecured()
                ScanSubmissionCoordinator.EnqueueResult.Queued("scan-1")
            },
            awaitSubmission = {
                milestones += "observe:$it"
                SubmissionObservation.Accepted("job-1")
            },
        )
        val request = ScanSubmissionCoordinator.Request(
            comicId = "pending-ocr",
            slotPlan = "raw_premium_v2",
            acceptedSlotIds = listOf("front_flat", "back_flat"),
        )

        viewModel.submit(
            request = request,
            consumeSubmittedSession = {
                milestones += "consume"
                true
            },
            beginNewScan = { milestones += "next" },
        )

        assertTrue(viewModel.uiState.value.visible)
        assertEquals(SubmissionHandoffPhase.SecuringPhotos, viewModel.uiState.value.phase)
        advanceUntilIdle()

        assertEquals(
            listOf("submit", "consume", "next", "observe:scan-1"),
            milestones,
        )
        assertEquals(SubmissionHandoffPhase.AddedToQueue, viewModel.uiState.value.phase)
        assertTrue(viewModel.uiState.value.canStartNext)
        assertFalse(viewModel.uiState.value.submissionInFlight)
        assertEquals("scan-1", viewModel.uiState.value.activeRecordName)
    }

    @Test
    fun `next comic can submit while previous acceptance is pending`() = runTest(dispatcher) {
        val firstAcceptance = CompletableDeferred<SubmissionObservation>()
        val secondAcceptance = CompletableDeferred<SubmissionObservation>()
        val submitted = mutableListOf<String>()
        val viewModel = SubmissionHandoffViewModel(
            submitBlock = { _, onFilesSecured ->
                val record = "scan-${submitted.size + 1}"
                submitted += record
                onFilesSecured()
                ScanSubmissionCoordinator.EnqueueResult.Queued(record)
            },
            awaitSubmission = {
                if (it == "scan-1") firstAcceptance.await() else secondAcceptance.await()
            },
        )
        val request = ScanSubmissionCoordinator.Request(
            comicId = "pending-ocr",
            acceptedSlotIds = listOf("front_flat"),
        )
        viewModel.submit(request, { true }, {})
        runCurrent()
        assertTrue(viewModel.uiState.value.canStartNext)
        viewModel.dismiss()
        viewModel.submit(request, { true }, {})
        runCurrent()
        assertEquals(listOf("scan-1", "scan-2"), submitted)
        assertEquals("scan-2", viewModel.uiState.value.activeRecordName)

        firstAcceptance.complete(SubmissionObservation.Failed("upload front_flat HTTP 422"))
        runCurrent()
        assertEquals(SubmissionHandoffPhase.UploadingViews, viewModel.uiState.value.phase)
        assertEquals("scan-2", viewModel.uiState.value.activeRecordName)
        assertFalse(viewModel.uiState.value.failureMessage != null)
        assertEquals(
            SubmissionObservation.Failed("upload front_flat HTTP 422"),
            viewModel.savedSubmissions.value["scan-1"]!!.outcome,
        )
        secondAcceptance.complete(SubmissionObservation.Accepted("job-2"))
        advanceUntilIdle()
        assertEquals(SubmissionHandoffPhase.AddedToQueue, viewModel.uiState.value.phase)
    }

    @Test
    fun `enqueue failure stays on saved photo recovery surface`() = runTest(dispatcher) {
        val viewModel = SubmissionHandoffViewModel(
            submitBlock = { _, _ -> error("enqueue failed") },
            awaitSubmission = { SubmissionObservation.Pending(SubmissionObservation.PendingReason.WorkActive) },
        )

        viewModel.submit(
            request = ScanSubmissionCoordinator.Request(
                comicId = "pending-ocr",
                acceptedSlotIds = listOf("front_flat"),
            ),
            consumeSubmittedSession = { true },
            beginNewScan = {},
        )
        advanceUntilIdle()

        assertEquals(SubmissionHandoffPhase.Failed, viewModel.uiState.value.phase)
        assertFalse(viewModel.uiState.value.canStartNext)
        assertTrue(viewModel.uiState.value.failureMessage!!.contains("not queued"))
    }

    @Test
    fun `uncertain persisted enqueue stays review only without consuming or resubmitting`() = runTest(dispatcher) {
        var submits = 0
        var consumes = 0
        val viewModel = SubmissionHandoffViewModel(
            submitBlock = { _, _ ->
                submits++
                ScanSubmissionCoordinator.EnqueueResult.Uncertain(
                    "scan-prepared",
                    "The prior enqueue was interrupted before local confirmation.",
                )
            },
            awaitSubmission = {
                SubmissionObservation.Pending(SubmissionObservation.PendingReason.WorkMissing)
            },
        )
        val request = ScanSubmissionCoordinator.Request(
            comicId = "pending-ocr",
            acceptedSlotIds = listOf("front_flat"),
        )

        viewModel.submit(request, consumeSubmittedSession = { consumes++; true }, beginNewScan = {})
        advanceUntilIdle()

        assertEquals(1, submits)
        assertEquals(0, consumes)
        assertEquals("scan-prepared", viewModel.uiState.value.activeRecordName)
        assertTrue(viewModel.uiState.value.captureSessionRecoveryBlocked)
        assertFalse(viewModel.uiState.value.canStartNext)

        viewModel.submit(request, consumeSubmittedSession = { consumes++; true }, beginNewScan = {})
        advanceUntilIdle()
        assertEquals(1, submits)
        assertEquals(0, consumes)
    }

    @Test
    fun `corrupt link startup stays visible while known pending status remains available`() = runTest(dispatcher) {
        val viewModel = SubmissionHandoffViewModel(
            submitBlock = { _, _ -> error("startup recovery must not enqueue") },
            awaitSubmission = { SubmissionObservation.Pending(SubmissionObservation.PendingReason.WorkActive) },
        )

        viewModel.restorePending(listOf("known-pending" to "job-known"))
        viewModel.showRecoveryUnavailable("Capture recovery evidence is unreadable.")

        assertEquals(
            SubmissionObservation.Accepted("job-known"),
            viewModel.savedSubmissions.value["known-pending"]!!.outcome,
        )
        assertTrue(viewModel.uiState.value.visible)
        assertTrue(viewModel.uiState.value.captureSessionRecoveryBlocked)
        assertFalse(viewModel.uiState.value.canStartNext)
        assertTrue(viewModel.uiState.value.failureMessage!!.contains("unreadable"))
    }

    @Test
    fun `post enqueue session reset failure remains queued and blocks a second submit`() = runTest(dispatcher) {
        var submits = 0
        val viewModel = SubmissionHandoffViewModel(
            submitBlock = { _, secured ->
                submits++
                secured()
                ScanSubmissionCoordinator.EnqueueResult.Queued("scan-queued")
            },
            awaitSubmission = {
                SubmissionObservation.Pending(SubmissionObservation.PendingReason.WorkActive)
            },
        )
        val request = ScanSubmissionCoordinator.Request(
            "comic",
            acceptedSlotIds = listOf("front_flat"),
        )

        viewModel.submit(request, consumeSubmittedSession = { false }, beginNewScan = {})
        advanceUntilIdle()

        assertEquals(1, submits)
        assertEquals(SubmissionHandoffPhase.AwaitingConfirmation, viewModel.uiState.value.phase)
        assertEquals("scan-queued", viewModel.uiState.value.activeRecordName)
        assertFalse(viewModel.uiState.value.canStartNext)
        assertTrue(viewModel.uiState.value.captureSessionRecoveryBlocked)
        assertFalse(viewModel.uiState.value.submissionInFlight)
        assertFalse(viewModel.uiState.value.failureMessage!!.contains("not queued"))
        assertEquals(
            SubmissionObservation.Pending(SubmissionObservation.PendingReason.WorkActive),
            viewModel.savedSubmissions.value["scan-queued"]!!.outcome,
        )

        // The old ReadyToSubmit stills must not create a fresh logical record.
        viewModel.submit(request, consumeSubmittedSession = { true }, beginNewScan = {})
        advanceUntilIdle()
        assertEquals(1, submits)
        assertEquals("scan-queued", viewModel.uiState.value.activeRecordName)
        assertFalse(viewModel.uiState.value.canStartNext)
        assertTrue(viewModel.uiState.value.captureSessionRecoveryBlocked)
    }

    @Test
    fun `post enqueue session reset exception never changes queue fact`() = runTest(dispatcher) {
        val viewModel = SubmissionHandoffViewModel(
            submitBlock = { _, secured -> secured(); ScanSubmissionCoordinator.EnqueueResult.Queued("scan-reset-error") },
            awaitSubmission = {
                SubmissionObservation.Pending(SubmissionObservation.PendingReason.StatusUnavailable)
            },
        )

        viewModel.submit(
            ScanSubmissionCoordinator.Request("comic", acceptedSlotIds = listOf("front_flat")),
            consumeSubmittedSession = { error("capture state unavailable") },
            beginNewScan = {},
        )
        advanceUntilIdle()

        assertEquals(SubmissionHandoffPhase.AwaitingConfirmation, viewModel.uiState.value.phase)
        assertEquals("scan-reset-error", viewModel.uiState.value.activeRecordName)
        assertFalse(viewModel.uiState.value.canStartNext)
        assertTrue(viewModel.uiState.value.captureSessionRecoveryBlocked)
        assertFalse(viewModel.uiState.value.failureMessage!!.contains("not queued"))
    }

    @Test
    fun `accepted status cannot hide an unconsumed queued capture`() = runTest(dispatcher) {
        val viewModel = SubmissionHandoffViewModel(
            submitBlock = { _, secured -> secured(); ScanSubmissionCoordinator.EnqueueResult.Queued("scan-accepted") },
            awaitSubmission = { SubmissionObservation.Accepted("job-accepted") },
        )

        viewModel.submit(
            ScanSubmissionCoordinator.Request("comic", acceptedSlotIds = listOf("front_flat")),
            consumeSubmittedSession = { false },
            beginNewScan = {},
        )
        advanceUntilIdle()

        assertEquals(SubmissionHandoffPhase.AwaitingConfirmation, viewModel.uiState.value.phase)
        assertFalse(viewModel.uiState.value.canStartNext)
        assertTrue(viewModel.uiState.value.captureSessionRecoveryBlocked)
        assertEquals(
            SubmissionObservation.Accepted("job-accepted"),
            viewModel.savedSubmissions.value["scan-accepted"]!!.outcome,
        )
    }

    @Test
    fun `worker failure is visible after enqueue without reclaiming captured session`() = runTest(dispatcher) {
        var consumes = 0
        val viewModel = SubmissionHandoffViewModel(
            submitBlock = { _, secured -> secured(); ScanSubmissionCoordinator.EnqueueResult.Queued("scan-fail") },
            awaitSubmission = { SubmissionObservation.Failed("The selected capture plan is no longer accepted.") },
        )
        viewModel.submit(ScanSubmissionCoordinator.Request("comic", acceptedSlotIds = listOf("front_flat")),
            { consumes++; true }, {})
        advanceUntilIdle()
        assertEquals(SubmissionHandoffPhase.Failed, viewModel.uiState.value.phase)
        assertEquals("The selected capture plan is no longer accepted.", viewModel.uiState.value.failureMessage)
        assertTrue(viewModel.uiState.value.canStartNext)
        assertFalse(viewModel.uiState.value.submissionInFlight)
        assertEquals(1, consumes)
    }

    @Test
    fun `timeout is awaiting confirmation and status check does not resubmit`() = runTest(dispatcher) {
        var submits = 0
        var outcome: SubmissionObservation = SubmissionObservation.Pending(SubmissionObservation.PendingReason.WorkActive)
        val viewModel = SubmissionHandoffViewModel(
            submitBlock = { _, secured -> submits++; secured(); ScanSubmissionCoordinator.EnqueueResult.Queued("scan-wait") },
            awaitSubmission = { outcome },
        )
        viewModel.submit(ScanSubmissionCoordinator.Request("comic", acceptedSlotIds = listOf("front_flat")), { true }, {})
        advanceUntilIdle()
        assertEquals(SubmissionHandoffPhase.AwaitingConfirmation, viewModel.uiState.value.phase)
        outcome = SubmissionObservation.Accepted("job-later")
        viewModel.checkStatus("scan-wait")
        advanceUntilIdle()
        assertEquals(SubmissionHandoffPhase.AddedToQueue, viewModel.uiState.value.phase)
        assertEquals(1, submits)
    }

    @Test
    fun `restoring records is parallel deduplicated and never takes over capture`() = runTest(dispatcher) {
        val slow = CompletableDeferred<SubmissionObservation>()
        val calls = mutableListOf<String>()
        val viewModel = SubmissionHandoffViewModel(
            submitBlock = { _, _ -> error("restore must never enqueue") },
            awaitSubmission = {
                calls += it
                if (it == "slow") slow.await() else SubmissionObservation.Cancelled
            },
        )
        viewModel.restorePending(listOf("slow" to null, "failed" to null, "accepted" to "job-1"))
        viewModel.checkStatus("slow")
        runCurrent()
        assertEquals(listOf("slow", "failed"), calls)
        assertEquals(SubmissionObservation.Cancelled, viewModel.savedSubmissions.value["failed"]!!.outcome)
        assertEquals(SubmissionObservation.Accepted("job-1"), viewModel.savedSubmissions.value["accepted"]!!.outcome)
        assertFalse(viewModel.uiState.value.visible)
        slow.complete(SubmissionObservation.Failed("stopped"))
        advanceUntilIdle()
    }

    @Test
    fun `observation exception becomes reviewable unknown and leaves next comic free`() = runTest(dispatcher) {
        val viewModel = SubmissionHandoffViewModel(
            submitBlock = { _, secured -> secured(); ScanSubmissionCoordinator.EnqueueResult.Queued("scan-error") },
            awaitSubmission = { error("database unavailable") },
        )
        viewModel.submit(ScanSubmissionCoordinator.Request("comic", acceptedSlotIds = listOf("front_flat")), { true }, {})
        advanceUntilIdle()
        assertEquals(SubmissionHandoffPhase.AwaitingConfirmation, viewModel.uiState.value.phase)
        assertTrue(viewModel.uiState.value.canStartNext)
        assertFalse(viewModel.savedSubmissions.value["scan-error"]!!.checking)
    }
}
