package com.comicgrader.app.ui.capture

import android.content.Intent
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.PickVisualMediaRequest
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.core.content.FileProvider
import com.comicgrader.app.camera.*
import com.comicgrader.app.detection.Archetype
import kotlinx.coroutines.launch
import com.comicgrader.app.session.SlotCaptureState
import com.comicgrader.app.telemetry.ReviewOutcome
import java.io.File
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

/** Each selection belongs to its current view; originals are retained before review. */
@Composable
internal fun StockCaptureView(
    viewModel: CaptureViewModel,
    uiState: CaptureUiState,
    onSubmit: () -> Unit,
    onCaptured: () -> Unit,
    captureOutputDir: File?,
    onAccept: (ReviewOutcome) -> Unit,
    visibleSlotIds: Set<String>?,
    modifier: Modifier = Modifier,
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var reviewCheck by remember { mutableStateOf(false) }
    var confirmSubmission by rememberSaveable(uiState.scanRecordName) { mutableStateOf(false) }
    var reviewError by remember { mutableStateOf<String?>(null) }
    val photoStore = remember(context) { SuppliedPhotoStore(context.filesDir) }
    var pickerToken by rememberSaveable { mutableStateOf<String?>(null) }
    var importing by remember { mutableStateOf(false) }
    val store = remember(context) { StockCameraRequestStore(context.filesDir) }
    val restored = remember(store) { runCatching { store.recoverSelectedResult() ?: store.read() } }
    var pending by remember(store) { mutableStateOf(restored.getOrNull()) }
    var storageError by remember(store) { mutableStateOf(restored.exceptionOrNull()?.message) }
    var processing by remember { mutableStateOf<String?>(null) }
    val photoPicker = rememberLauncherForActivityResult(ActivityResultContracts.PickVisualMedia()) { uri ->
        val token = pickerToken
        pickerToken = null
        if (token != null) {
            importing = true
            scope.launch {
                val selected = withContext(Dispatchers.IO) { runCatching {
                    val request = requireNotNull(store.read()) { "Photo selection is no longer pending." }
                    require(request.token == token) { "Photo selection belongs to a different attempt." }
                    if (uri == null) {
                        requireNotNull(store.result(token, false))
                    } else {
                        // Retain the source independently of the review copy, including after Retake.
                        val photo = requireNotNull(context.contentResolver.openInputStream(uri)).use {
                            photoStore.add(request.recordName, it)
                        }
                        photoStore.verifiedFile(photo, request.recordName).inputStream().use {
                            store.selectOriginal(token, it, photo.selectedAtMs)
                        }
                        val returned = requireNotNull(store.result(token, true))
                        photoStore.assigned(photo.id)
                        returned
                    }
                } }
                selected.onSuccess { pending = it }.onFailure { error ->
                    reviewError = error.message ?: "Could not select the photo. Choose its original again."
                    runCatching { store.result(token, false) ?: store.read() }.onSuccess { pending = it }
                        .onFailure { storageError = it.message ?: "Could not recover photo selection" }
                }
                importing = false
            }
        }
    }

    fun revoke(request: StockCameraRequest) {
        val uri = FileProvider.getUriForFile(context, "${context.packageName}.capturefiles", File(request.path))
        context.revokeUriPermission(uri, Intent.FLAG_GRANT_WRITE_URI_PERMISSION or Intent.FLAG_GRANT_READ_URI_PERMISSION)
    }

    val capturer = remember(viewModel, store, photoPicker) {
        object : StillCapturer {
            override fun captureToFile(targetFile: File, onResult: (StillCaptureResult) -> Unit) {
                try {
                    val state = viewModel.uiState.value
                    val request = store.begin(
                        requireNotNull(state.scanRecordName), requireNotNull(state.selectedSlotId),
                        File(targetFile.parentFile, "slot_selected_${targetFile.name.removePrefix("slot_")}"),
                        suppliedPhoto = true,
                    )
                    pending = request
                    try {
                        pickerToken = request.token
                        photoPicker.launch(PickVisualMediaRequest(ActivityResultContracts.PickVisualMedia.ImageOnly))
                    } catch (_: Exception) {
                        pickerToken = null
                        pending = store.result(request.token, false)
                    }
                } catch (error: Exception) {
                    onResult(StillCaptureResult.Failure(error.message ?: "Could not open photo selection"))
                }
            }
        }
    }
    DisposableEffect(viewModel, capturer, storageError) {
        viewModel.useStockCamera()
        if (storageError == null) {
            viewModel.attachStillCapture(capturer, captureOutputDir ?: File(context.filesDir, "captures"))
        }
        onDispose { viewModel.detachStillCapture(capturer) }
    }

    // A returned file remains journaled until the existing VM has checkpointed it.
    // On process recreation, that checkpoint either acknowledges it or it is replayed.
    LaunchedEffect(pending, uiState.scanRecordName, uiState.filesBySlot, uiState.configStatus) {
        val request = pending ?: return@LaunchedEffect
        if (uiState.scanRecordName == null) return@LaunchedEffect
        if (uiState.scanRecordName == request.recordName && uiState.filesBySlot[request.slotId] == request.path) {
            try {
                request.suppliedPhotoId?.let { id ->
                    withContext(Dispatchers.IO) { photoStore.assigned(id) }
                }
                store.clear(request.token, "bound"); pending = null; processing = null
            }
            catch (error: Exception) { storageError = error.message }
            return@LaunchedEffect
        }
        if (processing == request.token) return@LaunchedEffect
        if (!viewModel.holdStockCapture(request.recordName, request.slotId)) return@LaunchedEffect
        if (request.state in setOf("awaiting_camera", "awaiting_selection")) return@LaunchedEffect
        processing = request.token
        if (request.state == "cancelled") {
            viewModel.finishStockCapture(request.recordName, request.slotId, StillCaptureResult.Failure("Photo selection was cancelled"))
            try { store.clear(request.token, "cancelled"); pending = null }
            catch (error: Exception) { storageError = error.message }
            processing = null
        } else {
            val sealed = withContext(Dispatchers.IO) { runCatching { store.seal(request) } }
            sealed.fold(
                onSuccess = { evidence ->
                    viewModel.finishStockCapture(request.recordName, request.slotId,
                        StillCaptureResult.Success(File(request.path), evidence, isSuppliedPhoto = true))
                },
                onFailure = { error ->
                    viewModel.finishStockCapture(request.recordName, request.slotId,
                        StillCaptureResult.Failure(error.message ?: "Selected photo could not be verified"))
                    try { store.clear(request.token, "validation_failed"); pending = null }
                    catch (failure: Exception) { storageError = failure.message }
                    processing = null
                },
            )
        }
    }

    val selected = uiState.slots.firstOrNull { it.slot.id == uiState.selectedSlotId }
    val path = uiState.selectedSlotId?.let(uiState.filesBySlot::get)
    val reviewing = selected?.capture == SlotCaptureState.Captured && path != null
    Column(modifier.fillMaxSize().windowInsetsPadding(WindowInsets.safeDrawing)) {
        CapturedHapticEffect(uiState, onCaptured)
        BoxWithConstraints(Modifier.weight(1f).fillMaxWidth()) {
            val guideHeight = minOf(
                (maxHeight - 120.dp).coerceIn(96.dp, 340.dp),
                (maxWidth - 48.dp).coerceAtLeast(128.dp) * 0.75f,
            )
            if (reviewing) {
                CapturedStillReview(requireNotNull(path), Modifier.fillMaxSize())
            } else {
                Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(24.dp), horizontalAlignment = Alignment.CenterHorizontally,
                    verticalArrangement = Arrangement.spacedBy(16.dp, Alignment.CenterVertically)) {
                    Text("Supply photos of one comic", style = MaterialTheme.typography.headlineSmall)
                    Box(Modifier.fillMaxWidth().height(guideHeight).background(Color(0xFF202729))) {
                        selectedArchetype(uiState)?.let { CaptureGuideOverlay(it, Modifier.fillMaxSize(), spineSide = instructionSpineSide(uiState.selectedSlotId, it)) }
                    }
                    Text(stockInstruction(selectedArchetype(uiState), uiState.selectedSlotId))
                    Text("Your estimated grade and defect assessment are based on the visible evidence in the photos you supply. Use clear original JPEGs of the same physical comic. Older photos show its condition then; capture time may be unknown.")
                    Text("For each view, select its original photo, review it, then accept it. Use the picture guide to prepare any photos you need to take.")
                    storageError?.let { Text("Photo recovery is paused. Your originals are retained. $it", color = MaterialTheme.colorScheme.error) }
                    if (pending != null && processing == null && storageError == null) {
                        Text("A photo selection is pending. Return to it, or cancel this attempt.")
                        OutlinedButton(enabled = !importing, onClick = {
                            pending?.let { request ->
                                try {
                                    revoke(request)
                                    store.clear(request.token, "cancelled_by_user")
                                    viewModel.finishStockCapture(request.recordName, request.slotId,
                                        StillCaptureResult.Failure("Photo selection was cancelled"))
                                    pending = null
                                    pickerToken = null
                                } catch (error: Exception) { storageError = error.message }
                            }
                        }) { Text("Cancel selection") }
                    }
                    if (uiState.planSelectionRequired) {
                        Text("Choose a scan plan")
                        uiState.selectablePlans.forEach { plan ->
                            Button(onClick = { viewModel.selectPlan(plan.name) }) { Text(plan.name) }
                        }
                    }
                }
            }
        }
        reviewError?.let { Text(it, color = MaterialTheme.colorScheme.error, modifier = Modifier.padding(12.dp)) }
        CaptureContent(
            uiState = if (pending != null || storageError != null || reviewCheck || importing) uiState.copy(captureInFlight = true) else uiState,
            guideText = guideWithUprightLine(viewModel.guideForSelected(), uiState.selectedSlotId, com.comicgrader.app.BuildConfig.CAPTURE_UPRIGHT_GUIDE), onSlotSelected = viewModel::selectSlot,
            onShutter = { reviewError = null; viewModel.captureSelected() }, onReject = { reason -> reviewError = null; viewModel.rejectSelected(reason) },
            onAccept = { outcome ->
                if (!reviewCheck && path != null) {
                    reviewCheck = true
                    scope.launch {
                        val problem = withContext(Dispatchers.IO) { runCatching {
                            val file = File(path)
                            val hash = java.security.MessageDigest.getInstance("SHA-256").digest(file.readBytes()).joinToString("") { "%02x".format(it) }
                            val receipt = store.receiptFor(file, hash)
                            if(file.name.startsWith("slot_selected_"))requireNotNull(receipt) { "Photo integrity receipt is missing. Select its original again." }
                            receipt?.let {
                                require(it.recordName == uiState.scanRecordName && it.slotId == uiState.selectedSlotId) {
                                    "This photo belongs to a different scan or view. Select its original again."
                                }
                            }
                            null
                        }.fold({ it }, { it.message ?: "Could not verify photo integrity. Select its original again." }) }
                        reviewCheck = false; reviewError = problem
                        if(problem == null)onAccept(outcome)
                    }
                }
            }, onSubmit = { confirmSubmission = true }, visibleSlotIds = visibleSlotIds,
            suppliedPhotos = true,
        )
    }
    if (confirmSubmission && uiState.readyToSubmit) {
        SuppliedPhotoSubmissionConfirmation(
            onCancel = { confirmSubmission = false },
            onConfirm = {
                confirmSubmission = false
                val current = viewModel.uiState.value
                if (current.readyToSubmit && current.scanRecordName == uiState.scanRecordName) onSubmit()
            },
        )
    }
}

/** An owner statement about the supplied set; it does not authenticate the physical copy. */
@Composable
internal fun SuppliedPhotoSubmissionConfirmation(onCancel: () -> Unit, onConfirm: () -> Unit) {
    AlertDialog(
        onDismissRequest = onCancel,
        title = { Text("Submit this comic?") },
        text = { Text("I confirm these photos show the same physical comic, and I have reviewed the assigned views. The assessment describes the condition visible in these photos.") },
        dismissButton = { TextButton(onClick = onCancel) { Text("Keep reviewing") } },
        confirmButton = { Button(onClick = onConfirm) { Text("Confirm and submit") } },
    )
}

/** Mirrors the four owner-provided test photo orientations. */
internal fun instructionSpineSide(slotId: String?, archetype: Archetype): String? = when {
    archetype == Archetype.CENTERFOLD -> null
    archetype == Archetype.ANGLED -> "bottom"
    slotId == "back_flat" -> "right"
    else -> "left"
}
