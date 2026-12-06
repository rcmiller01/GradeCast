# WO-B verification: real still capture bound to slots

Date: 2026-08-23. Scope: mobile/android only, confined to
`app/src/main/java/com/comicgrader/app/ui/capture/`,
`app/src/main/java/com/comicgrader/app/camera/`, matching test dirs. Closes
external-review blocking finding 2: ticket 06 never takes a photograph (the
shutter only called `sessionRepository.capture(slotId)`; no takePicture, no
output file, no JPEG data, no slot-to-image association).

## Retraction of the ticket 06 claim

`docs/ticket_06_verification.md` says "the still-to-file path is wired but
unexercised". That claim was incorrect: nothing was wired. There was no
takePicture call anywhere in the codebase; `ImageCapture` was bound to the
camera but its output went nowhere, and slot capture mutated session state
with no image behind it. WO-B replaces that claim with real wiring.

## What landed

- `camera/StillCapture.kt`: the `StillCapturer` seam (`captureToFile(target,
  onResult)`), typed `StillCaptureResult` (Success(file) / Failure(message)),
  and `CameraXStillCapturer`, the hardware wrapper over a bound `ImageCapture`
  using `OutputFileOptions` JPEG file output only (no byte path, matching
  WO-A's file-path upload contract consumed by `PendingUploadFileStore` /
  `GradingPipelineUploadUseCase`). Failure deletes any partial file.
- `ui/capture/CaptureViewModel.kt`:
  - Shutter press with a capturer attached runs takePicture to an app-scoped
    file (`cache/captures/slot_<id>_<timestamp>.jpg`), binds the produced
    absolute path into `filesBySlot`, and ONLY THEN calls
    `sessionRepository.capture(slotId)`.
  - Still failure -> typed `CaptureError.StillFailed`; session rejection after
    a successful still -> `CaptureError.SessionRejected` with the file binding
    rolled back and the orphan file deleted. Session state is left clean in
    both cases; retry is just another shutter press. Never a silent success.
  - One capture in flight at a time; `shutterEnabled` is false mid-flight.
  - `onCameraFeatures()` accepts the Camera2 feature-detect result;
    `cameraFeatures` rides UI state.
  - No capturer attached = legacy session-only path, so pre-existing
    hardware-free flows are unchanged.
- `ui/capture/CaptureScreen.kt`: after `bindToLifecycle` succeeds it attaches
  a `CameraXStillCapturer` over the bound use case and invokes the previously
  dead `CameraFeatureDetection` reader (`Camera2CapabilityReader`) against the
  back camera's characteristics. Missing manual exposure or focus lock renders
  an informational degrade chip only (android/CLAUDE.md feature-detect and
  degrade); capture flow is never blocked by it. The capture-confirm haptic now
  fires on the state transition (captured-count increase) because takePicture
  completes asynchronously.

## Test evidence

Unit tests (Robolectric/JVM, no camera hardware):

- `CaptureStillBindingTest` (new): success binds file-to-slot then marks the
  session Captured (in-flight state asserted before delivery proves the
  ordering); still failure leaves filesBySlot empty, slot Empty, typed error
  set, shutter usable for retry; session rejection rolls back the binding and
  deletes the orphan file; capability state flows into UI state (including
  reset to null); shutter locked during flight with re-entry ignored; legacy
  no-capturer path unchanged.
- `CaptureScreenTest`: three new compose tests cover the degrade chip text,
  its absence when both capabilities exist, and the typed failure message with
  retry hint. All pre-existing compose tests still pass.

Full check command: `./gradlew clean assembleDebug testDebugUnitTest` from
mobile/android (JDK 17 via /opt/homebrew/opt/openjdk@17). Result from this
session's from-scratch run: BUILD SUCCESSFUL, 36 JUnit XML suites,
208 tests, 0 failures, 0 errors, 5 ignored. Capture suites:
CaptureScreenTest 7, CaptureStillBindingTest 6, CaptureViewModelTest 8.

## Hardware-only remainder (honest scope)

Still not covered by unit tests and deliberately out of scope:

- Real sensor takePicture behavior on device: JPEG content quality, flash,
  EXIF orientation, latency under low light.
- Preview rendering, focus/exposure actuation (manual exposure and focus lock
  are detected and chipped about, but no control surfaces drive them yet).
- `Camera2CapabilityReader` against live characteristics (its pure decider is
  unit-tested in `CameraFeatureDetectionTest`).
- Low-end device behavior of the whole pipeline (ticket 12 QA pass).
