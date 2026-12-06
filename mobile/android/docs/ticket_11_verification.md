# Ticket 11 Verification: Submission resilience

Date: 2026-08-23. Scope: mobile/android only. New `resilience/` package,
`upload/` carrier additions (UploadUseCase seam, PresignedUploadUseCase
adapter, WorkManagerUploadCarrier), one optional constructor parameter on the
existing PresignedUploadClient (contract unchanged), NetworkModule.presignPutClient,
manifest permissions/service declaration, WorkManager dependencies, and tests.
No files outside mobile/android were modified.

## What landed

- `resilience/SubmissionWorker.kt`: CoroutineWorker carrying one logical
  submission. Network constraint, exponential backoff, survives process death
  (state lives in DataStore, worker is stateless), foreground service binding
  (dataSync type) for transfers outliving background allowances.
- `resilience/SubmissionEngine.kt`: decision core. Marks the persistent
  not-yet-submitted state BEFORE any network call; runs the upload seam;
  resolves the idempotency key ONCE per logical submission; POSTs /grade with
  bounded application-level retries.
- `resilience/GradeResubmissionPolicy.kt`: bounded retry decisions and the
  documented retry-layer split.
- `resilience/PendingSubmissionStore.kt`: DataStore-backed user-visible
  "not yet submitted" marker surviving relaunch; cleared only on confirmed
  success.
- `resilience/ScanRecordIdAllocator.kt`: per-scan durable record name minted
  once when a NEW logical submission starts (external-review fix: the old
  MainActivity path shared one recordName across all scans).
- `resilience/NotificationPermissionStateMachine.kt`: POST_NOTIFICATIONS
  runtime permission machine mirroring camera/CameraPermissionStateMachine.kt,
  plus blocksSubmission(state) which is false for every state by design.
- `resilience/PushGradeNotifier.kt`: FCM push seam stubbed behind an interface
  with a TODO; NoopGradePushNotifier ships in v1, no Firebase credentials.
- `upload/UploadUseCase.kt` + `PresignedUploadUseCase.kt` +
  `WorkManagerUploadCarrier.kt`: the carrier is generic over the upload seam.

## TODO(upload-canonical-seam): known limitation

An external review established that the current /premium/uploads/presign flow
never registers views into the /grading-pipeline session, so uploads land in
the legacy job store and a subsequent /grade 422s. The canonical upload flow
is being fixed in a parallel work order. This ticket therefore does NOT claim
end-to-end upload resilience against that seam. What IS delivered and tested:
the WorkManager carrier, retry layering, idempotency discipline, pending-state
durability, and the stripped-client PUT gate, all generic over UploadUseCase
so the fixed flow slots in without touching resilience code. The presign-based
adapter exists only as the placeholder implementation of that seam.

## Retry layering (gate 3): one layer per failure mode

| Failure mode | Owner | Mechanism |
|---|---|---|
| Upload transient (network, PUT/presign 5xx) | WorkManager | Result.retry() under exponential backoff, hard-capped at GradeResubmissionPolicy.MAX_WORKMANAGER_ATTEMPTS checked against runAttemptCount |
| Grade submit transient (network, 5xx) | Application loop inside SubmissionEngine | Bounded automatic re-submission, MAX_AUTO_RESUBMITS attempts, stable Idempotency-Key |
| Grade submit terminal (4xx incl. readiness 422, auth 401) | None | Immediate give-up to the user-visible not-yet-submitted state |

The worker maps engine grade outcomes to Result.failure(), never
Result.retry(), so WorkManager backoff is never stacked on the application
loop. Documented in GradeResubmissionPolicy and SubmissionEngine headers.

## Adversarial gates

1. PUT carries no X-User-Id. NetworkModule.presignPutClient builds from
   okHttp(id).newBuilder() minus the AuthHeaderInterceptor. Test:
   SubmissionEngineTest."gate 1 - presigned PUT carries no X-User-Id while
   presign does" asserts the presign request carries user-777, the PUT request
   carries NO X-User-Id header, and the /grade request carries user-777 again.
   Also asserts putClient.interceptors is empty.
