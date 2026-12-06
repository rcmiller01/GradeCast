# WO-H Verification Note

Scope: seven P1 defects from the installed-build review of the Comic Grader
Android app, plus the assigned P2s. All work confined to `mobile/android/`.

Exit status: full unit suite green from a clean build
(`./gradlew clean` then `:app:testDebugUnitTest`: 46 JUnit XML files,
251 tests, 0 failures, 0 errors, 6 skipped; skips are the two live vertical
slices that self-disable without their dev marker files).
`./gradlew :app:assembleDebug :app:assembleRelease` both succeed from clean.

## P1-1 WorkManager cannot instantiate SubmissionWorker

Defect: no production WorkerFactory was registered anywhere. WorkManager's
default factory tried to reflectively construct SubmissionWorker through a
zero-arg constructor and threw NoSuchMethodException, so queued submissions
never ran.

Fix:
- `resilience/SubmissionWorkerFactory.kt` (new): WorkerFactory resolving the
  real worker constructor, plus `ProductionSubmissionGraph`, the
  application-scoped engine graph.
- `ComicGraderApp.kt` (new): Application implements Configuration.Provider and
  registers the factory; manifest removes WorkManager's default startup
  initializer and sets `android:name=".ComicGraderApp"`.

Tests (`SubmissionWorkerFactoryTest`):
- factory resolves SubmissionWorker through the TestListenableWorkerBuilder
  path (no reflective fallback);
- REAL enqueue path: `WorkManager.getInstance(context).enqueueUniqueWork`
  exactly as the carrier enqueues, driven to SUCCEEDED by the test driver with
  a MockWebServer backend; asserts POST /grading-pipeline/grade was reached
  and pending state cleared. No custom factory is used for coverage.

## P1-2 JsonNull becomes grade "null"

