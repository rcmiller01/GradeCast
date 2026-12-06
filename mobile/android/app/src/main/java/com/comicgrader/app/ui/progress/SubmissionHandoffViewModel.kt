package com.comicgrader.app.ui.progress

import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import com.comicgrader.app.jobs.ScanSubmissionCoordinator
import com.comicgrader.app.jobs.SubmissionObservation
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch

data class SubmissionHandoffUiState(
    val visible: Boolean = false,
    val phase: SubmissionHandoffPhase = SubmissionHandoffPhase.SecuringPhotos,
    val canStartNext: Boolean = false,
    val failureMessage: String? = null,
    val viewCount: Int = 5,
    val activeRecordName: String? = null,
    val submissionInFlight: Boolean = false,
    /** Enqueued, but the old capture session could not safely transition. */
    val captureSessionRecoveryBlocked: Boolean = false,
)

data class SavedSubmissionStatus(
    val recordName: String,
    val outcome: SubmissionObservation,
    val checking: Boolean = false,
)

/**
 * Owns the one-submit handoff outside the Compose tree.
 *
 * A composition-scoped coroutine can be cancelled as CaptureScreen leaves the
 * tree—the exact boundary at which this work begins. Keeping the operation in
 * a retained ViewModel means the manifest/enqueue transaction survives that
 * screen transition and an Activity recreation.
 */
