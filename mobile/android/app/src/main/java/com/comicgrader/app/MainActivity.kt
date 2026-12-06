package com.comicgrader.app

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.statusBarsPadding
import kotlinx.coroutines.flow.first
import androidx.activity.enableEdgeToEdge
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.Button
import androidx.compose.material3.OutlinedTextField
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.ui.graphics.luminance
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.launch
import androidx.lifecycle.viewmodel.compose.viewModel
import androidx.lifecycle.viewmodel.initializer
import androidx.lifecycle.viewmodel.viewModelFactory
import androidx.compose.ui.platform.LocalLifecycleOwner
import com.comicgrader.app.auth.AppIdentity
import com.comicgrader.app.auth.AuthenticationClient
import com.comicgrader.app.auth.IdentityRepository
import com.comicgrader.app.config.ConfigRepository
import com.comicgrader.app.network.NetworkModule
import com.comicgrader.app.jobs.retryRequest
import com.comicgrader.app.jobs.SubmissionObservation
import com.comicgrader.app.jobs.toCoordinatorRequest
import com.comicgrader.app.ui.config.ConfigDebugScreen
import com.comicgrader.app.ui.components.ContextualBottomNav
import com.comicgrader.app.ui.components.ContextualNavItem
import com.comicgrader.app.ui.settings.SettingsScreen
import androidx.lifecycle.lifecycleScope
import com.comicgrader.app.collection.sync.toCollectionItem
import com.comicgrader.app.ui.theme.ComicGraderTheme

private const val HANDOFF_VERIFIER_KEY = "com.comicgrader.app.handoff_verifier"

