package com.comicgrader.app.retake

import android.net.Uri
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import androidx.lifecycle.lifecycleScope
import com.comicgrader.app.BuildConfig
import com.comicgrader.app.auth.AppIdentity
import com.comicgrader.app.network.CaptureIntakeApi
import com.comicgrader.app.network.NetworkModule
import com.comicgrader.app.config.ConfigRepository
import com.comicgrader.app.network.ComicGraderApi
import com.comicgrader.app.session.ScanSessionRepository
import com.comicgrader.app.ui.capture.CaptureScreen
import com.comicgrader.app.ui.capture.CaptureViewModel
import com.comicgrader.app.ui.capture.CapturedStillReview
import androidx.lifecycle.viewmodel.compose.viewModel
import androidx.lifecycle.viewmodel.initializer
import androidx.lifecycle.viewmodel.viewModelFactory
import com.comicgrader.app.telemetry.ReviewOutcome
import com.comicgrader.app.jobs.CaptureFileEvidence
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.MultipartBody
import okhttp3.RequestBody.Companion.asRequestBody
import com.comicgrader.app.ui.theme.ComicGraderTheme
import java.io.File
import kotlinx.coroutines.launch

class RetakeActivity : ComponentActivity() {
    private lateinit var api: CaptureIntakeApi
    private lateinit var store: RetakePlanStore
    private lateinit var coordinator: RetakeCoordinator
    private lateinit var configRepository: ConfigRepository

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val identity = AppIdentity.provider(this)
        val client = NetworkModule.uploadHttp(identity, AppIdentity.authenticator(this, BuildConfig.SERVER_BASE_URL))
        api = NetworkModule.retrofit(BuildConfig.SERVER_BASE_URL, client).create(CaptureIntakeApi::class.java)
        configRepository = ConfigRepository(NetworkModule.retrofit(BuildConfig.SERVER_BASE_URL, client).create(ComicGraderApi::class.java))
        store = RetakePlanStore.fromContext(this)
        coordinator = RetakeCoordinator(this, api, store) { (configRepository.state.value as? com.comicgrader.app.config.ConfigState.Ready)?.guideStrings }
        val link = runCatching { parseRetakeLink(intent?.data) }
        setContent { ComicGraderTheme { Surface(Modifier.fillMaxSize()) { Box(Modifier.systemBarsPadding()) {
            if (link.isFailure) Column(Modifier.padding(24.dp)) {
                Text("This retake link is invalid. Open Requested retakes from Scan.")
                Button(onClick = { finish() }) { Text("Close") }
            } else RetakeRoute(link.getOrNull())
        } } } }
    }

    @Composable private fun RetakeRoute(link: RetakeLink?) {
        var plans by remember { mutableStateOf<List<RetakePlanWire>>(emptyList()) }
        var active by remember { mutableStateOf<RetakePlanStore.Record?>(null) }
        var loading by remember { mutableStateOf(true) }
        var message by remember { mutableStateOf<String?>(null) }
        LaunchedEffect(link) {
            try {
                configRepository.refresh()
                if (link != null) {
                    val plan = api.retakePlan(link.submissionId, link.jobId)
                    require(link.planId == null || link.planId == plan.planId)
                    active = if (plan.status == "completed") null else store.load(plan.planId)
                    plans = listOf(plan)
                } else plans = api.pendingRetakePlans().plans
            } catch (e: Exception) { message = "Requested retakes could not be loaded. ${e.message.orEmpty()}" }
            finally { loading = false }
        }
        when {
            loading -> Box(Modifier.fillMaxSize().padding(24.dp)) { CircularProgressIndicator() }
            active != null -> ActiveRetake(requireNotNull(active), { active = store.load(requireNotNull(active).plan.planId) }, { message = it })
            else -> RetakeList(plans, message, onBack = { finish() }) { plan, warnings ->
                loading = true
                lifecycleScope.launch {
                    try { active = coordinator.begin(plan, warnings) }
                    catch (e: Exception) { message = "Retake could not be opened. ${e.message.orEmpty()}" }
                    finally { loading = false }
                }
            }
        }
    }

    @Composable private fun ActiveRetake(record: RetakePlanStore.Record, refresh: () -> Unit, showMessage: (String) -> Unit) {
        val plan = record.plan
        val unacknowledgedKeptWarnings = plan.warningSlots.filter { it !in plan.selectedSlots && it !in record.acknowledgedWarnings }
        if (unacknowledgedKeptWarnings.isNotEmpty()) {
            LazyColumn(Modifier.fillMaxSize().padding(20.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                item { Text("Review kept warnings", style = MaterialTheme.typography.headlineSmall); Text("Review these warnings before processing the retake set. Your original photos remain preserved.") }
                items(unacknowledgedKeptWarnings) { slot ->
                    val issue = plan.issues.single { it.slot == slot }
                    Card { Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        record.assets[slot]?.let { CapturedStillReview(it.path, Modifier.fillMaxWidth().height(220.dp)) }
                        Text("${displaySlot(slot)}: ${issue.reasons.joinToString()}")
                        Button(onClick = { coordinator.acknowledgeWarning(plan.planId, slot); refresh() }) { Text("Use this photo") }
                    } }
                }
            }
            return
        }
        val captureStore = remember(plan.planId) { coordinator.captureStore(plan.planId) }
        val captureViewModel: CaptureViewModel = viewModel(key = "retake-${plan.planId}", factory = viewModelFactory {
            initializer { CaptureViewModel(ScanSessionRepository(), configRepository, preSubmissionStore = captureStore) }
        })
        val captureState by captureViewModel.uiState.collectAsState()
        var checking by remember { mutableStateOf(false) }
        var pendingWarning by remember { mutableStateOf<CheckedRetakeCapture?>(null) }
        var pendingBlock by remember { mutableStateOf<CheckedRetakeCapture?>(null) }
        var qualityMessage by remember { mutableStateOf<String?>(null) }
        fun persistAndAccept(checked: CheckedRetakeCapture, policy: String?) {
            if (!checked.matches(captureViewModel)) {
                qualityMessage = "This quality result belongs to an earlier photo. Review the current photo again."
                return
            }
            try {
                coordinator.acceptReplacement(plan.planId, checked.slot, File(checked.path))
                policy?.let { coordinator.recordReplacementWarning(plan.planId, checked.slot, it) }
                captureViewModel.acceptSelected(ReviewOutcome.ACCEPTED_UNRATED)
            } catch (e: Exception) { qualityMessage = e.message ?: "Photo could not be accepted." }
        }
        Box(Modifier.fillMaxSize()) {
            CaptureScreen(
                viewModel = captureViewModel,
                captureOutputDir = store.captureDir(plan.planId),
                visibleSlotIds = plan.selectedSlots.toSet(),
                onAccept = {
                    val slot = captureViewModel.uiState.value.selectedSlotId ?: return@CaptureScreen
                    val path = captureViewModel.uiState.value.filesBySlot[slot] ?: return@CaptureScreen
                    val checkedEvidence = CaptureFileEvidence.forPath(path)
                    val checkedSha = checkedEvidence.sha256 ?: return@CaptureScreen
                    val checked = CheckedRetakeCapture(slot, path, checkedSha)
                    if (!checking) lifecycleScope.launch {
                        checking = true; qualityMessage = null
                        try {
                            val file = File(path)
                            val quality = api.checkRetakeQuality(listOf(
                                MultipartBody.Part.createFormData("view", slot),
                                MultipartBody.Part.createFormData("file", file.name, file.asRequestBody("image/jpeg".toMediaType())),
                            ))
                            if (!checked.matches(captureViewModel)) {
                                qualityMessage = "The photo changed while quality was checked. Review the current photo again."
                                return@launch
                            }
                            when (quality.verdict) {
                                "pass" -> persistAndAccept(checked, null)
                                "warn" -> pendingWarning = checked.copy(quality = quality)
                                else -> pendingBlock = checked.copy(quality = quality)
                            }
                        } catch (e: Exception) { qualityMessage = "Quality check could not be confirmed. The photo remains in review. ${e.message.orEmpty()}" }
                        finally { checking = false }
                    }
                },
                onSubmit = { coordinator.enqueueCompletion(plan.planId); finish() },
            )
            qualityMessage?.let { message ->
                AlertDialog(
                    onDismissRequest = { qualityMessage = null },
                    title = { Text("Photo remains in review") },
                    text = { Text(message) },
                    confirmButton = { TextButton(onClick = { qualityMessage = null }) { Text("Close") } },
                )
            }
            if (checking) CircularProgressIndicator(Modifier.padding(24.dp))
        }
        pendingBlock?.let { checked ->
            RetakeQualityBlockDialog(
                slotLabel = displaySlot(checked.slot),
                quality = requireNotNull(checked.quality),
                onDismiss = { pendingBlock = null },
                onRetake = {
                    pendingBlock = null
                    if (checked.matches(captureViewModel)) captureViewModel.rejectSelected()
                    else qualityMessage = "The photo changed. Review the current photo again."
                },
            )
        }
        pendingWarning?.let { checked ->
            val quality = requireNotNull(checked.quality)
            AlertDialog(
                onDismissRequest = { pendingWarning = null },
                title = { Text("Quality warning for ${displaySlot(checked.slot)}") },
                text = { Text(quality.reviewMessages().joinToString("\n\n")) },
                confirmButton = { TextButton(onClick = { pendingWarning = null; persistAndAccept(checked, quality.policyVersion) }) { Text("Use this photo") } },
                dismissButton = { TextButton(onClick = { pendingWarning = null }) { Text("Retake") } },
            )
        }
    }

    companion object {
        fun parseRetakeLink(uri: Uri?): RetakeLink? {
            if (uri == null) return null
            require(uri.scheme == "comicgrader" && uri.host == "retake" && uri.path.orEmpty().isEmpty()) { "invalid retake link" }
            return RetakeLink(requireNotNull(uri.getQueryParameter("submission_id")), requireNotNull(uri.getQueryParameter("job_id")), uri.getQueryParameter("plan_id"))
        }
        internal fun displaySlot(slot: String) = slot.split('_').joinToString(" ") { it.replaceFirstChar(Char::uppercase) }
    }
}