Fix (`ui/results/AuditModels.kt`): JSON null is treated as absent in every
scalar helper (str/double/int/boolean); gradeStr is now nullable so the real
pending_audit projection parses to a present result with a NULL grade;
`grading_status` and `audit_lock_required` are modeled from the served
payload; `hasUsableGrade` gates acceptance. `AuditScreen.kt` renders an
explicit "Grade pending" explanatory state and disables Accept ("Grade
required before saving") until a usable numeric grade exists.

Fixture: `audit_pending_audit_projected.json` generated through the backend's
own GradeReport serializer via
`fixtures/generate_pending_audit_fixture.py` (run with impressable-node venv;
output: status=pending_audit, grade=None, lock_required=True).

Tests (`AuditPendingAuditTest`): null grade parses to null (never the literal
string), pending-audit flags modeled, complete fixture remains usable, screen
shows pending wording with Accept disabled and nothing saved to Collection.

## P1-3 missing accepted files silently skipped

Fix (`upload/GradingPipelineUploader.kt`, `PipelineUploadErrors.kt`): every
accepted slot maps to an outcome; a slot without a nonempty existing file is
a typed `InvalidFile` failure. `PipelineUploadRunResult` now carries the
expected slot set and reports success only on exact slot-set equality AND all
uploads succeeded. Partial sets never report success.

Tests (`GradingPipelineUploaderTest`): missing file fails closed with typed
InvalidFile while other slots upload; partial set never succeeds even with
clean uploads; exact-set success case.

## P1-4 wrong default plan

Fix (`ui/capture/CaptureViewModel.kt`): removed the first-served provisional
rule entirely (it picked audit_single_v1 purely because plans are served
alphabetically). With no server-served entitlement-aware default, capture is
held fail-closed: `planSelectionRequired` state, shutter disabled, served
non-deprecated plans offered through `selectPlan()` as explicit server-driven
user choice. A session that already owns a plan is never overridden.
`CaptureScreen.kt` renders the explanatory hold and plan picker.

Live slice: `WogVerticalSliceE2ETest` now exercises this same production
decision path (asserts capture is HELD when plans are served, then starts via
`selectPlan`) instead of calling repository.start directly.

Tests (`CaptureViewModelTest.planSelectionFailsClosedAndRequiresExplicitServerPlanChoice`):
alphabetically-first audit_single_v1 is not auto-picked, deprecated plans are
not offered, unknown names are refused, explicit choice releases the hold.

## P1-5 slab auto-switch disconnected from durability

Fix:
- The carrier's engine had no session repository, so effective_plan /
  intake_classification_blocked pins died with the process. The switch is now
  represented durably: `PendingUploadFileStore` manifests carry
  effectivePlanName / intakeClassificationBlocked / pendingViewId
  (`recordOutcome` / `loadOutcome`); the uploader surfaces observed pins
  through PipelineUploadRunResult -> UploadSeamResult; the engine persists
  them into the record manifest after upload.
- On retry (fresh engine instance, post process death) the engine adopts the
  PERSISTED effective plan and updates the remaining slot contract from the
  persisted switch via the server catalog; intake-blocked records fail closed
  into NotYetSubmitted.

Test (`DurableSlabSwitchCarrierTest`): drives the ACTUAL production carrier
path: WorkManagerUploadCarrier.canonical enqueueSubmission -> real
SubmissionWorker resolved by the production factory class -> engine. First
pass observes effective_plan=slab_v1 then fails at /grade; asserts the switch
is persisted in the manifest; a fresh engine retry declares slab_v1 on the
wire and uploads the persisted contract's slots.

## P1-6 transient poll kills tracking

Fix (`jobs/GradingJobController.kt`, `GradingJobModels.kt`): track() retries
transient trouble (IOException incl. read timeouts, 5xx) inside an explicit
`JobProgressState.Reconnecting` state with exponential backoff; a successful
poll resets the budget; terminal only on bound exhaustion or definitive 4xx
(404 JobNotFound unchanged).

Tests (`GradingJobPollRetryTest`), driven through the observer call path
MainActivity uses (SubmissionJobObserver.awaitJobIdAndTrack -> track):
disconnect+reset then Complete; 503/502 then Complete; Reconnecting surfaced
with attempt number; bound exhaustion terminates Failed after exactly
initial + limit polls; 404 stays terminal with a single request.

## P1-7 unusable APK config

Fix:
- `app/build.gradle.kts`: SERVER_BASE_URL moved per build type. Debug keeps
  http://10.0.2.2:5030/; release gets an HTTPS placeholder endpoint constant
  (https://api.comicgrader.invalid/, deliberately non-resolvable),
  TODO(release-config).
- Debug-only network security config (`app/src/debug/res/xml/`) permits
  cleartext only to 10.0.2.2/localhost/127.0.0.1; main (release baseline)
  config forbids cleartext everywhere; main manifest references it.
- Identity: `auth/AppIdentity.kt` picks DevIdentityProvider for debug and a
  fail-closed ReleaseIdentityStub (TODO(release-config)) for release; MainActivity
  wires through AppIdentity.

Verified from clean: assembleDebug and assembleRelease succeed; merged debug
manifest carries ComicGraderApp + networkSecurityConfig; release BuildConfig
carries the HTTPS placeholder, debug the emulator host; debug APK binary NSC
contains the cleartext domain exceptions.

## P2s

- HistoryStore wiring: the engine records FAILED/BLOCKED rows keyed by the
  durable record id; the delivered row is recorded from the real submission
  path in MainActivity when tracking lands Complete (grade parsed from the
  served payload).
- Capture output moved from cacheDir to filesDir/captures
  (CaptureScreen); after confirmed submission the engine deletes each uploaded
  still and clears the durable manifest (`cleanupSubmittedFiles`),
  eviction-proof and leak-free.
- setForeground(getForegroundInfo()) at doWork start in SubmissionWorker,
  best-effort so tests never fail on promotion.
- Camera binding exceptions are surfaced: CaptureScreen routes bindToLifecycle
  failures into viewModel.onCameraBindingFailed, producing the explicit
  detector-unavailable/manual-shutter state instead of a permanently dead
  shutter.
- Startup recovery: PendingSubmissionStore.pendingRecords() enumerates
  NotYetSubmitted records with persisted job ids; MainActivity reattaches
  polling at launch (jobController.track or observer.awaitJobIdAndTrack).

## Suite evidence

- `./gradlew clean` then `:app:assembleDebug :app:assembleRelease`: BUILD
  SUCCESSFUL, 86 tasks executed.
- `./gradlew :app:testDebugUnitTest` from clean: BUILD SUCCESSFUL.
- JUnit XML counts: 46 files, tests=251, failures=0, errors=0, skipped=6
  (live slices gated on dev markers).