class MainActivity : ComponentActivity() {
    // Settings -> Appearance: System (default) / Dark / Light, saved per device. Read once, synchronously,
    // before the first frame so a saved Dark or Light never flashes the wrong theme.
    private val themeStore by lazy { com.comicgrader.app.ui.theme.ThemePreferenceStore.fromContext(this) }
    private var themePreference by mutableStateOf(com.comicgrader.app.ui.theme.ThemePreference.SYSTEM)
    // Collection sort (Collection overflow menu), remembered on this device and read before the first frame.
    private val sortStore by lazy { com.comicgrader.app.collection.CollectionSortStore.fromContext(this) }
    private var collectionSort by mutableStateOf(com.comicgrader.app.collection.CollectionSort.DEFAULT)
    // Which collection the screens read: the node's, synced into a local cache (the default since alpha plan M4.3), or
    // this device's own older list when the node turns sync off for the account.
    // The node says which, per account (GET /api/collection/sync-mode); a debug build may override it from Settings.
    private val syncModeStore by lazy { com.comicgrader.app.collection.sync.CollectionSyncModeStore.fromContext(this) }
    private var syncOverride by mutableStateOf<com.comicgrader.app.collection.sync.CollectionSyncMode?>(null)
    private var servedSyncMode by mutableStateOf(com.comicgrader.app.collection.sync.CollectionSyncMode.OFF)
    private val collectionSyncMode: com.comicgrader.app.collection.sync.CollectionSyncMode
        get() = com.comicgrader.app.collection.sync.effectiveMode(syncOverride, servedSyncMode, allowOverride = BuildConfig.DEBUG)

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        themePreference = kotlinx.coroutines.runBlocking { themeStore.preference.first() }
        collectionSort = kotlinx.coroutines.runBlocking { sortStore.sort.first() }
        syncOverride = kotlinx.coroutines.runBlocking { syncModeStore.override.first() }
        servedSyncMode = kotlinx.coroutines.runBlocking { syncModeStore.served.first() }
        enableEdgeToEdge()
        // Server-driven config bootstrap: fetched at app start, cached in
        // memory by ConfigRepository. Base URL is a BuildConfig field.
        val authStore = AppIdentity.tokenStore(this)
        if (!BuildConfig.ALLOW_DEV_AUTH && authStore.load() == null) {
            val authClient = AuthenticationClient(BuildConfig.SERVER_BASE_URL, authStore)
            // Sign in, sign up with an invite code, and the two emailed links (alpha plan M4.1).
            val accountClient = com.comicgrader.app.auth.AccountClient(BuildConfig.SERVER_BASE_URL, authStore)
            val notice = intent?.getStringExtra(com.comicgrader.app.auth.LocalAccountData.NOTICE_EXTRA)
            // Sign in with Apple's hand-off (M5b): the verifier of the attempt in progress survives only in the
            // saved state; a return delivered to a fresh start is read once here, later ones in onNewIntent.
            pendingHandoffVerifier = savedInstanceState?.getString(HANDOFF_VERIFIER_KEY)
            if (savedInstanceState == null) takeSignInReturn(intent)
            suspend fun deviceId() = IdentityRepository.fromContext(this@MainActivity).getOrCreateInstallId()
            // The phone's data belongs to one account at a time: a different account clears the
            // previous one's first, then the app starts again with nothing of it in memory.
            suspend fun finishSignIn(tokens: com.comicgrader.app.auth.StoredAuthTokens) {
                val cleared = kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.IO) {
                    com.comicgrader.app.auth.LocalAccountData.forContext(this@MainActivity).claimFor(tokens.subject)
                }
                if (cleared) com.comicgrader.app.auth.LocalAccountData.restartApp(this@MainActivity) else recreate()
            }
            val google = com.comicgrader.app.auth.GoogleCredentialSignIn(this)
            val providerHost = object : com.comicgrader.app.ui.auth.ProviderSignInHost {
                override suspend fun googleToken(clientId: String) = google.token(clientId)

                override fun startApple() = openSignInHandoff(com.comicgrader.app.auth.Providers.APPLE)

                override suspend fun send(
                    attempt: com.comicgrader.app.auth.ProviderAttempt,
                    signUp: com.comicgrader.app.auth.ProviderSignUp?,
                ): com.comicgrader.app.auth.ProviderOutcome {
                    val outcome = when (attempt) {
                        is com.comicgrader.app.auth.ProviderAttempt.Google -> authClient.signInWithProvider(
                            com.comicgrader.app.auth.Providers.GOOGLE, attempt.idToken, attempt.nonce, deviceId(), signUp)
                        is com.comicgrader.app.auth.ProviderAttempt.Handoff ->
                            authClient.redeemHandoff(attempt.code, attempt.verifier, deviceId(), signUp)
                    }
                    if (outcome is com.comicgrader.app.auth.ProviderOutcome.SignedIn) finishSignIn(outcome.tokens)
                    return outcome
                }
            }
            setContent {
                ComicGraderTheme(themePreference = themePreference) {
                    com.comicgrader.app.ui.theme.ApplySystemBars(this@MainActivity, dark = androidx.compose.material3.MaterialTheme.colorScheme.background.luminance() < 0.5f)
                    com.comicgrader.app.ui.auth.SignedOutFlow(
                        account = accountClient,
                        onSignIn = { email, password ->
                            finishSignIn(authClient.login(email, password, deviceId()))
                        },
                        notice = notice,
                        providers = providerHost,
                        handoffReturn = handoffReturn,
                        handoffError = handoffError,
                        onHandoffConsumed = { handoffReturn = null; handoffError = null },
                    )
                }
            }
            return
        }

        signedInAtStart = true
        // A phone signed in before the account guard records its account now (alpha plan M4, 13 Nov).
        authStore.load()?.subject?.let { com.comicgrader.app.auth.LocalAccountData.forContext(this).adopt(it) }
        // Debug keeps its local X-User-Id identity. Release uses only the
        // Keystore-backed bearer provider and a serialized refresh-on-401
        // authenticator.
        val identityProvider = AppIdentity.provider(this)
        val authenticator = AppIdentity.authenticator(this, BuildConfig.SERVER_BASE_URL)
        val networkTelemetry = com.comicgrader.app.telemetry.NetworkTelemetry.fromContext(this)
        // Settings (alpha plan M4.1). Deletion and sign-out everywhere carry the token themselves and refresh
        // it when it has run out, so a wrong password is never retried as a sign-in; the plan and the email
        // choice go through the app's signed-in client.
        val signOutAuthClient = AuthenticationClient(BuildConfig.SERVER_BASE_URL, authStore)
        val accountClient = com.comicgrader.app.auth.AccountClient(
            BuildConfig.SERVER_BASE_URL, authStore, refresh = signOutAuthClient::refreshBlocking,
            signedIn = NetworkModule.okHttp(identityProvider, authenticator, networkTelemetry),
        )
        val api = NetworkModule.api(
            BuildConfig.SERVER_BASE_URL,
            NetworkModule.okHttp(identityProvider, authenticator, networkTelemetry),
        )
        // A comic's result and History, from the routes the web uses (alpha plan M4.2).
        val resultClient = com.comicgrader.app.results.ResultClient(
            BuildConfig.SERVER_BASE_URL,
            NetworkModule.okHttp(identityProvider, authenticator, networkTelemetry),
        )
        // Grade ready (alpha plan M4.4): look for comics that finished while the app was closed, and keep
        // looking while any is being assessed. A tapped notification names the comic to open.
        com.comicgrader.app.results.ReadyCheck.start(this)
        val openFromNotification = intent?.getStringExtra(com.comicgrader.app.results.ReadyCheck.OPEN_RESULT)
        // The served grade scale (short labels beside each grade). Best effort and cached on disk:
        // a failed fetch never blocks the app, the labels just stay absent until it succeeds.
        val gradeScaleRepository = com.comicgrader.app.grade.GradeScaleRepository(
            api = NetworkModule.retrofit(
                BuildConfig.SERVER_BASE_URL,
                NetworkModule.okHttp(identityProvider, authenticator, networkTelemetry),
            ).create(com.comicgrader.app.network.GradeScaleApi::class.java),
            cacheFile = java.io.File(filesDir, "grade_scale.json"),
        )
        // The node's collection, cached on this device (only read when the sync mode is not Off).
        val collectionDb = com.comicgrader.app.collection.sync.SyncedCollectionDb(this)
        val collectionSyncer = com.comicgrader.app.collection.sync.CollectionSyncer(
            api = NetworkModule.retrofit(
                BuildConfig.SERVER_BASE_URL,
                NetworkModule.okHttp(identityProvider, authenticator, networkTelemetry),
            ).create(com.comicgrader.app.collection.sync.CollectionChangesApi::class.java),
            db = collectionDb,
            // One account's cache is never shown to the next: it is wiped on sign-out or when the account changes.
            owner = { runCatching { identityProvider.userId() }.getOrNull() },
        )
        // Asks the node which mode this account is in (best effort; the last answer is kept for offline starts).
        val syncModeRepository = com.comicgrader.app.collection.sync.CollectionSyncModeRepository(
            api = NetworkModule.retrofit(
                BuildConfig.SERVER_BASE_URL,
                NetworkModule.okHttp(identityProvider, authenticator, networkTelemetry),
            ).create(com.comicgrader.app.collection.sync.CollectionSyncModeApi::class.java),
            store = syncModeStore,
        )
        lifecycleScope.launch { servedSyncMode = syncModeRepository.refresh() }
        // Changes made on the phone: applied to the cache at once, queued, and sent to the node (Full mode).
        val collectionWriter = com.comicgrader.app.collection.sync.CollectionWriter(
            db = collectionDb,
            api = NetworkModule.retrofit(
                BuildConfig.SERVER_BASE_URL,
                NetworkModule.okHttp(identityProvider, authenticator, networkTelemetry),
            ).create(com.comicgrader.app.collection.sync.CollectionOpsApi::class.java),
        )
        val collectionCoordinator = com.comicgrader.app.collection.sync.CollectionSyncCoordinator(collectionWriter, collectionSyncer)
        // The wantlist (alpha plan M4.5): collection rows in state "wishlist", added through the server.
        val wantlist = com.comicgrader.app.collection.sync.WantlistRepository(
            db = collectionDb,
            writer = collectionWriter,
            api = NetworkModule.retrofit(
                BuildConfig.SERVER_BASE_URL,
                NetworkModule.okHttp(identityProvider, authenticator, networkTelemetry),
            ).create(com.comicgrader.app.collection.sync.WantlistApi::class.java),
        )
        // PriceCharting values on the book page (15 Nov), the routes the web's card uses; picking the comic stays on the web.
        val marketValues = com.comicgrader.app.collection.sync.MarketValueRepository(
            NetworkModule.retrofit(
                BuildConfig.SERVER_BASE_URL,
                NetworkModule.okHttp(identityProvider, authenticator, networkTelemetry),
            ).create(com.comicgrader.app.collection.sync.MarketValueApi::class.java),
        )
        // One time, in Full mode: moves what this phone saved before sync existed onto the node's collection (the old file is backed up, never removed).
        val migrationRunner = com.comicgrader.app.collection.sync.LocalCollectionMigrationRunner(
            local = com.comicgrader.app.collection.CollectionStore.fromContext(this),
            localFile = java.io.File(filesDir, "collection.json"),
            db = collectionDb,
            writer = collectionWriter,
        )
        // Keep bootstrap and capture on the same repository after an Activity
        // recreation; a retained bootstrap VM must not refresh an orphaned copy.
        val bootstrapViewModel = ViewModelProvider(this, viewModelFactory {
            initializer { ConfigBootstrapViewModel(ConfigRepository(api)) }
        })[ConfigBootstrapViewModel::class.java]
        val configRepository = bootstrapViewModel.repository
        val recoveryApi = NetworkModule.retrofit(
            BuildConfig.SERVER_BASE_URL,
            NetworkModule.okHttp(identityProvider, authenticator, networkTelemetry),
        ).create(com.comicgrader.app.network.CaptureRecoveryApi::class.java)
        // Ticket 06 wiring: session repo feeds the capture screen. Real
        // navigation arrives later; this is a debug affordance.
        val sessionRepository = com.comicgrader.app.session.ScanSessionRepository()
        val preSubmissionScanStore = com.comicgrader.app.session.PreSubmissionScanStore.fromContext(this)
        val acquisitionTelemetry = com.comicgrader.app.telemetry.AcquisitionTelemetryRecorder(
            preSubmissionScanStore,
            com.comicgrader.app.telemetry.AcquisitionEventStore.fromContext(this),
        )
        // Ticket 08 wiring: job submit + progress polling, reachable from the
        // config debug screen until real navigation lands.
        val jobController = com.comicgrader.app.jobs.GradingJobController(
            api,
            com.comicgrader.app.jobs.SubmissionRecordStore.fromContext(this),
        )
        // WO-G P1-3: app-side observer for the WorkManager submission leg.
        // Reads the worker's output-data job id (falling back to the id the
        // worker persisted in PendingSubmissionStore for process-death
        // recovery) and hands it to GradingJobController.track().
        val pendingSubmissionStore =
            com.comicgrader.app.resilience.PendingSubmissionStore.fromContext(this)
        // Independent source for the pre-enqueue crash window.  It is read
        // only during launch reconciliation; no old capture is restored or
        // enqueued from this ledger.
        val captureSubmissionLinkStore =
            com.comicgrader.app.jobs.CaptureSubmissionLinkStore.fromContext(this)
        val observer = com.comicgrader.app.jobs.SubmissionJobObserver(
            workManager = androidx.work.WorkManager.getInstance(this@MainActivity),
            jobController = jobController,
            jobIdLookup = { recordName -> pendingSubmissionStore.jobIdOf(recordName) },
        )
        // WO-F finding 2: production submit path. The upload leg goes through
        // WorkManagerUploadCarrier.capture, which uploads to the capture archive
        // (/capture-submissions, CaptureUploadUseCase), with per-scan record ids
        // from ScanRecordIdAllocator and slot files persisted via
        // PendingUploadFileStore. GradingJobController stays only for polling an
        // already-known job id. Created inside composition (remember) below.
        setContent {
            val gradeScale by gradeScaleRepository.scale.collectAsState()
            androidx.compose.runtime.LaunchedEffect(gradeScaleRepository) { gradeScaleRepository.refresh() }
            ComicGraderTheme(themePreference = themePreference, gradeScale = gradeScale) {
                // WO-F finding 2: durable submission coordinator, one per
                // activity lifetime (remember), wired to the capture-archive
                // upload carrier.
                val submissionCoordinator = remember {
                    com.comicgrader.app.jobs.ScanSubmissionCoordinator.production(
                        this@MainActivity,
                        com.comicgrader.app.upload.WorkManagerUploadCarrier.capture(
                            BuildConfig.SERVER_BASE_URL,
                            NetworkModule.uploadHttp(
                                identityProvider,
                                authenticator,
                                networkTelemetry,
                            ),
                        )(this@MainActivity),
                    )
                }
                // WO-C finding 1: config is fetched once per lifecycle start
                // (ON_START), not never. ConfigBootstrapViewModel owns the
                // call so the trigger is unit-testable.
                val lifecycleOwner = LocalLifecycleOwner.current
                androidx.compose.runtime.DisposableEffect(lifecycleOwner, bootstrapViewModel) {
                    val observer = LifecycleEventObserver { _, event ->
                        if (event == Lifecycle.Event.ON_START) {
                            bootstrapViewModel.onLifecycleStart()
                        }
                    }
                    lifecycleOwner.lifecycle.addObserver(observer)
                    onDispose { lifecycleOwner.lifecycle.removeObserver(observer) }
                }
                var showConfigDebug by rememberSaveable { mutableStateOf(false) }
                // Settings > Account, Plan, Notifications or Permissions; null shows the Settings list.
                var settingsPage by rememberSaveable { mutableStateOf<com.comicgrader.app.ui.settings.SettingsPage?>(null) }
                var showCapture by rememberSaveable { mutableStateOf(false) }
                var showJobProgress by rememberSaveable { mutableStateOf(false) }
                var submissionInFlight by rememberSaveable { mutableStateOf(false) }
                var submissionMessage by rememberSaveable { mutableStateOf<String?>(null) }
                // Top-level navigation: Scan / Collection / Settings.
                var topDestination by rememberSaveable { mutableStateOf(TopDestination.SCAN) }
                // Collection sub-section: Dashboard / List / Wantlist / History.
                var collectionSection by rememberSaveable {
                    mutableStateOf(CollectionSection.DASHBOARD)
                }
                // History is reachable from both Scan and Collection; track
                // whether History is the active surface.
                var showHistory by rememberSaveable { mutableStateOf(openFromNotification != null) }
                // WO-D finding 7: one application-scoped, file-backed
                // CollectionStore created at activity level and passed down;
                // no UI site constructs a disposable in-memory store.
                val collectionStore = remember {
                    com.comicgrader.app.collection.CollectionStore.fromContext(this@MainActivity)
                }
                // Recently deleted: the store is plain (not observable), so every change bumps this
                // counter and the collection screens re-read it.
                var collectionRevision by remember { androidx.compose.runtime.mutableIntStateOf(0) }
                var showRecentlyDeleted by rememberSaveable { mutableStateOf(false) }
                // Saved comics the one-time migration set aside as lookalikes, for the person to settle.
                var showReview by rememberSaveable { mutableStateOf(false) }
                // One line under the Collection count when the synced list may be stale (offline, signed out).
                var syncNote by remember { mutableStateOf<String?>(null) }
                // What the node did not accept as made (for example a newer edit elsewhere won). Stays until dismissed,
                // so a later sync cannot wipe it before it is read.
                var writeNotice by remember { mutableStateOf<String?>(null) }
                // The last sync failure and the node's words for it, for Recently deleted's offline and error states.
                var lastSyncFailure by remember {
                    mutableStateOf<Pair<com.comicgrader.app.collection.sync.SyncFailure, String?>?>(null)
                }
                val syncScope = androidx.compose.runtime.rememberCoroutineScope()
                // Send what is waiting (Full mode), then pull what changed. The note says why the list may be out of date,
                // or what the node did not accept as made.
                val syncNow: suspend () -> Unit = {
                    val writes = collectionSyncMode.writesEnabled
                    var failure: com.comicgrader.app.collection.sync.SyncFailure? = null
                    var detail: String? = null
                    var notices = emptyList<com.comicgrader.app.collection.sync.WriteNotice>()
                    if (writes) {
                        val all = collectionCoordinator.syncAll()
                        failure = all.sendFailure
                        notices = all.notices
                        detail = (all.sent as? com.comicgrader.app.collection.sync.FlushResult.Failed)?.message
                        (all.pull as? com.comicgrader.app.collection.sync.SyncResult.Failed)?.let {
                            failure = failure ?: it.reason
                            detail = detail ?: it.message
                        }
                        if (failure == null) {
                            when (val moved = migrationRunner.run(pull = { collectionSyncer.sync() }, flush = { collectionWriter.flush() })) {
                                is com.comicgrader.app.collection.sync.MigrationOutcome.Done -> {
                                    val parts = listOfNotNull(
                                        moved.uploaded.takeIf { it > 0 }?.let { "Moved $it saved ${if (it == 1) "comic" else "comics"} to your collection" },
                                        moved.review.size.takeIf { it > 0 }?.let { "$it saved ${if (it == 1) "comic looks" else "comics look"} like ${if (it == 1) "one" else "ones"} already in your collection and ${if (it == 1) "was" else "were"} not moved" },
                                    )
                                    if (parts.isNotEmpty()) writeNotice = parts.joinToString(". ")
                                }
                                is com.comicgrader.app.collection.sync.MigrationOutcome.Failed -> writeNotice = moved.message
                                else -> Unit
                            }
                        }
                    } else {
                        (collectionSyncer.sync() as? com.comicgrader.app.collection.sync.SyncResult.Failed)?.let {
                            failure = it.reason
                            detail = it.message
                        }
                    }
                    lastSyncFailure = failure?.let { it to detail }
                    notices.firstOrNull()?.let { writeNotice = it.message }
                    // The node turned sync off for this account: take its word at once instead of waiting for a restart.
                    if (failure == com.comicgrader.app.collection.sync.SyncFailure.DISABLED) servedSyncMode = syncModeRepository.refresh()
                    syncNote = when (failure) {
                        null -> null
                        com.comicgrader.app.collection.sync.SyncFailure.DISABLED -> "Collection sync is turned off for this account"
                        com.comicgrader.app.collection.sync.SyncFailure.OFFLINE -> "Offline, showing your last sync"
                        com.comicgrader.app.collection.sync.SyncFailure.UNAUTHORIZED -> "Sign in again to refresh your collection"
                        else -> "Could not refresh, showing your last sync"
                    }
                    collectionRevision++
                }
                androidx.compose.runtime.LaunchedEffect(topDestination, collectionSection, collectionSyncMode) {
                    if (topDestination == TopDestination.COLLECTION) {
                        // Ask the node first, so a change of mode on its side applies when the user opens Collection.
                        val served = syncModeRepository.refresh()
                        if (served != servedSyncMode) servedSyncMode = served
                        if (collectionSyncMode.usesServerCollection) syncNow()
                    }
                }
                // The book page: the id of the comic being looked at (from a Collection card or a Dashboard row).
                var openItemId by rememberSaveable { mutableStateOf<String?>(null) }
                // The comic whose result is open, from History (alpha plan M4.2); null shows History itself.
                var openResultId by rememberSaveable { mutableStateOf(openFromNotification) }
                androidx.activity.compose.BackHandler(enabled = openItemId != null) { openItemId = null }
                androidx.activity.compose.BackHandler(enabled = showRecentlyDeleted && openItemId == null) { showRecentlyDeleted = false }
                androidx.activity.compose.BackHandler(enabled = showReview && openItemId == null) { showReview = false }
                val recoveryScope = androidx.compose.runtime.rememberCoroutineScope()
                // Keep one capture VM for the activity so a durably submitted
                // session can be consumed while the handoff screen is visible,
                // then reveal an already-fresh camera session.
                val captureViewModel: com.comicgrader.app.ui.capture.CaptureViewModel =
                    viewModel(
                        factory = viewModelFactory {
                            initializer {
                                com.comicgrader.app.ui.capture.CaptureViewModel(
                                    sessionRepository,
                                    configRepository,
                                    preSubmissionStore = preSubmissionScanStore,
                                    acquisitionTelemetry = acquisitionTelemetry,
                                    debugFrameEvidenceSink = if (BuildConfig.DEBUG) {
                                        { evidence ->
                                            println("capture-frame: ${evidence.toLogLine()}")
                                        }
                                    } else {
                                        null
                                    },
                                )
                            }
                        },
                    )
                val handoffViewModel: com.comicgrader.app.ui.progress.SubmissionHandoffViewModel =
                    viewModel(
                        factory = viewModelFactory {
                            initializer {
                                com.comicgrader.app.ui.progress.SubmissionHandoffViewModel(
                                    submitBlock = { request, onFilesSecured ->
                                        submissionCoordinator.submitScan(
                                            request = request,
                                            onFilesSecured = {
                                                check(captureViewModel.markFilesSecuredForSubmission()) {
                                                    "capture handoff evidence could not be secured"
                                                }
                                                onFilesSecured()
                                            },
                                        )
                                    },
                                    awaitSubmission = { observer.awaitOutcome(it) },
                                    observeSubmission = observer::observeOutcomes,
                                )
                            }
                        },
                    )
                val handoffState by handoffViewModel.uiState.collectAsState()
                val savedSubmissions by handoffViewModel.savedSubmissions.collectAsState()
                val pendingSubmissionCount = savedSubmissions.values.count {
                    it.outcome !is SubmissionObservation.Accepted
                }
                var showSavedSubmissions by rememberSaveable { mutableStateOf(false) }
                // Restore each record independently; a slow first upload cannot
                // prevent later terminal failures from becoming visible.
                androidx.compose.runtime.LaunchedEffect(handoffViewModel) {
                    try {
                        // Pending submissions remain recoverable even if the
                        // independent pre-enqueue ledger is corrupt.
                        handoffViewModel.restorePending(pendingSubmissionStore.pendingRecords())
                    } catch (cancelled: kotlinx.coroutines.CancellationException) {
                        throw cancelled
                    } catch (_: Exception) {
                        android.widget.Toast.makeText(this@MainActivity,
                            "Saved submissions could not be loaded. Keep your app data and reopen to check again.",
                            android.widget.Toast.LENGTH_LONG).show()
                    }
                    try {
                        handoffViewModel.restoreLinkedRecords(
                            captureSubmissionLinkStore.all().map { it.recordName },
                        )
                    } catch (cancelled: kotlinx.coroutines.CancellationException) {
                        throw cancelled
                    } catch (_: Exception) {
                        handoffViewModel.showRecoveryUnavailable(
                            "Capture recovery evidence is unreadable. Keep your app data and saved photos; do not submit them again.",
                        )
                    }
                }

                // Compute the contextual nav items for the active top
                // destination. Settings is always the trailing item (per the
                // PWA ContextualBottomNav.tsx).
                val navItems: List<ContextualNavItem> = remember(
                    topDestination, collectionSection, showHistory,
                ) {
                    navItemsFor(
                        topDestination = topDestination,
                        collectionSection = collectionSection,
                        showHistory = showHistory,
                        onScanClick = {
                            showSavedSubmissions = false
                            openItemId = null
                            openResultId = null
                            showJobProgress = false
                            showConfigDebug = false
                            topDestination = TopDestination.SCAN
                            showHistory = false
                            showCapture = false
                        },
                        onScanHistoryClick = {
                            showSavedSubmissions = false
                            openItemId = null
                            openResultId = null
                            showJobProgress = false
                            showConfigDebug = false
                            topDestination = TopDestination.SCAN
                            showCapture = false
                            showHistory = true
                        },
                        onCaptureClick = {
                            showSavedSubmissions = false
                            openItemId = null
                            openResultId = null
                            showJobProgress = false
                            showConfigDebug = false
                            topDestination = TopDestination.SCAN
                            showCapture = true
                            showHistory = false
                        },
                        onDashboardClick = {
                            showSavedSubmissions = false
                            openItemId = null
                            openResultId = null
                            showJobProgress = false
                            showConfigDebug = false
                            topDestination = TopDestination.COLLECTION
                            collectionSection = CollectionSection.DASHBOARD
                            showHistory = false
                        },
                        onCollectionListClick = {
                            showSavedSubmissions = false
                            openItemId = null
                            openResultId = null
                            showJobProgress = false
                            showConfigDebug = false
                            topDestination = TopDestination.COLLECTION
                            collectionSection = CollectionSection.LIST
                            showRecentlyDeleted = false
                            showHistory = false
                        },
                        onWantlistClick = {
                            showSavedSubmissions = false
                            openItemId = null
                            openResultId = null
                            showJobProgress = false
                            showConfigDebug = false
                            topDestination = TopDestination.COLLECTION
                            collectionSection = CollectionSection.WANTLIST
                            showHistory = false
                        },
                        onHistoryClick = {
                            showSavedSubmissions = false
                            openItemId = null
                            openResultId = null
                            showJobProgress = false
                            showConfigDebug = false
                            topDestination = TopDestination.COLLECTION
                            collectionSection = CollectionSection.HISTORY
                            showHistory = true
                        },
                        onSettingsClick = {
                            showSavedSubmissions = false
                            openItemId = null
                            openResultId = null
                            showJobProgress = false
                            showConfigDebug = false
                            topDestination = TopDestination.SETTINGS
                            settingsPage = null
                            showHistory = false
                        },
                    )
                }

                val capturing = topDestination == TopDestination.SCAN && showCapture
                // Light icons over the dark camera even when the app theme is light.
                com.comicgrader.app.ui.theme.ApplySystemBars(
                    this@MainActivity,
                    dark = capturing || androidx.compose.material3.MaterialTheme.colorScheme.background.luminance() < 0.5f,
                )
                Column(Modifier.fillMaxSize().background(androidx.compose.material3.MaterialTheme.colorScheme.background)) {
                    // The status bar takes the screen's colour, so content starts below it; the camera is full bleed.
                    Box(Modifier.weight(1f).then(if (capturing) Modifier else Modifier.statusBarsPadding())) {
                        when {
                            showSavedSubmissions -> {
                                com.comicgrader.app.ui.progress.SavedSubmissionsScreen(
                                    submissions = savedSubmissions.values.toList(),
                                    onCheckStatus = handoffViewModel::checkStatus,
                                    onBack = { showSavedSubmissions = false },
                                )
                            }
                            openResultId != null && (showHistory || topDestination == TopDestination.COLLECTION) -> {
                                com.comicgrader.app.ui.results.ResultHost(
                                    submissionId = openResultId!!,
                                    client = resultClient,
                                    onOpenWeb = ::openWeb,
                                    onBack = { openResultId = null },
                                )
                            }
                            showHistory -> {
                                com.comicgrader.app.ui.results.HistoryHost(client = resultClient, onOpen = { openResultId = it })
                            }

                            topDestination == TopDestination.SCAN && handoffState.visible -> {
                                com.comicgrader.app.ui.progress.SubmissionHandoffScreen(
                                    phase = handoffState.phase,
                                    canStartNext = handoffState.canStartNext,
                                    failureMessage = handoffState.failureMessage,
                                    captureSessionRecoveryBlocked = handoffState.captureSessionRecoveryBlocked,
                                    viewCount = handoffState.viewCount,
                                    onReviewSavedSubmission = if (
                                        handoffState.activeRecordName != null || savedSubmissions.isNotEmpty()
                                    ) {
                                        { showSavedSubmissions = true }
                                    } else null,
                                    onStartNext = {
                                        handoffViewModel.dismiss()
                                        showCapture = true
                                    },
                                )
                            }

                            topDestination == TopDestination.SCAN && showJobProgress -> {
                                // Result/recovery surface for a previously accepted
                                // job. New capture submissions use the non-blocking
                                // handoff screen and never require a second Submit.
                                com.comicgrader.app.ui.progress.JobProgressScreen(
                                    stateFlow = jobController.state,
                                    collection = collectionStore,
                                    resultContent = { _, submissionId ->
                                        if (submissionId != null) {
                                            com.comicgrader.app.ui.results.ResultHost(
                                                submissionId = submissionId,
                                                client = resultClient,
                                                onOpenWeb = ::openWeb,
                                                onBack = { showJobProgress = false },
                                            )
                                        } else {
                                            // An older server names no comic: History lists it, newest first.
                                            com.comicgrader.app.ui.results.HistoryHost(client = resultClient, onOpen = {
                                                showJobProgress = false
                                                showHistory = true
                                                openResultId = it
                                            })
                                        }
                                    },
                                    submissionInFlight = submissionInFlight,
                                    submissionMessage = submissionMessage,
                                    onRecovery = { error ->
                                        if (!submissionInFlight) {
                                            submissionInFlight = true
                                            submissionMessage = null
                                            try {
                                                val child = recoveryApi.retryJob(error.jobId, requireNotNull(error.failure).retryRequest())
                                                jobController.track(child.jobId)
                                            } catch (cancelled: kotlinx.coroutines.CancellationException) {
                                                throw cancelled
                                            } catch (_: Exception) {
                                                submissionMessage = "Retry was not confirmed. Your photos are saved; use Resume last submission to check before trying again."
                                            } finally {
                                                submissionInFlight = false
                                            }
                                        }
                                    },
                                )
                            }

                            topDestination == TopDestination.SETTINGS && showConfigDebug -> ConfigDebugScreen(
                                stateFlow = configRepository.state,
                                onRefresh = { bootstrapViewModel.refreshNow() },
                                onOpenJobProgress = {
                                    showConfigDebug = false
                                    showCapture = false
                                    showHistory = false
                                    topDestination = TopDestination.SCAN
                                    showJobProgress = true
                                },
                            )

                            topDestination == TopDestination.SCAN && showCapture -> {
                              // The viewfinder stays dark in the light theme (DESIGN.md decision, 2026-10-08).
                              ComicGraderTheme(darkTheme = true) {
                                var submitUnavailable by remember { mutableStateOf(false) }
                                com.comicgrader.app.ui.capture.CaptureScreen(
                                    viewModel = captureViewModel,
                                    onSubmit = {
                                        // The retained capture VM owns both
                                        // the Ready session and its exact
                                        // durable file bindings. This remains
                                        // valid across Activity recreation.
                                        val snapshot = captureViewModel.submissionSnapshot()
                                        if (snapshot == null || submissionInFlight ||
                                            handoffState.submissionInFlight
                                        ) {
                                            submitUnavailable = true
                                        } else {
                                            submitUnavailable = false
                                            askForNotificationsOnce()
                                            handoffViewModel.submit(
                                                request = snapshot.toCoordinatorRequest(),
                                                consumeSubmittedSession = captureViewModel
                                                    ::consumeSubmittedSessionAndStartNext,
                                                beginNewScan = submissionCoordinator::beginNewScan,
                                            )
                                        }
                                    },
                                )
                                if (submitUnavailable) {
                                    androidx.compose.material3.Text(
                                        "This scan is not ready to submit yet.",
                                    )
                                }
                              }
                            }

                            topDestination == TopDestination.SETTINGS && settingsPage != null -> {
                                com.comicgrader.app.ui.settings.SettingsSubPage(
                                    page = settingsPage!!,
                                    account = accountClient,
                                    email = authStore.load()?.email,
                                    // Signing out keeps the phone's data; only deletion clears it (Robert, 13 Nov).
                                    onSignOut = {
                                        signOutAuthClient.logout()
                                        recreate()
                                    },
                                    onSignedOutEverywhere = { message ->
                                        AppIdentity.tokenStore(this@MainActivity).clear()
                                        com.comicgrader.app.auth.LocalAccountData.restartApp(this@MainActivity, message)
                                    },
                                    onDeleted = { message -> recoveryScope.launch { forgetAccount(message) } },
                                    permissions = ::currentPermissions,
                                    onOpenAppSettings = ::openAppSettings,
                                    onBack = { settingsPage = null },
                                )
                            }

                            topDestination == TopDestination.SETTINGS -> {
                                SettingsScreen(
                                    onAccountClick = { settingsPage = com.comicgrader.app.ui.settings.SettingsPage.ACCOUNT },
                                    onEntitlementClick = { settingsPage = com.comicgrader.app.ui.settings.SettingsPage.PLAN },
                                    onNotificationsClick = { settingsPage = com.comicgrader.app.ui.settings.SettingsPage.NOTIFICATIONS },
                                    onPermissionsClick = { settingsPage = com.comicgrader.app.ui.settings.SettingsPage.PERMISSIONS },
                                    onPermissionsLongPress = if (BuildConfig.DEBUG) {
                                        { showConfigDebug = true }
                                    } else null,
                                    themePreference = themePreference,
                                    onThemePreferenceChange = { choice ->
                                        themePreference = choice
                                        recoveryScope.launch { themeStore.set(choice) }
                                    },
                                    // Debug builds only: the node decides the mode; a debug build may override it to test.
                                    showCollectionSync = BuildConfig.DEBUG,
                                    collectionSyncOverride = syncOverride,
                                    onCollectionSyncOverrideChange = { choice ->
                                        syncOverride = choice
                                        recoveryScope.launch { syncModeStore.setOverride(choice) }
                                    },
                                )
                            }

                            topDestination == TopDestination.COLLECTION -> {
                                when (collectionSection) {
                                    CollectionSection.DASHBOARD, CollectionSection.LIST -> {
                                        // Reading the revision makes this re-read the store after every change.
                                        @Suppress("UNUSED_VARIABLE") val revision = collectionRevision
                                        val synced = collectionSyncMode.usesServerCollection
                                        val readOnly = collectionSyncMode.screensReadOnly
                                        val writes = collectionSyncMode.writesEnabled
                                        val pendingChanges = remember(collectionRevision) { collectionWriter.pendingCount() }
                                        // A change made on the phone shows at once and is sent in the background.
                                        fun changed() {
                                            collectionRevision++
                                            if (writes) syncScope.launch { syncNow() }
                                        }
                                        val liveItems = remember(collectionRevision, collectionSyncMode) {
                                            if (synced) {
                                                collectionDb.items(com.comicgrader.app.collection.sync.SyncedSort.NEWEST)
                                                    .map { it.toCollectionItem() }
                                            } else collectionStore.items()
                                        }
                                        val deletedItems = remember(collectionRevision, collectionSyncMode) {
                                            if (synced) collectionDb.deleted().map { it.toCollectionItem() } else collectionStore.deleted()
                                        }
                                        val sortOptions = if (synced) {
                                            com.comicgrader.app.collection.CollectionSort.SYNCED_OPTIONS
                                        } else com.comicgrader.app.collection.CollectionSort.LOCAL_OPTIONS
                                        val shownSort = if (collectionSort in sortOptions) collectionSort else com.comicgrader.app.collection.CollectionSort.DEFAULT
                                        val opened = openItemId?.let { id ->
                                            (liveItems + deletedItems).firstOrNull { it.id == id }
                                        }
                                        if (opened != null) {
                                            com.comicgrader.app.ui.collection.CollectionDetailScreen(
                                                item = opened,
                                                onBack = { openItemId = null },
                                                onDelete = {
                                                    if (writes) collectionWriter.delete(listOf(opened.id)) else collectionStore.delete(listOf(opened.id))
                                                    changed()
                                                },
                                                onUndoDelete = {
                                                    if (writes) collectionWriter.restore(listOf(opened.id)) else collectionStore.restore(listOf(opened.id))
                                                    changed()
                                                },
                                                readOnly = readOnly,
                                                onEdit = if (writes) {
                                                    { fields -> collectionWriter.edit(opened.id, fields); changed() }
                                                } else null,
                                                marketValues = marketValues,
                                            )
                                        } else if (collectionSection == CollectionSection.DASHBOARD) {
                                            com.comicgrader.app.ui.collection.CollectionDashboardScreen(
                                                items = liveItems,
                                                onOpenItem = { openItemId = it },
                                                marketValues = marketValues,
                                            )
                                        } else if (showReview && writes) {
                                            val reviewEntries = remember(collectionRevision) { migrationRunner.reviewEntries() }
                                            com.comicgrader.app.ui.collection.MigrationReviewScreen(
                                                entries = reviewEntries,
                                                onSame = { localId, serverId -> migrationRunner.resolveSame(localId, serverId); changed() },
                                                onSeparate = { localId -> migrationRunner.resolveSeparate(localId); changed() },
                                                onBack = { showReview = false },
                                            )
                                        } else if (showRecentlyDeleted) {
                                            com.comicgrader.app.ui.collection.RecentlyDeletedScreen(
                                                items = deletedItems,
                                                nowEpochMs = System.currentTimeMillis(),
                                                onBack = { showRecentlyDeleted = false },
                                                onRestore = { ids ->
                                                    if (writes) collectionWriter.restore(ids) else collectionStore.restore(ids)
                                                    changed()
                                                },
                                                onPurge = { ids ->
                                                    if (writes) collectionWriter.purge(ids) else collectionStore.purge(ids)
                                                    changed()
                                                },
                                                onEmpty = {
                                                    if (writes) collectionWriter.empty() else collectionStore.empty()
                                                    changed()
                                                },
                                                readOnly = readOnly,
                                                status = if (synced) {
                                                    com.comicgrader.app.ui.collection.recentlyDeletedStatus(
                                                        lastSyncFailure?.first, lastSyncFailure?.second, collectionDb.lastSyncedEpochMs(),
                                                    )
                                                } else com.comicgrader.app.ui.collection.DeletedListStatus.Current,
                                                onRetry = { syncScope.launch { syncNow() } },
                                                note = if (synced) writeNotice else null,
                                                onDismissNote = if (synced && writeNotice != null) ({ writeNotice = null }) else null,
                                            )
                                        } else {
                                            com.comicgrader.app.ui.collection.CollectionListScreen(
                                                items = liveItems,
                                                deletedCount = deletedItems.size,
                                                onDelete = { ids ->
                                                    if (writes) collectionWriter.delete(ids) else collectionStore.delete(ids)
                                                    changed()
                                                },
                                                onUndoDelete = { ids ->
                                                    if (writes) collectionWriter.restore(ids) else collectionStore.restore(ids)
                                                    changed()
                                                },
                                                onOpenRecentlyDeleted = { showRecentlyDeleted = true },
                                                reviewCount = if (writes) remember(collectionRevision) { migrationRunner.reviewCount() } else 0,
                                                onOpenReview = { showReview = true },
                                                sort = shownSort,
                                                readOnly = readOnly,
                                                sortOptions = sortOptions,
                                                onDismissNote = if (synced && writeNotice != null) ({ writeNotice = null }) else null,
                                                syncNote = if (!synced) null else writeNotice ?: syncNote
                                                    ?: if (pendingChanges > 0) "$pendingChanges ${if (pendingChanges == 1) "change" else "changes"} waiting to sync" else null,
                                                onSortChange = { choice ->
                                                    collectionSort = choice
                                                    recoveryScope.launch { sortStore.set(choice) }
                                                },
                                                onOpenItem = { openItemId = it },
                                            )
                                        }
                                    }
                                    CollectionSection.WANTLIST -> {
                                        // Reading the revision makes this re-read the cache after every change.
                                        @Suppress("UNUSED_VARIABLE") val revision = collectionRevision
                                        val access = when {
                                            !collectionSyncMode.usesServerCollection -> com.comicgrader.app.ui.collection.WantlistAccess.SYNC_OFF
                                            collectionSyncMode.writesEnabled -> com.comicgrader.app.ui.collection.WantlistAccess.CHANGE
                                            else -> com.comicgrader.app.ui.collection.WantlistAccess.VIEW_ONLY
                                        }
                                        val wanted = remember(collectionRevision, collectionSyncMode) {
                                            if (collectionSyncMode.usesServerCollection) wantlist.wanted() else emptyList()
                                        }
                                        val pending = remember(collectionRevision) { collectionWriter.pendingCount() }
                                        fun changed() {
                                            collectionRevision++
                                            if (collectionSyncMode.writesEnabled) syncScope.launch { syncNow() }
                                        }
                                        com.comicgrader.app.ui.collection.WantlistScreen(
                                            items = wanted,
                                            access = access,
                                            syncNote = if (access == com.comicgrader.app.ui.collection.WantlistAccess.SYNC_OFF) null else writeNotice ?: syncNote
                                                ?: if (pending > 0) "$pending ${if (pending == 1) "change" else "changes"} waiting to sync" else null,
                                            onAdd = { input ->
                                                wantlist.add(input).also { if (it is com.comicgrader.app.collection.sync.WantlistAddResult.Added) changed() }
                                            },
                                            onRemove = { wantlist.remove(it); changed() },
                                            onUndoRemove = { wantlist.undoRemove(it); changed() },
                                            onHaveIt = { wantlist.haveIt(it); changed() },
                                            onSearch = { wantlist.search(it) },
                                        )
                                    }
                                    CollectionSection.HISTORY ->
                                        com.comicgrader.app.ui.results.HistoryHost(client = resultClient, onOpen = { openResultId = it })
                                }
                            }

                            else -> ScanPlaceholderScreen(
                                onResumeClick = {
                                    recoveryScope.launch {
                                        try {
                                            val latest = recoveryApi.latestJob().jobId
                                            if (latest != null) {
                                                showJobProgress = true
                                                jobController.track(latest)
                                            }
                                        } catch (cancelled: kotlinx.coroutines.CancellationException) {
                                            throw cancelled
                                        } catch (_: Exception) {
                                            android.widget.Toast.makeText(this@MainActivity, "Could not load the saved job. Check the connection and try again.", android.widget.Toast.LENGTH_LONG).show()
                                        }
                                    }
                                },
                                onCaptureClick = {
                                    showCapture = true
                                },
                                onRequestedRetakesClick = {
                                    startActivity(android.content.Intent(this@MainActivity, com.comicgrader.app.retake.RetakeActivity::class.java))
                                },
                            )
                        }
                    }
                    if (!showSavedSubmissions && pendingSubmissionCount > 0) {
                        androidx.compose.material3.TextButton(onClick = { showSavedSubmissions = true }, modifier = Modifier.fillMaxWidth()) {
                            androidx.compose.material3.Text("Review saved submissions ($pendingSubmissionCount)")
                        }
                    }
                    // Bottom nav: contextual, mirrors PWA ContextualBottomNav.
                    ContextualBottomNav(items = navItems)
                }
            }
        }
    }

    /**
     * A sign-in can end while the app is open: a refresh the server turns down clears it (for example an expired
     * refresh token). Coming back to the app then shows the sign-in screen instead of failing calls. The phone's
     * data stays: the owner did not choose to sign out, and unsent scans upload once they sign in again.
     */
    override fun onResume() {
        super.onResume()
        if (!BuildConfig.ALLOW_DEV_AUTH && signedInAtStart && AppIdentity.tokenStore(this).load() == null) {
            signedInAtStart = false
            recreate()
        }
    }

    private var signedInAtStart = false

    // Sign in with Apple's browser hand-off (M5b). The verifier exists only while an attempt is open: in memory and
    // this activity's saved state, never on disk, and it is dropped once its code has come back.
    private var pendingHandoffVerifier: String? = null
    private var handoffReturn by mutableStateOf<com.comicgrader.app.auth.ProviderAttempt.Handoff?>(null)
    private var handoffError by mutableStateOf<String?>(null)

    override fun onSaveInstanceState(outState: Bundle) {
        super.onSaveInstanceState(outState)
        pendingHandoffVerifier?.let { outState.putString(HANDOFF_VERIFIER_KEY, it) }
    }

    override fun onNewIntent(intent: android.content.Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        takeSignInReturn(intent)
    }

    /** Opens the web app's hand-off page in a Custom Tab with a fresh verifier's challenge. */
    private fun openSignInHandoff(provider: String) {
        val verifier = com.comicgrader.app.auth.ProviderHandoff.newVerifier()
        val page = android.net.Uri.parse(com.comicgrader.app.auth.ProviderHandoff.startUrl(
            BuildConfig.WEB_BASE_URL, provider, com.comicgrader.app.auth.ProviderHandoff.challenge(verifier),
            com.comicgrader.app.auth.ProviderHandoff.returnApp(BuildConfig.APPLICATION_ID),
        ))
        pendingHandoffVerifier = verifier
        try {
            androidx.browser.customtabs.CustomTabsIntent.Builder().setShowTitle(true).build().launchUrl(this, page)
        } catch (_: android.content.ActivityNotFoundException) {
            pendingHandoffVerifier = null
            handoffError = "No browser is set up on this phone, so this sign-in cannot open. Sign in another way."
        }
    }

    /** The hand-off page's return address, matched against the verifier of the attempt this activity opened. */
    private fun takeSignInReturn(intent: android.content.Intent?) {
        val code = com.comicgrader.app.auth.ProviderHandoff.returnCode(intent?.data?.toString(), BuildConfig.APPLICATION_ID)
            ?: return
        intent?.data = null
        val verifier = pendingHandoffVerifier
        pendingHandoffVerifier = null
        if (verifier == null) {
            handoffError = "That sign-in was not started here, or has expired. Try again."
        } else {
            handoffReturn = com.comicgrader.app.auth.ProviderAttempt.Handoff(code, verifier)
        }
    }

    /**
     * After the account is deleted: the phone forgets its photos, scans and collection copies, then starts
     * again at sign-in, showing [notice] there once.
     */
    private suspend fun forgetAccount(notice: String?) {
        AppIdentity.tokenStore(this).clear()
        kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.IO) {
            com.comicgrader.app.auth.LocalAccountData.forContext(this@MainActivity).wipe()
        }
        com.comicgrader.app.auth.LocalAccountData.restartApp(this, notice)
    }

    /** Settings > Permissions: whether the camera and (Android 13 and later) notifications are allowed. */
    private fun currentPermissions(): Pair<Boolean, Boolean?> {
        fun allowed(permission: String) = androidx.core.content.ContextCompat.checkSelfPermission(this, permission) ==
            android.content.pm.PackageManager.PERMISSION_GRANTED
        val notifications = if (android.os.Build.VERSION.SDK_INT >= 33) allowed(android.Manifest.permission.POST_NOTIFICATIONS) else null
        return allowed(android.Manifest.permission.CAMERA) to notifications
    }

    // Grade ready (alpha plan M4.4): the notification permission is asked for in context, at the first
    // submission, once; Settings > Permissions shows its state and links to the system settings.
    private val notificationAsk =
        registerForActivityResult(androidx.activity.result.contract.ActivityResultContracts.RequestPermission()) { }

    private fun askForNotificationsOnce() {
        if (android.os.Build.VERSION.SDK_INT < 33) return
        val permission = android.Manifest.permission.POST_NOTIFICATIONS
        if (androidx.core.content.ContextCompat.checkSelfPermission(this, permission) ==
            android.content.pm.PackageManager.PERMISSION_GRANTED) return
        val asked = getSharedPreferences("notification_ask", MODE_PRIVATE)
        if (asked.getBoolean("asked", false)) return
        asked.edit().putBoolean("asked", true).apply()
        notificationAsk.launch(permission)
    }

    /** A page of the web app (alpha plan decision 10): the audit, model-key set-up, reporting a problem. */
    private fun openWeb(path: String) {
        val page = android.net.Uri.parse(BuildConfig.WEB_BASE_URL + path)
        try {
            startActivity(android.content.Intent(android.content.Intent.ACTION_VIEW, page))
        } catch (_: android.content.ActivityNotFoundException) {
            android.widget.Toast.makeText(this, "No browser is set up on this phone. Open $page on a computer.", android.widget.Toast.LENGTH_LONG).show()
        }
    }

    /** The app's page in the system settings, where a permission said no to for good is turned back on. */
    private fun openAppSettings() {
        startActivity(android.content.Intent(android.provider.Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
            android.net.Uri.fromParts("package", packageName, null)))
    }
}

