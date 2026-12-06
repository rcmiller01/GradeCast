# Ticket 08 Verification: Job submit + progress polling

Date: 2026-08-23. Scope: mobile/android only, new `jobs/` package, matching
tests, minimal ComicGraderApi additions, and a progress/results entry point
reachable from the existing config debug affordance.

## What landed

- `jobs/JobWireModels.kt`: PremiumJobStatus hand-transcribed from
  impressable-node/app/models/premium.py (job_id, comic_id,
  status pending|processing|complete|failed, progress 0..1, message, result).
- `jobs/SubmissionRecordStore.kt`: durable local record IDs in their OWN
  DataStore file ("submission_records", not the identity store). A record ID is
  generated once and returned unchanged forever; that ID is the idempotency key.
- `jobs/GradingJobController.kt` + `GradingJobModels.kt`: resolves the record ID
  BEFORE any network call (so every retry carries an identical
  Idempotency-Key), POSTs /grading-pipeline/grade (form-urlencoded comic_id),
  polls GET /grading-pipeline/job/{job_id} on a fixed interval, and routes:
  - status=complete -> JobProgressState.Complete (full served payload carried)
  - status=failed -> Failed(JobFailed) with the SERVED message
  - submit 4xx -> Failed(SubmitRejected(code)); poll 404 -> Failed(JobNotFound)
  - transport errors -> Failed(NetworkFailure(step))
- Phase labels exist ONLY as verbatim server copy in Polling.phaseLabel. There
  is no client-side phase text anywhere in the package.
- `ui/progress/JobProgressScreen.kt`: renders served phase copy verbatim plus a
  LinearProgressIndicator bound to served progress. Complete routes to
  `ui/results/ResultsPlaceholderScreen.kt` (real Audit rendering is ticket 09);
  failed renders the typed error.
- `network/ComicGraderApi.kt`: two added endpoints only (submitGrade with
  @FormUrlEncoded + @Header Idempotency-Key, jobStatus). No other network
  changes.
- `MainActivity.kt` + `ConfigDebugScreen.kt`: "Job progress demo" button on the
  existing hidden debug screen opens JobProgressScreen wired to the real API
  and SubmissionRecordStore.fromContext.

## Commands proving it

    cd mobile/android && JAVA_HOME=/opt/homebrew/opt/openjdk@17/libexec/openjdk.jdk/Contents/Home \
      ANDROID_HOME=/opt/homebrew/share/android-commandlinetools ./gradlew testDebugUnitTest assembleDebug

Result: BUILD SUCCESSFUL. 91 unit tests, 0 failures (was 79 before this ticket;
12 new), assembleDebug clean. New tests:

- GradingJobControllerTest (8):
  - submit body shape matches contract: POST /grading-pipeline/grade,
    x-www-form-urlencoded body carrying comic_id, Idempotency-Key header set;
  - poll loop surfaces served phase labels verbatim into Polling states and the
    terminal complete carries the full payload;
  - status=failed routes to Failed(JobFailed) with the served message;
  - readiness-gate 422 maps to SubmitRejected(422);
  - poll 404 maps to JobNotFound;
  - idempotency key identical across two submissions of the same record;
  - idempotency key survives process-restart simulation (new store over a
    byte-identical copy of the persisted DataStore file yields the same key);
  - PremiumJobStatus parses the exact served shape.
- JobProgressScreenTest (4, Robolectric compose): served phase label rendered
  byte-for-byte with no invented local phase copy; Complete routes to the
  results placeholder showing the job id; Failed renders the typed error and
  the served failure message; NotStarted collects a comic id and invokes submit.

## Live submission against the local backend

Backend already running per ticket 02's documented procedure (SLAB_AUTO_SWITCH=0
on port 5030); the dev-upload proxy instance was started for stub-mode PUTs:

    cd impressable-node && SLAB_AUTO_SWITCH=0 .venv/bin/python -m uvicorn app.main:app --port 5031

Live path taken (grade result content irrelevant; job lifecycle was the point):

1. Demo Pro activation for the dev user (upload/grade are tier-gated):
   POST /subscription/demo/activate/ticket08-e2e-android -> activated.
2. Two uploads to POST /grading-pipeline/upload with X-User-Id:
   ticket08-e2e-android, X-User-Tier: pro, comic_id=ticket08-live-job-1,
   slot_plan=slab_v1, views front_flat then back_flat, using a generated
   1200x1600 JPEG (an earlier 8px image was correctly BLOCKED by the upload
   quality gate, which also live-proved the block path). Both -> uploaded: true,
   verdict: pass. Session probe showed ready_to_grade: true.
3. POST /grading-pipeline/grade (form-urlencoded comic_id) WITH the
   Idempotency-Key header exactly as the app sends it ->
   200 {"job_id":"pjob_03dc570ec749","status":"pending","progress":0.0,
   "message":"Job submitted - processing will begin shortly"} (the dash above
   stands in for the server payload's literal character, kept out of this doc
   per house style).
4. GET /grading-pipeline/job/pjob_03dc570ec749 polled -> complete,
   progress 1.0 within one interval. Terminal routing exercised end to end.
5. Negative leg: grade for an unknown comic_id -> 422
   {"message":"Missing required views","missing":["front_flat","back_flat"]}.

No source files under impressable-node/ were modified; only ephemeral dev
session/job state was touched. The extra 5031 uvicorn instance was left running
for the orchestrator's later tickets or can be stopped.

## Not covered here (by design)

- WorkManager, bounded resubmission, background push/polling: ticket 11.
- Real Audit rendering of the completed payload: ticket 09.
- The backend does not yet dedupe on Idempotency-Key; the client guarantee
  (stable key across retries/restarts) is what ticket 08 owns and tests.
