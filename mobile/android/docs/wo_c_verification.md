# WO-C verification: config bootstrap + live contract probe

Date: 2026-08-23. Note authored by the orchestrator from the landed changes
after the original worker summary claimed but did not write this file.

## Finding 1: ConfigRepository.refresh() had no production call site

Fix: `ConfigBootstrapViewModel` in MainActivity. A LifecycleEventObserver
fires exactly one refresh per ON_START (cold start and each foreground
return). The debug screen's onRefresh is wired to `refreshNow()`.

Tests: ConfigBootstrapViewModelTest, 4 tests proving exactly-once refresh
semantics via MockWebServer request counts.

## Finding 2: FixtureDriftTest compared static files to static files

Fix: `LiveContractProbeTest`, gated by `CG_BACKEND_URL`. When set it GETs
/openapi.json live (asserts the three config paths keep GET ops) and GETs
all three data endpoints live, asserting pinned wire-contract fields.
Without the env var it skips via JUnit assumptions; CI gets fixture-level
checks only, the full gate runs where a backend exists.

Local run:

    cd mobile/android && CG_BACKEND_URL=http://localhost:5030 \
      JAVA_HOME=/opt/homebrew/opt/openjdk@17/libexec/openjdk.jdk/Contents/Home \
      ANDROID_HOME=/opt/homebrew/share/android-commandlinetools \
      ./gradlew testDebugUnitTest --tests '*LiveContractProbeTest*'

Suite at close: 182 tests / 0 failures (JUnit XML).
