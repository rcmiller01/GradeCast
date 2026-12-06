package com.comicgrader.app.jobs

import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.work.Data
import androidx.work.WorkInfo
import androidx.work.workDataOf
import com.comicgrader.app.network.ComicGraderApi
import com.comicgrader.app.network.NetworkModule
import com.comicgrader.app.resilience.SubmissionWorker
import java.util.UUID
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch
import kotlinx.coroutines.flow.toList
import kotlinx.coroutines.test.runTest
import okhttp3.OkHttpClient
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.annotation.Config
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertTrue

@RunWith(AndroidJUnit4::class)
@Config(sdk = [34])
class SubmissionJobObserverTest {
    @get:Rule val tmp = TemporaryFolder()

    private fun info(state: WorkInfo.State, data: Data = Data.EMPTY) =
        WorkInfo(id = UUID.randomUUID(), state = state, tags = emptySet(), outputData = data)

    private fun observer(
        lookup: suspend (String) -> List<WorkInfo>,
        persisted: suspend (String) -> String? = { null },
        updates: kotlinx.coroutines.flow.Flow<List<WorkInfo>>? = null,
    ) = SubmissionJobObserver(
        workManager = null,
        jobController = GradingJobController(
            NetworkModule.retrofit("http://127.0.0.1:1/", OkHttpClient()).create(ComicGraderApi::class.java),
            SubmissionRecordStore.fromFile(tmp.newFile()),
        ),
        jobIdLookup = persisted,
        pollDelayMs = 1,
        workInfoLookup = lookup,
        workInfoUpdates = { record -> updates ?: kotlinx.coroutines.flow.flow { emit(lookup(record)) } },
    )

    @OptIn(kotlinx.coroutines.ExperimentalCoroutinesApi::class)
    @Test fun `database updates observe late terminal failure same identity retry and confirmed acceptance`() = runTest {
        val work = kotlinx.coroutines.flow.MutableStateFlow(listOf(info(WorkInfo.State.RUNNING)))
        val observations = mutableListOf<SubmissionObservation>()
        val subscription = backgroundScope.launch(kotlinx.coroutines.test.UnconfinedTestDispatcher(testScheduler)) {
            observer({ error("bounded polling must not run") }, updates = work)
                .observeOutcomes("scan").toList(observations)
        }
        testScheduler.advanceTimeBy(121_000)
        val failed = info(WorkInfo.State.FAILED, workDataOf(SubmissionWorker.KEY_ERROR_DETAIL to "UnknownHostException"))
        work.value = listOf(failed)
        assertEquals(SubmissionObservation.Failed("UnknownHostException"), observations.last())
        work.value = listOf(failed, info(WorkInfo.State.ENQUEUED))
        assertEquals(SubmissionObservation.Pending(SubmissionObservation.PendingReason.WorkActive), observations.last())
        work.value = listOf(failed, info(WorkInfo.State.SUCCEEDED,
            workDataOf(SubmissionWorker.KEY_JOB_ID to "same-scan-job")))
        assertEquals(SubmissionObservation.Accepted("same-scan-job"), observations.last())
        assertTrue(subscription.isCompleted)
    }

    @Test fun `live observation falls back to worker result when persisted lookup is unavailable`() = runTest {
        val values = observer({ listOf(info(WorkInfo.State.SUCCEEDED,
            workDataOf(SubmissionWorker.KEY_JOB_ID to "worker-job"))) }, persisted = { error("unavailable") })
            .observeOutcomes("scan").toList()
        assertEquals(listOf(SubmissionObservation.Accepted("worker-job")), values)
    }

    @Test fun `terminal error detail survives observer`() = runTest {
        val outcome = observer({ listOf(info(WorkInfo.State.FAILED,
            workDataOf(SubmissionWorker.KEY_ERROR_DETAIL to "capture plan rejected"))) })
            .awaitOutcome("scan")
        assertEquals(SubmissionObservation.Failed("capture plan rejected"), outcome)
    }

    @Test fun `empty terminal detail has explicit fallback`() {
        val outcome = submissionObservation(listOf(info(WorkInfo.State.FAILED)), null)
        assertTrue((outcome as SubmissionObservation.Failed).detail.isNotBlank())
    }

    @Test fun `cancellation is not a timeout`() = runTest {
        assertEquals(SubmissionObservation.Cancelled,
            observer({ listOf(info(WorkInfo.State.CANCELLED)) }).awaitOutcome("scan"))
    }

    @Test fun `accepted output and persisted acceptance both survive`() = runTest {
        assertEquals(SubmissionObservation.Accepted("job-output"),
            observer({ listOf(info(WorkInfo.State.SUCCEEDED,
                workDataOf(SubmissionWorker.KEY_JOB_ID to "job-output"))) }).awaitOutcome("scan"))
        assertEquals(SubmissionObservation.Accepted("job-durable"),
            observer({ error("must not need WorkManager") }, { "job-durable" }).awaitOutcome("scan"))
    }

    @Test fun `persisted acceptance wins over stale failure`() {
        assertEquals(SubmissionObservation.Accepted("job"),
            submissionObservation(listOf(info(WorkInfo.State.FAILED)), "job"))
    }

    @Test fun `blank output falls back to persisted id`() {
        assertEquals(SubmissionObservation.Accepted("job"),
            submissionObservation(listOf(info(WorkInfo.State.SUCCEEDED,
                workDataOf(SubmissionWorker.KEY_JOB_ID to " "))), "job"))
    }

    @Test fun `active replacement outranks historical terminal state`() {
        assertEquals(SubmissionObservation.Pending(SubmissionObservation.PendingReason.WorkActive),
            submissionObservation(listOf(info(WorkInfo.State.FAILED), info(WorkInfo.State.ENQUEUED)), null))
    }

    @Test fun `exhausted polling reports waiting not failure`() = runTest {
        var calls = 0
        val result = observer({ calls++; listOf(info(WorkInfo.State.RUNNING)) })
            .awaitOutcome("scan", maxPolls = 3)
        assertEquals(3, calls)
        assertEquals(SubmissionObservation.Pending(SubmissionObservation.PendingReason.WorkActive), result)
    }

    @Test fun `missing work and successful work without id stay unconfirmed`() = runTest {
        assertEquals(SubmissionObservation.Pending(SubmissionObservation.PendingReason.WorkMissing),
            observer({ emptyList() }).awaitOutcome("scan", maxPolls = 1))
        assertEquals(SubmissionObservation.Pending(SubmissionObservation.PendingReason.AcceptanceUnconfirmed),
            observer({ listOf(info(WorkInfo.State.SUCCEEDED)) }).awaitOutcome("scan", maxPolls = 1))
    }

    @Test fun `read failure is not called an upload failure`() = runTest {
        assertEquals(SubmissionObservation.Pending(SubmissionObservation.PendingReason.StatusUnavailable),
            observer({ error("database unavailable") }).awaitOutcome("scan", maxPolls = 1))
    }

    @Test fun `coroutine cancellation propagates from both lookup paths`() = runTest {
        assertFailsWith<CancellationException> {
            observer({ throw CancellationException("stopped") }).awaitOutcome("scan")
        }
        assertFailsWith<CancellationException> {
            observer({ emptyList() }, { throw CancellationException("stopped") }).awaitOutcome("scan")
        }
    }
}