class SubmissionHandoffViewModel(
    private val submitBlock: suspend (
        request: ScanSubmissionCoordinator.Request,
        onFilesSecured: suspend () -> Unit,
    ) -> ScanSubmissionCoordinator.EnqueueResult,
    private val awaitSubmission: suspend (recordName: String) -> SubmissionObservation,
    private val observeSubmission: ((String) -> kotlinx.coroutines.flow.Flow<SubmissionObservation>)? = null,
) : ViewModel() {
    private val _uiState = MutableStateFlow(SubmissionHandoffUiState())
    val uiState: StateFlow<SubmissionHandoffUiState> = _uiState.asStateFlow()
    private val _savedSubmissions = MutableStateFlow<Map<String, SavedSubmissionStatus>>(emptyMap())
    val savedSubmissions: StateFlow<Map<String, SavedSubmissionStatus>> = _savedSubmissions.asStateFlow()
    private val observations = mutableMapOf<String, Job>()

    private var submitJob: Job? = null
    // A WorkManager enqueue can succeed while the local Capture session fails
    // to advance. Keep that exact record blocked from another enqueue: the
    // still-visible ReadyToSubmit JPEGs belong to this already-queued record.
    private var queuedSessionAwaitingConsumption: String? = null

    fun submit(
        request: ScanSubmissionCoordinator.Request,
        consumeSubmittedSession: () -> Boolean,
        beginNewScan: () -> Unit,
    ) {
        if (submitJob?.isActive == true) return
        queuedSessionAwaitingConsumption?.let { recordName ->
            _uiState.value = _uiState.value.copy(
                visible = true,
                phase = SubmissionHandoffPhase.AwaitingConfirmation,
                canStartNext = false,
                activeRecordName = recordName,
                submissionInFlight = false,
                captureSessionRecoveryBlocked = true,
                failureMessage = queuedSessionRecoveryMessage,
            )
            return
        }
        _uiState.value = SubmissionHandoffUiState(
            visible = true,
            phase = SubmissionHandoffPhase.SecuringPhotos,
            viewCount = request.acceptedSlotIds.size,
            submissionInFlight = true,
        )
        submitJob = viewModelScope.launch {
            val enqueueResult = try {
                submitBlock(request) {
                    _uiState.value = _uiState.value.copy(
                        phase = SubmissionHandoffPhase.UploadingViews,
                    )
                }
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (_: Exception) {
                _uiState.value = _uiState.value.copy(
                    phase = SubmissionHandoffPhase.Failed,
                    canStartNext = false,
                    failureMessage =
                        "The upload was not queued. Return to your saved photos and try again.",
                    submissionInFlight = false,
                )
                null
            }

            if (enqueueResult == null) return@launch

            when (enqueueResult) {
                is ScanSubmissionCoordinator.EnqueueResult.RecoveryUnavailable -> {
                    _uiState.value = _uiState.value.copy(
                        phase = SubmissionHandoffPhase.AwaitingConfirmation,
                        canStartNext = false,
                        failureMessage = enqueueResult.detail,
                        submissionInFlight = false,
                        captureSessionRecoveryBlocked = true,
                    )
                    return@launch
                }
                is ScanSubmissionCoordinator.EnqueueResult.Uncertain -> {
                    queuedSessionAwaitingConsumption = enqueueResult.recordName
                    _uiState.value = _uiState.value.copy(
                        phase = SubmissionHandoffPhase.AwaitingConfirmation,
                        canStartNext = false,
                        activeRecordName = enqueueResult.recordName,
                        failureMessage = enqueueResult.detail,
                        submissionInFlight = false,
                        captureSessionRecoveryBlocked = true,
                    )
                    checkStatus(enqueueResult.recordName)
                    return@launch
                }
                is ScanSubmissionCoordinator.EnqueueResult.AlreadyQueued -> {
                    queuedSessionAwaitingConsumption = enqueueResult.recordName
                    _uiState.value = _uiState.value.copy(
                        phase = SubmissionHandoffPhase.AwaitingConfirmation,
                        canStartNext = false,
                        activeRecordName = enqueueResult.recordName,
                        failureMessage =
                            "This exact capture was already queued. Review its saved submission; do not submit these photos again.",
                        submissionInFlight = false,
                        captureSessionRecoveryBlocked = true,
                    )
                    checkStatus(enqueueResult.recordName)
                    return@launch
                }
                else -> Unit
            }

            val recordName = enqueueResult.recordName

            // Enqueue is the durable boundary. From here on the capture session
            // may fail to reset, but the upload must remain reviewable and must
            // never be described as unqueued or sent under a fresh record ID.
            queuedSessionAwaitingConsumption = recordName
            _uiState.value = _uiState.value.copy(
                activeRecordName = recordName,
                submissionInFlight = false,
            )
            try {
                check(consumeSubmittedSession()) {
                    "submitted capture session was not consumable"
                }
                beginNewScan()
                queuedSessionAwaitingConsumption = null
                _uiState.value = _uiState.value.copy(
                    canStartNext = true,
                    submissionInFlight = false,
                    captureSessionRecoveryBlocked = false,
                    failureMessage = if (enqueueResult is ScanSubmissionCoordinator.EnqueueResult.QueuedNeedsLocalReview) {
                        "Your upload was queued, but local recovery evidence needs review. Do not submit these photos again."
                    } else {
                        null
                    },
                )
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (_: Exception) {
                _uiState.value = _uiState.value.copy(
                    phase = SubmissionHandoffPhase.AwaitingConfirmation,
                    canStartNext = false,
                    activeRecordName = recordName,
                    failureMessage = queuedSessionRecoveryMessage,
                    submissionInFlight = false,
                    captureSessionRecoveryBlocked = true,
                )
            }

            // Serialize only the durable enqueue/session-consumption leg.
            // A slow upload for this record must not lock the next comic.
            checkStatus(recordName)
        }
    }

    fun dismiss() {
        _uiState.value = _uiState.value.copy(visible = false)
    }

    /** Launch all records independently; one slow upload must not hide another failure. */
    fun restorePending(records: List<Pair<String, String?>>) {
        records.forEach { (recordName, jobId) ->
            if (!jobId.isNullOrBlank()) {
                recordOutcome(recordName, SubmissionObservation.Accepted(jobId))
            } else {
                checkStatus(recordName)
            }
        }
    }

    /**
     * Startup reconciliation is read-only.  The capture-link ledger is
     * intentionally included even when the process died before the carrier
     * wrote PendingSubmissionStore, so PREPARED uncertainty stays visible
     * instead of being converted into a new capture or automatic enqueue.
     */
    fun restoreReadOnly(
        pendingRecords: List<Pair<String, String?>>,
        linkedRecordNames: List<String>,
    ) {
        val jobsByRecord = pendingRecords.toMap()
        (jobsByRecord.keys + linkedRecordNames).distinct().forEach { recordName ->
            val jobId = jobsByRecord[recordName]
            if (!jobId.isNullOrBlank()) {
                recordOutcome(recordName, SubmissionObservation.Accepted(jobId))
            } else {
                checkStatus(recordName)
            }
        }
    }

    /** Adds independently discovered link records without touching pending state. */
    fun restoreLinkedRecords(linkedRecordNames: List<String>) {
        linkedRecordNames.distinct().forEach(::checkStatus)
    }

    /** Persistent fail-closed launch state when the ownership ledger is corrupt. */
    fun showRecoveryUnavailable(detail: String) {
        _uiState.value = _uiState.value.copy(
            visible = true,
            phase = SubmissionHandoffPhase.AwaitingConfirmation,
            canStartNext = false,
            failureMessage = detail,
            submissionInFlight = false,
            captureSessionRecoveryBlocked = true,
        )
    }

    /** Read-only recovery: never allocates an ID, enqueues work, or deletes saved photos. */
    fun checkStatus(recordName: String) {
        if (observations[recordName]?.isActive == true) return
        val previous = _savedSubmissions.value[recordName]
        _savedSubmissions.value += recordName to SavedSubmissionStatus(
            recordName,
            previous?.outcome ?: SubmissionObservation.Pending(SubmissionObservation.PendingReason.WorkActive),
            checking = true,
        )
        observations[recordName] = viewModelScope.launch {
            try {
                val updates = observeSubmission?.invoke(recordName)
                if (updates != null) {
                    updates.collect { recordOutcome(recordName, it) }
                } else {
                    recordOutcome(recordName, awaitSubmission(recordName))
                }
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (_: Exception) {
                recordOutcome(recordName, SubmissionObservation.Pending(
                    SubmissionObservation.PendingReason.StatusUnavailable,
                ))
            } finally {
                _savedSubmissions.value[recordName]?.let {
                    _savedSubmissions.value += recordName to it.copy(checking = false)
                }
            }
        }
    }

    private fun recordOutcome(recordName: String, outcome: SubmissionObservation) {
        _savedSubmissions.value += recordName to SavedSubmissionStatus(recordName, outcome)
        if (_uiState.value.activeRecordName != recordName) return
        val captureSessionBlocked = queuedSessionAwaitingConsumption == recordName
        _uiState.value = _uiState.value.copy(
            phase = if (captureSessionBlocked) {
                SubmissionHandoffPhase.AwaitingConfirmation
            } else {
                when (outcome) {
                    is SubmissionObservation.Accepted -> SubmissionHandoffPhase.AddedToQueue
                    is SubmissionObservation.Pending -> SubmissionHandoffPhase.AwaitingConfirmation
                    else -> SubmissionHandoffPhase.Failed
                }
            },
            failureMessage = if (captureSessionBlocked) {
                queuedSessionRecoveryMessage
            } else {
                outcome.submissionMessage()
            },
            // Enqueue already succeeded. Failure does not restore or lock the consumed scan.
            canStartNext = !captureSessionBlocked,
            submissionInFlight = false,
        )
    }

    private companion object {
        const val queuedSessionRecoveryMessage =
            "The upload was queued, but this capture session could not reset. " +
                "Your photos and saved submission remain available. Do not submit these photos again; " +
                "return to the saved submission to check its status."
    }
}