internal data class CheckedRetakeCapture(
    val slot: String,
    val path: String,
    val sha256: String,
    val quality: RetakeQualityWire? = null,
) {
    fun matches(viewModel: CaptureViewModel): Boolean = matches(viewModel.uiState.value.selectedSlotId, viewModel.uiState.value.filesBySlot)
    fun matches(selectedSlotId: String?, filesBySlot: Map<String, String>): Boolean {
        if (selectedSlotId != slot || filesBySlot[slot] != path) return false
        return CaptureFileEvidence.forPath(path).sha256 == sha256
    }
}

/** Requested retakes. Back is always offered, so an empty or failed list is never a dead end. */
@Composable internal fun RetakeList(
    plans: List<RetakePlanWire>,
    message: String?,
    onBack: () -> Unit,
    onBegin: (RetakePlanWire, Set<String>) -> Unit,
) {
    LazyColumn(Modifier.fillMaxSize().padding(20.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
        item {
            Row(verticalAlignment = Alignment.CenterVertically) {
                TextButton(onClick = onBack, modifier = Modifier.semantics { contentDescription = "Back" }) { Text("←") }
                Text("Requested retakes", style = MaterialTheme.typography.headlineSmall)
            }
            message?.let { Text(it) }
        }
        if (plans.isEmpty()) item { Text("No requested retakes.") }
        items(plans, key = { it.planId }) { plan ->
            var optional by remember(plan.planId) { mutableStateOf(emptySet<String>()) }
            Card { Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(plan.clientSubmissionId ?: "Submission ${plan.submissionId.take(8)}", style = MaterialTheme.typography.titleMedium)
                Text("Needs attention: ${plan.requiredBlockSlots.joinToString { RetakeActivity.displaySlot(it) }}")
                plan.issues.forEach { issue -> Text("${RetakeActivity.displaySlot(issue.slot)}: ${issue.reasons.joinToString()}") }
                if (plan.status == "completed") {
                    Text("This retake has already been submitted. Check the capture queue for progress.")
                } else if (plan.status == "started") {
                    Text("Selected views: ${plan.selectedSlots.joinToString { RetakeActivity.displaySlot(it) }}")
                    Button(onClick = { onBegin(plan, emptySet()) }) { Text("Resume") }
                } else {
                    plan.warningSlots.forEach { slot -> Row { Checkbox(slot in optional, { checked -> optional = if (checked) optional + slot else optional - slot }); Text("Retake warning: ${RetakeActivity.displaySlot(slot)}") } }
                    Button(onClick = { onBegin(plan, optional) }) { Text("Retake") }
                }
            } }
        }
    }
}
