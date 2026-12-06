# Ticket 05 verification: Presigned upload client

Date: 2026-08-23. Scope: mobile/android upload package plus minimal wiring in
`network/ComicGraderApi.kt` and `network/NetworkModule.kt`. Nothing else under
impressable-node/ or impressable-pwa/ was modified.

## What was built

- `upload/UploadWireModels.kt`: hand-written kotlinx.serialization models for
  POST /premium/uploads/presign (PresignRequest, SlotPresignInfo,
  PresignResponse), taken from the live route
  `impressable-node/app/api/routes_premium_jobs.py` and pinned by
  mobile/wire_contract_v1.md (contract names /premium/uploads/presign as the
  live presign path; /grading-pipeline has no presign of its own).
- `upload/UploadModels.kt`: typed error surface, one variant per failure mode:
  PresignRejected(code, body), PutFailed(slotId, code, body),
  MissingPresignedUrl(slotId), NetworkFailure(step, cause). No generic
  Exception leakage. Retry policy deliberately absent (ticket 11).
- `upload/PresignedUploadClient.kt`: the use case. Per accepted slot:
  POST /premium/uploads/presign (job_id carried across slots so one scan stays
  one job), PUT raw bytes to the signed URL with the server-specified
  content type, then report completion into ScanSessionRepository via its
  existing onUploadOutcome command (effectivePlan=null means unchanged; presign
  carries no intake pin). A pass stops at the first hard failure.
- Wiring: `ComicGraderApi.kt` gains one endpoint (`presignUploads`); existing
  endpoints untouched. No new Gradle dependencies were needed.

## Verifier follow-up applied: NetworkModule identity safety

Per review finding, `NetworkModule.okHttp()` now takes a REQUIRED
IdentityProvider (the null default that could silently produce a header-less
anonymous-dev client is gone). `retrofit(baseUrl, client)` and
`api(baseUrl, client)` also require an explicit client; the module itself can
no longer manufacture a client without the interceptor. Chosen approach:
compile-time prevention (removed defaults) PLUS one test proving the header
attaches exactly once:

- `NetworkModuleTest`: api() built from a provider sends exactly
  `X-User-Id: test-user-fixed` on a real MockWebServer round trip to
  /grading-pipeline/slot-plans.

Call-site fallout was two test files only (`ConfigRepositoryTest` now passes an
explicit OkHttpClient); MainActivity already passed its provider explicitly and
needed no change.

## Commands proving it

    cd mobile/android && JAVA_HOME=/opt/homebrew/opt/openjdk@17/libexec/openjdk.jdk/Contents/Home \
      ANDROID_HOME=/opt/homebrew/share/android-commandlinetools ./gradlew assembleDebug testDebugUnitTest

Result: BUILD SUCCESSFUL. 57 unit tests, 0 failures, including 9 new tests:

- PresignedUploadClientTest (9):
  - presign request shape matches the contract: path
    /premium/uploads/presign, body carries comic_title, issue_number,
    slot_plan, slots=[slot], job_id absent on the first call;
  - job_id from the first presign response is reused for every later slot in
    the same run;
  - PUT receives the exact captured bytes at the signed path with
    Content-Type image/jpeg;
  - presign 4xx maps to PresignRejected and never fires the PUT leg;
  - PUT 5xx maps to PutFailed;
  - transport failure on presign maps to NetworkFailure(Presign);
  - missing URL for the requested slot maps to MissingPresignedUrl;
  - an upload pass stops at the first hard failure;
  - a successful upload reports into ScanSessionRepository via onUploadOutcome
    without disturbing the state machine.
- NetworkModuleTest (1): X-User-Id attached exactly once (see above).

## End-to-end against the local backend

The backend supports uploads via its local-dev stub mode (S3_BUCKET unset), so
the live path was taken. Started per ticket 02's documented procedure:

    cd impressable-node && SLAB_AUTO_SWITCH=0 .venv/bin/python -m uvicorn app.main:app --port 5030
    # second instance on port 5031: the dev-upload proxy target that stub-mode
    # presigned URLs point at (app/config.py bind_port)

Then a real 1x1 JPEG (160 bytes, valid JPEG magic ff d8 ff) went through the
flow with X-User-Id: ticket05-e2e-android:

1. POST http://127.0.0.1:5030/premium/uploads/presign
   body {"comic_title":"Ticket05 E2E Final","issue_number":"1",
   "slot_plan":"slab_v1","slots":["front_flat"]} -> 200, job_id
   660dda17-5238-469e-8b57-711ffccd5999, slot_plan echoed slab_v1, s3_key
   uploads/ticket05-e2e-android/<job>/..._front_flat_<ts>.jpg.
2. PUT the JPEG bytes to the returned signed URL -> 200.
3. Read-back proof: the file exists at
   impressable-node/data/premium_uploads/<s3_key>, is exactly 160 bytes, and
   starts with the JPEG magic bytes.

This touched only the backend's dev job-store/stub upload dir (ephemeral dev
state, the intended purpose of these routes); no source files under
impressable-node/ were modified. Both uvicorn instances were stopped after the
check.

## Not covered here (by design)

- WorkManager, resumable uploads, retries/backoff: ticket 11.
- Real device S3 (RustFS/S3_UPLOAD_MODE): local stub mode only; the client
  treats the signed URL as opaque, so mode changes need no client work.
