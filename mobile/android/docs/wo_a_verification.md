# WO-A verification: canonical /grading-pipeline/upload feeding /grading-pipeline/grade

Date: 2026-08-23. Scope: mobile/android only (upload/, network/ComicGraderApi.kt,
resilience/SubmissionEngine.kt wiring, tests, dev/). Closes external-review
blocking finding 1: POST /premium/uploads/presign + PUT fed the legacy
premium-jobs object store, views never registered in the /grading-pipeline
session, and POST /grading-pipeline/grade returned 422 missing views.

## What landed

- `upload/GradingPipelineUploader.kt`: canonical multipart client. One
  POST /grading-pipeline/upload per accepted slot with required parts
  file/comic_id/view and optional slot_plan, identity fields
  (series_name, issue_number, publisher, year), quality_acknowledged,
  matching upload_premium_view field names exactly. Parses ViewUploadStatus
  and reports onUploadOutcome(effectivePlan, intakeClassificationBlocked) to
  the ScanSessionRepository exactly as the presign client did; effective_plan
  is resolved against the server plan catalog only when it differs from the
  declared plan (a slab auto-switch), then remaps slots. Typed errors for
  upload_quality_blocked (failing_checks + retake_guidance),
  upload_quality_acknowledgment_required, view_not_in_slot_plan
  (allowed_slots), conflict_slot_plan (409), 400 invalid file, generic HTTP,
  and transport failures.
- `upload/GradingPipelineUploadModels.kt`, `upload/PipelineUploadErrors.kt`:
  hand-written wire models (ViewUploadStatus pins per wire_contract_v1.md
  lines 70-84) and the typed error taxonomy.
- `network/ComicGraderApi.kt`: ONE additive endpoint
  `uploadPipelineView(@Part parts)` (multipart POST grading-pipeline/upload).
  No existing signature changed.
- `upload/GradingPipelineUploadUseCase.kt`: canonical adapter over the
  UploadUseCase seam; failure-kind mapping keeps one retry layer per failure
  mode (structured 4xx terminal, 5xx/network transient).
- `upload/PendingUploadFileStore.kt`: durable slot-file manifest keyed by
  record name. The carrier persists slot file paths BEFORE enqueue; the
  engine loads them at run time. Image bytes never ride WorkManager input
  Data (ticket 11 placeholder bytesBySlot=emptyMap() is superseded).
- `resilience/SubmissionEngine.kt`: new optional `filesBySlot` run input and
  `uploadFileStore` constructor parameter (defaulted, existing callers
  unchanged); upload leg prefers file paths, falls back to bytes.
- `upload/WorkManagerUploadCarrier.kt`: `enqueueSubmission` accepts
  `filesBySlot` and persists the manifest; `canonical(baseUrl, client)`
  factory wires the canonical adapter and the file store.
- `PresignedUploadClient` and `PresignedUploadUseCase`: kept compiling,
  marked @Deprecated with the reason (finding 1) for removal in a follow-up.
- Tests: `upload/GradingPipelineUploaderTest.kt` (11 MockWebServer multipart
  tests: wire shape, optional-field omission, all four structured error
  mappings, first-failure stop, skip-missing-slot, repository outcome
  reporting, slab-switch catalog refetch/remap) plus the gated live test
  below. CaptureViewModelTest's inline ComicGraderApi fake gained the new
  endpoint stub (additive interface member). ConfigBootstrapViewModelTest
  dispatcher fix (unrelated pre-existing compile break from in-flight WO-C).

## Exit check 1: full build from scratch

    cd mobile/android && JAVA_HOME=/opt/homebrew/opt/openjdk@17/libexec/openjdk.jdk/Contents/Home \
      ANDROID_HOME=/opt/homebrew/share/android-commandlinetools \
      ./gradlew assembleDebug testDebugUnitTest --rerun-tasks

Result: BUILD SUCCESSFUL, EXIT=0. Test counts from JUnit XML
(app/build/test-results/testDebugUnitTest), not stdout:

    tests=193 failures=0 errors=0 skipped=5

(5 skipped: the gated live slice plus pre-existing conditional skips.)

## Exit check 2: live end-to-end vertical slice

Script: `mobile/android/dev/wo_a_vertical_slice.sh`. It starts the backend
read-only if down (SLAB_AUTO_SWITCH=0, per docs/ticket_02_verification.md),
generates two quality-gate-passing slot JPEGs, writes dev/live_e2e.json,
and runs the Gradle-gated live test
app/src/test/java/com/comicgrader/app/upload/VerticalSliceE2ETest.kt, which
drives the PRODUCTION GradingPipelineUploader class: two slab_v1 slot
uploads through POST /grading-pipeline/upload, session readiness check,
POST /grading-pipeline/grade, poll to terminal state. The test SKIPS (never
fails) when the marker is absent or the backend is unreachable, and the
script deletes the marker via trap on every exit, so plain CI runs never
attempt live calls.

What I ran (backend already running read-only on :5030):

    cd mobile/android && bash dev/wo_a_vertical_slice.sh

Result: EXIT=0. One run = one grade submission (retryOnConnectionFailure is
off in the harness client). Transcript, verbatim from dev/build/woa_e2e.log
(poll_error lines are the single uvicorn worker being busy grading; the test
tolerates them and keeps polling):

    == WO-A live vertical slice: woa-slice-1787508079 against http://localhost:5030/ ==
    UPLOAD OK front_flat: uploaded=true effective_plan=slab_v1 grading_ready=true intake_blocked=false
    UPLOAD OK back_flat: uploaded=true effective_plan=slab_v1 grading_ready=true intake_blocked=false
    SESSION HTTP 200: {"comic_id":"woa-slice-1787508079","identity":{"series_name":"WO-A Slice",...,"slot_plan...
    GRADE HTTP 200: {"job_id":"pjob_1a12054b84a7","comic_id":"woa-slice-1787508079","status":"pending","progress":0.0,...}
    JOB ACCEPTED: pjob_1a12054b84a7
    JOB pjob_1a12054b84a7 -> poll_error: timeout
    JOB pjob_1a12054b84a7 -> processing
    ... (processing / transient poll_error alternation while the worker grades)
    JOB pjob_1a12054b84a7 -> complete
    RESULT: job reached complete

Before this change the same sequence ended at grade submit with
422 missing views; the job now runs to complete through the new uploader
code path, proving uploads and grading share one server session.

## Notes

- Dev entitlement: the slice sends X-User-Tier: pro, the documented
  development tier override in app/core/permissions.py, because the upload
  route enforces the grade_full feature gate.
- Session ownership (wo20260822F) is exercised implicitly: the first upload
  created the session for wo-a-slice-user and the grade (same caller) used it.
- No em dashes in new code or docs.
