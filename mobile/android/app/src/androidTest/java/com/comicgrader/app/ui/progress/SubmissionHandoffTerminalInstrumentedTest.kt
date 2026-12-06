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
class SubmissionHandoffTerminalInstrumentedTest {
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
    fun terminalUpdateReplacesWaitingAfterObservationWindowWithoutResubmission() = runTest(dispatcher) {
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

}
