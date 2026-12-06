# Ticket 01 Verification: Gradle Project Scaffold

Date: 2026-08-23

## Versions chosen

| Component | Version | Why |
|---|---|---|
| Android Gradle Plugin | 8.7.3 | Stable AGP line compatible with Gradle 8.11.1 and JDK 17 |
| Gradle (wrapper) | 8.11.1 | Minimum supported by AGP 8.7.x is 8.9; 8.11.1 is a tested pairing |
| Kotlin | 2.0.21 | Stable K2 release with the official Compose compiler plugin (`org.jetbrains.kotlin.plugin.compose`) |
| compileSdk / targetSdk | 35 (Android 15) | Latest stable API level |
| minSdk | 29 | Per plan ground rules |
| Compose BOM | 2024.12.01 | Material3 via BOM; no per-library version pinning |
| JDK for builds | 17 | Required by AGP 8.x |

## What was built

- `settings.gradle.kts`, root and app `build.gradle.kts`, `gradle/libs.versions.toml`
  version catalog, `gradle.properties`, Gradle wrapper (8.11.1).
- `app/src/main/java/com/comicgrader/app/MainActivity.kt`: static Scan
  placeholder screen with four inert primary pills (Scan, Audit, Collection,
  Wantlist) and an inert bottom toolbar (Material3 `NavigationBar`).
- `app/src/main/java/com/comicgrader/app/ui/theme/Theme.kt`: Material3 theme
  stub. Teal (`0xFF00897B`) wired as the only action color; the eight
  grade-scale hues are defined but unused.
- `app/src/test/java/com/comicgrader/app/ScanPlaceholderScreenTest.kt`: two
  Compose UI smoke tests run under Robolectric (no emulator needed):
  `pillsRender` asserts each pill label renders and is displayed;
  `toolbarRenders` asserts the bottom toolbar renders with all four items.

## Exit check

Command, run from `mobile/android/`:

```
JAVA_HOME=/opt/homebrew/opt/openjdk@17/libexec/openjdk.jdk/Contents/Home \
ANDROID_HOME=/opt/homebrew/share/android-commandlinetools \
./gradlew assembleDebug testDebugUnitTest
```

Result: **BUILD SUCCESSFUL**, exit code 0. Both tasks green:
`assembleDebug` produced `app/build/outputs/apk/debug/app-debug.apk`;
`testDebugUnitTest` ran both tests in `ScanPlaceholderScreenTest`, all passed.

## Environment notes

This machine had no Java runtime and no Android SDK. Installed during this
ticket: OpenJDK 17 (Homebrew `openjdk@17`), Android cmdline-tools plus
platform android-35, build-tools 35.0.0, platform-tools at
`/opt/homebrew/share/android-commandlinetools` (recorded in `local.properties`,
which should stay out of version control). The wrapper pins Gradle so future
runs need only a JDK.

## Not covered here

- No connected-device/emulator run; the Compose tests execute on the JVM via
  Robolectric. An emulator smoke install can be added in a later ticket.
