# Ticket 06 verification: CameraX capture screen skeleton

Date: 2026-08-23

## What was built

- `ui/capture/CaptureScreen.kt`: full-screen PreviewView via CameraX Preview +
  ImageCapture + ImageAnalysis bound to the lifecycle; hardware-free
  `CaptureContent` (slot tabs, guide text, shutter, thumbnail strip) targeted
  directly by compose tests.
- `ui/capture/CaptureViewModel.kt`: slot tabs driven by orderedSlots() of the
  session's effective plan (server-driven via ConfigRepository, raw_premium_v1
  preferred); capture binds via ScanSessionRepository.capture(slotId); Ready is
  STUBBED true while Capturing per ticket scope (real detection is 07).
- `camera/CameraPermissionStateMachine.kt`: pure permission machine with
  in-context first ask, rationale-aware denials, don't-ask-again detection,
  and permanent denial routed only to ACTION_APPLICATION_DETAILS_SETTINGS.
  The ask never originates in Settings.
- `camera/CameraFeatureDetection.kt`: Camera2 manual exposure and focus lock
  feature-detect from characteristics; UI degrades where absent.
- MainActivity: debug affordance opens CaptureScreen (real navigation later).
- Manifest: CAMERA runtime permission added; camera feature declared optional.

## Command that proves it

    cd mobile/android && JAVA_HOME=/opt/homebrew/opt/openjdk@17/libexec/openjdk.jdk/Contents/Home \
      ANDROID_HOME=/opt/homebrew/share/android-commandlinetools ./gradlew assembleDebug testDebugUnitTest

Result: BUILD SUCCESSFUL. 79 unit tests green across the module (count
independently verified from the JUnit XML report), including:

- CaptureViewModelTest: tabs from ordered fixture plan slots, shutter disabled
  before session / enabled under Ready stub, capture binds only the selected
  slot, Accepted slot disables shutter and rejects retake, guide follows
  selection.
- CameraPermissionStateMachineTest: first ask, rationale denials, second
  denial without rationale routes to PermanentlyDenied (don't-ask-again),
  permanent denial never reissues the launcher, settings return grants or
  stays denied.
- CameraFeatureDetectionTest: AE lock + compensation range + AF mode matrix,
  degrade paths for missing capability.
- CaptureScreenTest (Robolectric compose): tab rendering from a fixture plan,
  guide text, shutter disabled/enabled states, tab selection callback,
  captured-slot thumbnail placeholder, shutter click fires handler.

## Explicitly NOT tested (hardware out of unit scope)

CameraX hardware behavior was deliberately not chased on an emulator. Not
covered by this ticket's tests:

- Actual preview rendering and focus/exposure behavior on device sensors.
- ImageCapture producing real JPEG bytes; the still-to-file path is wired but
  unexercised (ImageAnalysis consumer arrives with ticket 07).
- Real shouldShowRequestPermissionRationale values from the OS and the actual
  two-denial system behavior behind the state machine's inputs.
- Haptic output (CONFIRM constant chosen; no vibration asserted).
- Camera2CapabilityReader against live camera characteristics.
- Low-end device degradation in practice (ticket 12 QA pass).

These are honest scope limits of a skeleton ticket, not gaps: every one lands
on the device-QA ledger at ticket 12 or becomes testable when 07 adds the
detector.
