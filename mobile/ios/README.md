# GradeCast iPhone app (alpha plan M5) and the supplied-photo package

**The app (15 Nov 2026).** `App/GradeCast.xcodeproj` is the real iPhone app: a SwiftUI target whose
screens live in `App/GradeCast/` (a synchronized folder: new files there are picked up without editing the
project) and whose logic lives in this package's `GradeCastKit` library. It talks to the server set in the
build settings `GRADECAST_SERVER_BASE_URL` / `GRADECAST_WEB_BASE_URL` (supplied by the builder). What it does: sign-in, sign-up with a code, sign-out, sign out everywhere and account
deletion against `/api/auth/*` (tokens in the Keychain); capture with the app's own camera or the photo
picker per served view; upload through `SuppliedPhotoUpload`'s coordinator with a foreground transport;
job progress, the result, History, the collection and the wantlist, read from the routes Android calls.

```sh
swift test --package-path mobile/ios --scratch-path /tmp/comic-ios-package
xcodebuild -project mobile/ios/App/GradeCast.xcodeproj -scheme GradeCast -configuration Debug \
  -destination 'platform=iOS Simulator,name=iPhone 18 Pro' -derivedDataPath /tmp/gradecast-ios build
```

For a private beta archive, pass `-xcconfig /path/to/PrivateBeta.xcconfig` to
`xcodebuild archive`. Keep that file outside the checkout and set both
`GRADECAST_SERVER_BASE_URL` (capture API) and `GRADECAST_WEB_BASE_URL` (web app)
to the private HTTPS endpoints. In an xcconfig, spell the scheme as
`https:/$()/` so the second slash is not parsed as a comment. Verify
`GradeCastServerBaseURL` and `GradeCastWebBaseURL` in the archived
`Products/Applications/GradeCast.app/Info.plist` before distribution.

Not yet: TestFlight (needs the developer team), a real iPhone (the camera, background upload, relaunch,
expired sign-in), Google and Apple sign-in and push (M5b). Camera photos need the API release that knows
the `ios_camera` source before their upload passes the readback check.

---

## Supplied-photo capture increment (September)

Native Swift package targeting iOS 16+, with a local simulator host. This is a
selection/review feature, not a complete iPhone app or a submitted assessment.
The host has no account, network request, background upload, grading, or model
call. A separate [upload integration module](Sources/SuppliedPhotoUpload/README.md)
now compiles and passes local contract tests, but remains unconnected to this host.
A separate [account module](Sources/SuppliedPhotoAccount/README.md) implements
native login/refresh/logout and passes 23 synthetic account tests. It is also unconnected;
actual Keychain, authenticated Host integration and device behavior remain open.

`SuppliedPhotoCore` decodes a single plan response and persists its validated typed
plan snapshot. The local host imports that JSON from a file. Future authenticated
retrieval must use the gateway-published `/grading-pipeline/slot-plans` catalog
and select the returned plan; the named single-plan route is not published there. Required views are the union of
capture/finalization flags and archive-required slots. Archive minimums cannot
relax the served capture requirements. Slot identifiers and guide text are data.

The picker requests the current asset representation. Its temporary provider
file is copied synchronously before callback access ends. Only decoded JPEGs
are accepted; HEIC/PNG are rejected without conversion. JPEG bytes and their
source/hash/time sidecar are retained and synchronized before assignment. The
atomic scan manifest is also synchronized with its parent directory. Missing
capture time stays unknown; EXIF capture dates are not parsed in this increment.
`selectedAt` is separate. `exifOrientation` remains nil when absent. The upload
adapter must encode dates as offset-aware ISO 8601, not the local persistence
encoder's representation.

Selection tokens bind asynchronous results to a scan view. Cancellation keeps
accepted/review photos; Accept advances to the next incomplete required view.
Retake and replacement keep immutable originals and explicit attempt history.
Unassigned originals retain sidecars for later reviewed recovery. No garbage
collection or archive-retention policy is implemented. A restored scan verifies
every referenced retained original; a mismatch blocks restoration without
deletion. Operate a scan through one serialized owner; the UI uses the main actor.

`SuppliedPhotoUI` presents each served guide, direct library selection,
Retake/Accept, then Accepted/Retake. It requests no Camera permission. A bounded
oriented display thumbnail loads off the main thread from the saved original;
the original is never rotated or recompressed. This increment has no zoomed
detail viewer or physical-device image-quality acceptance. Guides are rendered
from the server response: missing SPINE-edge instructions must be corrected in
the served contract, not guessed from the uploading device.

## Checks

Use private output directories to keep generated files out of Git:

```sh
swift test --package-path mobile/ios --scratch-path /tmp/comic-ios-package
xcodebuild -project mobile/ios/Host/SuppliedPhotoHost.xcodeproj \
  -scheme SuppliedPhotoHost -configuration Debug \
  -destination 'generic/platform=iOS Simulator' \
  -derivedDataPath /tmp/comic-ios-host \
  CODE_SIGNING_ALLOWED=NO ALWAYS_SEARCH_USER_PATHS=NO build
```

Open `Host/SuppliedPhotoHost.xcodeproj` to run the local host in Simulator.
Import a saved single-plan JSON response using “Open served plan JSON”; it
deliberately has no hardcoded plan or production endpoint. The host restores
its existing scan on reopening. Use generated fixture images for simulator
checks; simulator success cannot establish Camera-image preservation on iPhone.

The September 12 disposable iPhone 17 Simulator run exercised the real Photos
picker, review/retake/cancel, restart during review and after each of five accepted
views. The six generated JPEGs, including the retained rejected attempt, survived
byte-for-byte with matching decoded pixels and provenance. Root independently
verified XCTest and the retained originals. Private evidence and its replay
verifier are under `ios-photo-feature-20260912/simulator-acceptance/` in the local
Comic Grader evidence store. This does not establish physical-device or upload
acceptance.

The Host UI-test target requires a disposable simulator seeded with an empty
scan created by the real core initializer from that response, plus six generated
JPEGs in the first six Photos grid positions. It does not seed accepted photos.
Never run this fixture-dependent test against a personal simulator library.
Use a concrete simulator destination, `-parallel-testing-enabled NO` and
`ONLY_ACTIVE_ARCH=YES` when running the Host scheme's `test` action. The test
exercises the actual Photos picker, selection/review/retake/cancel, review
restoration, and five-view acceptance with restart after each acceptance.

September 12 simulator acceptance passed this flow. All six retained originals
(five accepted, one rejected) matched generated source bytes and decoded pixels.
The desktop remained locked; Xcode's supported simulator UI-test runner provided
the UI interactions. This does not establish physical-iPhone behavior or uploads.

## Still open

Authenticated plan retrieval; owner/same-comic confirmation in the host;
activation of the separate durable upload module after real background
`URLSession` acceptance, including authentication, redirects and OS reattachment;
application-level recovery and account queue/results;
device-token notifications; physical iPhone selection, permissions, orientation,
source-byte/decoded-detail comparison, and suspension/restart acceptance. Store,
account, Collection and other complete-app surfaces remain separate work.