/** Top-level navigation destinations (mobile/CLAUDE.md). */
enum class TopDestination { SCAN, COLLECTION, SETTINGS }

/** Collection sub-sections (History and Wantlist live under Collection). */
enum class CollectionSection { DASHBOARD, LIST, WANTLIST, HISTORY }

/**
 * Builds the ContextualBottomNav item set for the active destination.
 * Collection follows the PWA section order. The native Scan section keeps a
 * Dashboard shortcut in place of the PWA-only Guides surface. Settings is
 * always the trailing item.
 */
private fun navItemsFor(
    topDestination: TopDestination,
    collectionSection: CollectionSection,
    showHistory: Boolean,
    onScanClick: () -> Unit,
    onScanHistoryClick: () -> Unit,
    onCaptureClick: () -> Unit,
    onDashboardClick: () -> Unit,
    onCollectionListClick: () -> Unit,
    onWantlistClick: () -> Unit,
    onHistoryClick: () -> Unit,
    onSettingsClick: () -> Unit,
): List<ContextualNavItem> = when (topDestination) {
    TopDestination.SCAN -> listOf(
        ContextualNavItem(
            label = "Capture",
            selected = !showHistory,
            onClick = onScanClick,
        ),
        ContextualNavItem(
            label = "History",
            selected = showHistory,
            onClick = onScanHistoryClick,
        ),
        ContextualNavItem(
            label = "Dashboard",
            selected = false,
            onClick = onDashboardClick,
        ),
        ContextualNavItem(
            label = "Settings",
            selected = false,
            onClick = onSettingsClick,
        ),
    )
    TopDestination.COLLECTION -> listOf(
        ContextualNavItem(
            label = "Dashboard",
            selected = collectionSection == CollectionSection.DASHBOARD && !showHistory,
            onClick = onDashboardClick,
        ),
        ContextualNavItem(
            label = "Collection",
            selected = collectionSection == CollectionSection.LIST && !showHistory,
            onClick = onCollectionListClick,
        ),
        ContextualNavItem(
            label = "Wantlist",
            selected = collectionSection == CollectionSection.WANTLIST && !showHistory,
            onClick = onWantlistClick,
        ),
        ContextualNavItem(
            label = "History",
            selected = showHistory,
            onClick = onHistoryClick,
        ),
        ContextualNavItem(
            label = "Settings",
            selected = false,
            onClick = onSettingsClick,
        ),
    )
    TopDestination.SETTINGS -> listOf(
        ContextualNavItem(
            label = "Dashboard",
            selected = false,
            onClick = onDashboardClick,
        ),
        ContextualNavItem(
            label = "Capture",
            selected = false,
            onClick = onCaptureClick,
        ),
        ContextualNavItem(
            label = "Settings",
            selected = true,
            onClick = onSettingsClick,
        ),
    )
}

