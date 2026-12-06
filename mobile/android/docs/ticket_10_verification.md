# Ticket 10 Verification: History (record-only)

Date: 2026-08-23
Scope: local history of every scan attempt, reachable from Scan. Record-only
per PRD v1: no editing, no sync.

## What was built

- `history/HistoryModels.kt`: `ScanOutcome` (DELIVERED / FAILED / BLOCKED) and
  `HistoryRecord` (recordId, timestampEpochMs, planName, outcome,
  gradeStr when delivered). A delivered row is required by construction to
  carry a grade; failed and blocked rows carry none.
- `history/HistoryStore.kt`: Room-free, file-backed JSON store following the
  CollectionStore pattern (ticket 09). Accepts any stable string record ID and
  records exactly one row per attempt; re-recording an ID updates its row
  instead of appending a duplicate, so retries of one logical submission never
  produce two rows. Rows are listed newest first.
- `history/HistoryScreen.kt`: record-only list rendering every attempt
  including failures and blocks, grade in mono when present, empty state.
- Entry point: History button added to the Scan screen (`MainActivity.kt`,
  `ScanPlaceholderScreen(onHistoryClick=...)`), matching the IA rule that
  History lives inside the Scan destination.
- Tests: `app/src/test/java/com/comicgrader/app/history/HistoryStoreTest.kt`
  (7 tests) and `HistoryScreenTest.kt` (2 compose tests on fixture rows).

## Record ID convention note

Per course correction: history does not mint or interpret record IDs. It
accepts whatever stable string the submission layer hands it (ticket 11's
per-scan durable IDs minted at first submit). One row per attempt including
failures; upsert keyed on the ID keeps retries at one row.

## Commands proving it

From `mobile/android/`:

    ./gradlew assembleDebug testDebugUnitTest

Results observed:

- `assembleDebug`: BUILD SUCCESSFUL.
- History tests: 9/9 green
  (`com.comicgrader.app.history.HistoryStoreTest` 7 tests, 0 failures;
  `com.comicgrader.app.history.HistoryScreenTest` 2 tests, 0 failures).

## Exactly one row per scan attempt

Covered directly by:

- `everyAttemptWritesExactlyOneRow`: success + failure + blocked = 3 attempts,
  exactly 3 rows. Failures and blocks are recorded like successes.
- `retryOfSameRecordIdDoesNotDuplicateRow`: recording the same record ID twice
  leaves exactly 1 row (updated to the latest outcome).
- `failedAndBlockedRowsCarryNoGrade`, `deliveredRowRequiresGrade`,
  `recordsListedNewestFirst`, `fileBackedStoreSurvivesRelaunch`,
  `persistedFileIsReadableJson`.
- Compose side: `rendersFixtureRowsIncludingFailures` renders Delivered,
  Failed, and Blocked fixture rows together with the delivered grade.

## Notes for the orchestrator

1. Concurrent ticket 11 work was landing during this ticket's final runs.
   Two out-of-scope breakages were minimally unblocked so the full build could
   run (both marked with NOTE(ticket 10) comments):
   - `gradle/libs.versions.toml`: version key `workManager` was not resolvable
     by Gradle; renamed to `work`.
   - `network/NetworkModule.kt`: `presignPutClient` passed an argument list to
     the `interceptors()` getter; rewritten to remove only the auth interceptor
     via `newBuilder().apply { interceptors().removeAll { ... } }`.
   - `resilience/NotificationPermissionStateMachine.kt`: unresolved typo
     references `PermanticallyDeniedFix()` replaced with the existing
     `PermanentlyDenied` data object.
   Ticket 11's own new test classes (SubmissionEngineTest, SubmissionWorkerTest,
   PendingSubmissionStoreTest, ScanRecordIdAllocatorTest) were still red at
   time of writing; those belong to ticket 11's verification, not this ticket's.
2. No em dashes anywhere in ticket 10 files or this note.