2. recordName stable per LOGICAL submission. ScanRecordIdAllocator mints once
   and reuses; SubmissionEngine resolves the key before any attempt.
   Tests: ScanRecordIdAllocatorTest (4 tests: distinct scans get distinct
   names and keys; retries reuse the same name; key survives process-restart
   simulation over a byte-identical DataStore copy; key persisted on first
   attempt) plus SubmissionEngineTest."transient grade failures resubmit
   boundedly on one idempotency key" (all MAX attempts share exactly one key,
   equal to the durable record ID).
3. Never stack application retries on WorkManager backoff. See table above.
   Tests: SubmissionWorkerTest."grade exhaustion maps to failure not retry so
   layers never stack"; "workmanager attempts are hard-capped";
   "upload transient trouble retries via workmanager below the cap";
   "upload transient trouble stops retrying at the cap".

## Clause-to-test map

ADR Decision 11 (Submitted but never accepted):

- Bounded automatic re-submission using the existing idempotency key:
  GradeResubmissionPolicyTest (cap reached then GiveUpToUser; terminal never
  retries) + SubmissionEngineTest bounded/exhaustion/terminal tests.
- User-visible not-yet-submitted state surviving relaunch:
  PendingSubmissionStoreTest (persists across store recreation from a copied
  file; clears on success and stays cleared; unknown records default quiet)
  + SubmissionEngineTest."pending marker is written before any network
  attempt" + SubmissionWorkerTest success/failure transitions.
- Different scans never share a key (external-review extension):
  ScanRecordIdAllocatorTest."new submissions mint distinct record names and
  distinct keys".

android/CLAUDE.md uploads clauses:

- WorkManager with foreground service for long transfers:
  SubmissionWorker.getForegroundInfo (dataSync) + manifest service
  declaration; exercised via work-testing builder in SubmissionWorkerTest.
- Constraints require network and survive process death:
  WorkManagerUploadCarrier enqueue constraints; durability proven by the
  process-restart simulations above (all submission state in DataStore).
- Guaranteed outcome (submitted scan completes without foregrounding):
  carried by the WorkManager carrier mechanics above; end-to-end device proof
  deliberately NOT claimed against the broken presign seam (see TODO above);
  ticket 12's backgrounding QA pass covers the live-device leg.
- Do not stack application retries on WorkManager's own backoff: gate 3
  tests listed above.
- Poll while foreground, push when backgrounded, never a user-facing setting:
  GradingJobController (ticket 08) remains the foreground poll path;
  GradePushNotifier stubs the background push side; no setting surface added.
- POST_NOTIFICATIONS is a runtime permission on 13+ requested in context:
  NotificationPermissionStateMachine mirrors the camera machine
  (don't-ask-again, settings-only escape) per GradeResubmissionPolicyTest.
- Notification permission gate must not block upload:
  NotificationPermissionStateMachine.blocksSubmission is false for every
  state; pinned by GradeResubmissionPolicyTest."notification permission gate
  never blocks submission", and structurally: nothing in SubmissionEngine or
  SubmissionWorker reads permission state.

## Commands proving it

    cd mobile/android && JAVA_HOME=/opt/homebrew/opt/openjdk@17/libexec/openjdk.jdk/Contents/Home \
      ANDROID_HOME=/opt/homebrew/share/android-commandlinetools ./gradlew assembleDebug testDebugUnitTest --rerun-tasks

Result: BUILD SUCCESSFUL from scratch. 173 unit tests, 0 failures (was 139
before this ticket; 34 new across ScanRecordIdAllocatorTest (4),
PendingSubmissionStoreTest (3), GradeResubmissionPolicyTest (5),
SubmissionEngineTest (8), SubmissionWorkerTest (5), plus sibling-lane tests
landed concurrently). assembleDebug clean. No em dashes anywhere in new code
or docs.

## Not covered here (by design)

- Live FCM delivery: stubbed behind GradePushNotifier with a TODO; no real
  Firebase credentials per brief.
- End-to-end upload resilience against /premium/uploads/presign: broken seam,
  parallel fix pending (TODO(upload-canonical-seam)).
- On-device backgrounding/airplane-mode behavior: ticket 12 QA pass.