// Scan destination. The placeholder offers the primary Scan (capture) action
// plus resume/retakes. Bottom nav is rendered by MainActivity via
// ContextualBottomNav; this screen no longer owns a bottomBar.

@Composable
fun ScanPlaceholderScreen(
    onCaptureClick: () -> Unit = {},
    onRequestedRetakesClick: () -> Unit = {},
    onResumeClick: (() -> Unit)? = null,
    modifier: Modifier = Modifier,
) {
    Column(
        modifier = modifier
            .fillMaxSize()
            .padding(16.dp),
        verticalArrangement = Arrangement.Center,
        horizontalAlignment = Alignment.CenterHorizontally,
    ) {
        androidx.compose.material3.Text("Scan", style = androidx.compose.material3.MaterialTheme.typography.headlineLarge)
        androidx.compose.material3.Text(
            "Standard comics only",
            style = androidx.compose.material3.MaterialTheme.typography.titleSmall,
            modifier = Modifier.padding(top = 16.dp),
        )
        androidx.compose.material3.Text(
            "This version grades single-issue comics. Omnibuses, hardcovers, trade paperbacks and magazines aren't supported yet and may get an unreliable grade.",
            style = androidx.compose.material3.MaterialTheme.typography.bodyMedium,
            textAlign = androidx.compose.ui.text.style.TextAlign.Center,
            modifier = Modifier.padding(top = 4.dp, bottom = 16.dp),
        )
        onResumeClick?.let { resume ->
            Button(onClick = resume) { androidx.compose.material3.Text("Resume last submission") }
        }
        Button(onClick = onCaptureClick) {
            androidx.compose.material3.Text("Capture")
        }
        Button(onClick = onRequestedRetakesClick) { androidx.compose.material3.Text("Requested retakes") }
    }
}

@Preview(showBackground = true)
@Composable
private fun ScanPlaceholderPreview() {
    ComicGraderTheme {
        ScanPlaceholderScreen()
    }
}

// WO-C finding 1: the production call site for ConfigRepository.refresh().
// One refresh per lifecycle ON_START (app cold start and each return from
// background), plus an explicit manual refresh from the debug screen.
// Extracted from MainActivity so the trigger is unit-testable without an
// Activity or Compose host.
class ConfigBootstrapViewModel(
    val repository: com.comicgrader.app.config.ConfigRepository,
) : ViewModel() {

    /**
     * Called on every lifecycle ON_START. Each start triggers exactly one
     * [com.comicgrader.app.config.ConfigRepository.refresh].
     */
    fun onLifecycleStart() {
        viewModelScope.launch { repository.refresh() }
    }

    /** Manual refresh from the config debug screen. */
    fun refreshNow() {
        viewModelScope.launch { repository.refresh() }
    }
}
