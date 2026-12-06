# Ticket 02 verification: Network layer + server config bootstrap

Date: 2026-08-23. Scope: mobile/android only. Nothing under impressable-node/
or impressable-pwa/ was modified.

## What was built

- Retrofit/OkHttp stack (`network/NetworkModule.kt`, `ComicGraderApi.kt`)
  targeting the canonical `/grading-pipeline/*` surface plus
  `/quality/thresholds`. The legacy `/premium-grading` mirror is never called.
- Base URL is a BuildConfig field `SERVER_BASE_URL`, default
  `http://10.0.2.2:5030/` (emulator against the local backend).
- Hand-written kotlinx.serialization models (`network/ConfigModels.kt`) for:
  - GET /grading-pipeline/slot-plans
  - GET /quality/thresholds
  - GET /grading-pipeline/guide-strings
- `ConfigRepository` fetches all three at app start (wired in MainActivity),
  caches in memory as a sealed `ConfigState` (Loading / Ready / Error). There
  are no compiled-in defaults; any fetch failure surfaces `Error` with the
  failing endpoint named.
- Hidden debug screen (`ui/config/ConfigDebugScreen.kt`) reached by long-press
  on the Settings item in the bottom toolbar; it re-serializes the parsed
  models to pretty JSON for eyeball comparison against the running backend.
- Fixture-drift test mirroring the backend wire_contract_parity pattern.

## Live endpoint capture

The local backend WAS running and reachable during this ticket:

    cd impressable-node && SLAB_AUTO_SWITCH=0 .venv/bin/python -m uvicorn app.main:app --port 5030

(SLAB_AUTO_SWITCH=0 was required; startup refuses otherwise because
SLAB_LABEL_GRADE_BYPASS_ENABLED is off. Read-only capture, no mutation.)

Live curls all returned 200 and are committed verbatim under
`app/src/test/resources/fixtures/` (NOT source-derived):

- slot_plans.json        <- GET /grading-pipeline/slot-plans   (8014 bytes)
- quality_thresholds.json<- GET /quality/thresholds           (1415 bytes)
- guide_strings.json     <- GET /grading-pipeline/guide-strings (2326 bytes)
- openapi_snapshot.json  <- GET /openapi.json                 (spec snapshot)

Sample live response excerpt (slot-plans, raw_premium_v1 first slots):

    {"plans":[{"name":"audit_single_v1","version":1,"deprecated":false,
      "slab_switches_to":null,"slots":[{"id":"front_flat",
      "archetype":"flat","order":1,"required_for_capture":false,
      "required_for_finalization":true,"guide_text_key":"guide.audit_single",
      "guide":{"key":"guide.audit_single","title":"One cover is enough",...

Parsed-model assertions on that fixture: raw_premium_v1 has 6 slots including a
spine slot of archetype "spine"; every slot carries a resolved guide object;
thresholds policy_version == "upload_quality_gate_v2" and
resolution.minimum_dimension_px == 800.0; guide catalog contains
guide.front_flat with title "Front cover, straight on".

## Commands proving it

    cd mobile/android && JAVA_HOME=/opt/homebrew/opt/openjdk@17/libexec/openjdk.jdk/Contents/Home \
      ANDROID_HOME=/opt/homebrew/share/android-commandlinetools ./gradlew assembleDebug testDebugUnitTest

Result: BUILD SUCCESSFUL. 13 unit tests, 0 failures:

- ModelParsingTest (4): each fixture parses into the hand-written models;
  additive unknown fields tolerated.
- ConfigRepositoryTest (3, MockWebServer): base URL override drives requests to
  an arbitrary server and hits /grading-pipeline/slot-plans,
  /quality/thresholds, /grading-pipeline/guide-strings in order; HTTP 500 and
  connection-timeout both land in ConfigState.Error with the failed endpoint
  named. No silent default exists anywhere in the repository.
- FixtureDriftTest (4): fixtures parse, all pinned wire fields from
  wire_contract_v1.md exist in the fixtures, and the OpenAPI snapshot still
  declares the three GET paths.

## Drift detection proven negative-tested

Removing `dry_run` from quality_thresholds.json locally and re-running
FixtureDriftTest fails with "pinned wire fields missing from fixture:
[dry_run]" (exit code 1). Field was restored; final suite green.

Note: these three endpoints return untyped dicts, so the OpenAPI spec carries
no component schemas for them. The drift guard therefore pins field paths in
the test itself (mirroring wire_contract_v1.md) plus path presence in the
OpenAPI snapshot. When the backend changes shape, recapture fixtures + spec
snapshot into app/src/test/resources/fixtures/.

## Versions / constraints

AGP 8.7.3, Gradle 8.11.1, Kotlin 2.0.21, compileSdk 35, minSdk 29.
Retrofit 2.11.0, OkHttp 4.12.0, kotlinx.serialization 1.7.3.
No em dashes in new code or docs. Slot plans, thresholds, and guide copy are
server-driven only; nothing compiled in.
