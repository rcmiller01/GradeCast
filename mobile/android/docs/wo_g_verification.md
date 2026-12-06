# WO-G Verification Note

Closes the four P1 findings from Robert's review. Scope: mobile/android/ only.
All work additive to MainActivity where possible. Full suite green before any
part declared done.

## P1-1: submission request loses session truth

Fix: `jobs/SessionSubmission.kt` (new). `sessionSubmissionSnapshot()` builds a
`ScanSubmissionCoordinator.Request` ONLY from a `ReadyToSubmit` session state:
accepted slot ids come from the session's accepted slot states, and
`slotPlan` is the session's EFFECTIVE plan name (correct after a slab auto
switch). Non-ready sessions return null, so submission is unavailable and that
state is surfaced instead of submitting garbage. `Request.slotPlan` already
existed and is now actually populated.

MainActivity collects session truth (`readyToSubmit`, accepted slot ids,
effective plan name) from the CaptureViewModel UI state and builds the request
in the JobProgressScreen submit path only when the session is ready; otherwise
it refuses to enqueue.

Tests: `jobs/SessionSubmissionRequestTest.kt` covers fixture ReadyToSubmit
sessions (effective plan differs from declared, stray file keys filtered),
Capturing rejection, BlockedPendingFormatConfirmation rejection, blank comic
id, and partial acceptance.

## P1-2: capture has no completion action

Fix: `CaptureContent` gains an Accept action for the selected Captured slot
(enabled only then) wired to `viewModel.acceptSelected()`, plus a Submit
action rendered ONLY when `uiState.readyToSubmit`. It invokes the new
`onSubmit` callback parameter; `CaptureScreen` threads it through and
MainActivity routes it to job progress (where the comic id is confirmed and
the P1-1 coordinator path enqueues). Hardware-free compose tests cover both.

Tests: additions in `CaptureScreenTest.kt`: accept visible/enabled/fires,
accept disabled for Accepted slots, submit hidden until ready then fires,
plus detector banner test (P1-4).

## P1-3: worker discards the job ID

Fix chain:

- `resilience/SubmissionWorker.kt`: on `Outcome.Submitted`, returns
  `Result.success(workDataOf(KEY_JOB_ID to jobId))` so the id reaches app-side
  observers through WorkManager output data.
- `resilience/SubmissionEngine.kt`: owns the persistence. On the accepted
  `/grade` response it calls `PendingSubmissionStore.recordJobId()` before
  returning `Submitted`, so EVERY path through the engine (worker, test
  driver, headless slice) persists the id.
- `resilience/PendingSubmissionStore.kt`: new `recordJobId()` / `jobIdOf()`
  keyspace alongside the pending marker, DataStore-backed so polling survives
  process death.
- `jobs/SubmissionJobObserver.kt` (new): watches the WorkManager unique-work
  outcome, reads KEY_JOB_ID from output data (falling back to the persisted
  id for process-death recovery), and hands it to
  `GradingJobController.track()`.
- `MainActivity.kt`: activity-scoped observer instance; after submit it runs
  `awaitJobIdAndTrack(recordName)` in scope.
- `ui/progress/JobProgressScreen.kt`: terminal complete now passes the served
  result payload (`finalStatus.result`) into `ResultsPlaceholderScreen`, so
  the real Audit screen renders from grade_report instead of a placeholder.
  JobProgressScreen is user-reachable after capture submit, not debug-only.

Tests: `resilience/SubmissionJobIdPropagationTest.kt`: output-data carries the
job id, persistence round trip, failure carries no id, and observer recovery
routes the persisted id through track() to terminal Complete with the parsed
payload.

## P1-4: analyzer feeds quad=null always; shutter dead on device

Chosen resolution: option (b), explicit detector-unavailable mode, NOT a
silent fallback:

- `detection/FramingEngine.kt`: `onDetectorUnavailable()` returns a snapshot
  flagged `detectorUnavailable = true` with an explanatory guidance message
  and records a new `FramingTelemetryEvent.DetectorUnavailable` exactly once
  per slot. TODO(detector) sketch included (luminance grid downsample,
  adaptive threshold, convex hull corner ordering feeding Quad candidates).
- `ui/capture/CaptureScreen.kt`: the analyzer now calls
  `viewModel.onDetectorUnavailable(durationMs)` instead of silently feeding
  null quads; a designed banner explains why framing guidance is absent.
- `CaptureUiState`: `detectorAvailable` flag; shutter rule is
  manual-only-enabled under capability floor OR detector unavailable, so on
  device there is ALWAYS a working path to captured photos.

Tests: `detection/DetectorUnavailableTest.kt` (telemetry recorded once per
slot, re-announced on new slot, manual-mode shutter state machine) and compose
tests in `CaptureScreenTest.kt` (banner renders, manual shutter enabled).

## E2E proof upgrade

`upload/WogVerticalSliceE2ETest.kt` + `dev/wo_g_vertical_slice.sh` replace the
direct-uploader invocation as the slice. The live test drives the REAL flow:
server-driven session start -> captures through CaptureViewModel with a fake
capturer (real JPEG bytes), entering detector-unavailable mode so the MANUAL
shutter path fires -> accept each required slot to ReadyToSubmit ->
coordinator submit built from session truth -> production SubmissionEngine in
the enqueue seam (WorkManager test-driver equivalent) -> persisted job id ->
SubmissionJobObserver -> track() poll to complete -> AuditResult.fromJson
parses grade_report. Transcript logged with a RESULT line; script fails hard
without one.

## Suite status

Full `./gradlew clean assembleDebug testDebugUnitTest` from scratch after all
changes: BUILD SUCCESSFUL, JUnit XML totals tests=238 failures=0 errors=0
skipped=6 (skips are the live-gated E2E markers). Live slice run via
`dev/wo_g_vertical_slice.sh`: EXIT=0 with transcript lines SESSION START,
CAPTURED+ACCEPTED (manual shutter path), SUBMITTED (session-truth plan),
JOB ID (persisted), one tolerated transient poll timeout re-tracked, then
RESULT: COMPLETE with the grade_report parsed into AuditResult
(views_analyzed=2).
