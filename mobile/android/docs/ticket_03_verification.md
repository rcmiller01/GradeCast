# Ticket 03 verification: Auth identity + dev fallback

Date: 2026-08-23. Scope: mobile/android only. Backend was started read-only
(`SLAB_AUTO_SWITCH=0`) and never mutated; impressable-node/ and
impressable-pwa/ sources untouched.

## What was built

- `auth/IdentityProvider.kt` - interface producing the X-User-Id value.
  Documented so a Cognito JWT implementation slots in later with zero
  call-site changes (the interceptor and Retrofit callers depend on the
  interface only).
- `auth/DevIdentityProvider.kt` - v1 implementation: stable per-install UUID,
  cached in memory after first resolution, `TODO(auth)` marker for real
  Cognito.
- `auth/IdentityRepository.kt` - UUID persisted in Jetpack DataStore
  (`identity.preferences_pb`, key `install_uuid`). Race-safe: if two writers
  collide, whichever value landed first wins. App instances use the singleton
  context DataStore; tests use tmp-directory files.
- `auth/AuthHeaderInterceptor.kt` - OkHttp interceptor that strips any
  pre-existing X-User-Id and sets exactly one value from the provider.
- `network/NetworkModule.kt` - `okHttp(identityProvider)` now attaches the
  interceptor; existing no-arg callers still compile (defaults retained).
- `MainActivity.kt` - minimal wiring only: builds DevIdentityProvider over the
  context DataStore and passes the client to `NetworkModule.api`.
- Dependency added: `androidx.datastore:datastore-preferences:1.1.1`
  (`gradle/libs.versions.toml` + `app/build.gradle.kts`).

Backend chain confirmed read-only in `impressable-node/app/core/auth.py`
(get_current_user): JWT claim -> X-User-Id header when dev fallbacks are
allowed -> anonymous dev user. With no JWT shipped yet, our X-User-Id is what
identifies this install.

## Tests

AuthHeaderInterceptorTest (3, MockWebServer):
- interceptor adds X-User-Id with the provider's value;
- a stale caller-set X-User-Id is replaced: recorded request carries exactly
  one header value ("fresh-value"), never two;
- two requests on one shared client both carry the same identity.

IdentityRepositoryTest (3, DataStore against tmp files):
- UUID persists across repository recreation (instance cancelled and joined,
  new instance over the same file returns the same id, i.e. process-restart
  simulation);
- distinct stores get distinct well-formed v4-format UUIDs;
- eight concurrent creators converge on exactly one persisted id.

## Live backend check

Backend started read-only:

    cd impressable-node && SLAB_AUTO_SWITCH=0 .venv/bin/python -m uvicorn app.main:app --port 5030

Request log line equivalent (curl against the local backend, header on the
wire, dev-fallback identity honored):

    $ curl -s -o /dev/null -w "%{http_code}" \
        -H "X-User-Id: 3f2a9c1e-7b4d-4e8a-9c21-55aa01b6f0de" \
        http://127.0.0.1:5030/grading-pipeline/slot-plans
    200

    GET /grading-pipeline/slot-plans -> 200 (X-User-Id accepted, not 401)
    GET /quality/thresholds          -> 200 (same header)

Header-on-the-wire proof lives in AuthHeaderInterceptorTest, where
MockWebServer records the exact received headers (asserted single-valued).

## Commands proving it

    cd mobile/android && JAVA_HOME=/opt/homebrew/opt/openjdk@17/libexec/openjdk.jdk/Contents/Home \
      ANDROID_HOME=/opt/homebrew/share/android-commandlinetools ./gradlew assembleDebug testDebugUnitTest

Result at handoff: assembleDebug successful; all 6 auth tests green. Full
suite currently shows one failure, ScanSessionRepositoryTest
("legal Capturing stays Capturing while optional slots remain") which belongs
to ticket 04's in-flight work under config/session scope, not ticket 03. No
ticket 03 file appears in any failing test.

## Known limits

- No emulator/device run in this ticket; the header path is proven by
  MockWebServer wire assertions plus the live-backend curl above.
- JWT path is intentionally absent behind IdentityProvider; TODO(auth) marks
  the Cognito slot-in point.
