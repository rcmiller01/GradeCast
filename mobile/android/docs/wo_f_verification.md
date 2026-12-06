# WO-F verification: round-2 external review findings

Date: 2026-08-23. Closes gpt re-review findings 1-4.

## Finding 1 (P2): provenance mislabeled every real AI result as unknown

Served projection carries grade_report.audit_locked (bool) plus an optional
top-level ProvenanceHeader object; no audit_lock object exists. New mapping
ladder in AuditModels.kt: audit_locked -> AI_HUMAN_EDITED, ProvenanceHeader
presence -> AI, recognized wire string -> direct map, else UNKNOWN.
Fixtures regenerated as real projections via dev/generate_projected_fixtures.py,
which runs grade_report bodies through the backend's own GradeReport.model_dump()
in the impressable-node venv. All invented shapes removed.
ProvenanceMappingTest: 8 tests green.

## Finding 2 (P2): production submit path bypassed the allocator and upload

New jobs/ScanSubmissionCoordinator.kt composing ScanRecordIdAllocator
(mint/reuse per-scan id), PendingUploadFileStore (manifest persisted before
enqueue), WorkManagerUploadCarrier (upload leg). GradingJobController kept
only for polling known job ids. MainActivity hardcode recordName="demo"
removed; submit routes through the coordinator; capture filesBySlot are
collected into activity state and persisted to the manifest; beginNewScan()
gives distinct ids per scan with reuse on retry.

Explicitly deferred (stated, not dead code): live progress display for the
WorkManager leg needs navigation plus a worker jobId handoff.

Tests: ScanSubmissionCoordinatorTest, 3 tests (distinct ids per scan, reuse
on retry, ids persist in record store, captured files reach the durable
manifest).

## Finding 3 (P3): PhotoStatus read a field no projection serves

Added viewsAnalyzed parsing from views_analyzed:int. The screen shows
"N views analyzed" for real projections; per-photo rows only for legacy
payloads carrying a views array; "Per-photo status not provided" only when
nothing at all is served. Tests updated to real projected payloads.

## Finding 4 (P3): wo_c/wo_d verification docs did not exist

Authored by the orchestrator after the worker summary claimed them without
writing them. See wo_c_verification.md and wo_d_verification.md.

## Suite at close

./gradlew clean assembleDebug testDebugUnitTest: BUILD SUCCESSFUL.
222 tests / 0 failures / 5 skipped (LiveContractProbe without backend),
counted from JUnit XML by the orchestrator on two consecutive runs.
Known intermittent Gradle concurrent XML-write failure documented; passes
on rerun.
