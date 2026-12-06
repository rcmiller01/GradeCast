# Ticket 07 Verification: Framing guidance pipeline

Status: flat, angled, and centerfold guidance are implemented. Live CameraX
Y-plane detection now feeds the Ready gate, and the visual guide overlay is
implemented and proven on the emulator plus a Pixel 10 Pro Fold. Real-comic
calibration and genuine low-end-device proof remain open.

## 2026-09-04 B2 guide geometry follow-up

`GuideOverlayGeometry` now sizes every target against the complete 4:3 image
visible in the preview's FIT_CENTER viewport. Flat guidance starts at the
planned 94% usable-image height and keeps at least a 1% edge border in the
tested folded and unfolded viewport mappings. Angled guidance is enlarged to
94% of the near edge and 64% of the available depth while retaining its
2:3 far-to-near taper and in-bounds corners. Centerfold dimensions remain
unchanged. The overlay remains a visual border only; the saved native JPEG is
not cropped or rewritten to the guide.

The focused JVM geometry suite covers the 94% flat plan, minimum border,
convexity, in-bounds corners, portrait/landscape FIT_CENTER bounds, and
folded/unfolded viewport mappings. Physical Pixel 10 Pro Fold evidence for
real comics, glossy bags, glare, and no clipped edge/corner is still required.

The dedicated spine slot from the older `raw_premium_v1` plan was not revived.
`mobile/PRD_mobile_v1.md` supersedes it for mobile v1 with `raw_premium_v2`,
where angled views carry the spine signal and centerfold remains required.

## 2026-08-24 continuation

- `LuminanceQuadDetector` samples the CameraX Y plane into a bounded grid,
  adapts to border luminance, ranks viable components by proximity to the
  guide center, and produces an ordered quad plus a dominant internal vertical
  feature. Flat/angled views keep separated regions separate; centerfold alone
  closes narrow gutter gaps.
- The detector accounts for ImageProxy rotation, non-zero buffer positions,
  padded row strides, narrow gutter gaps, featureless frames, and trapezoids.
- `CaptureScreen` uses `STRATEGY_KEEP_ONLY_LATEST`, closes every ImageProxy in
  `finally`, and shuts down its analyzer executor on disposal.
- `CenterfoldStrategy` requires a square-on open-book quad and a visible gutter
  within the center band. Guidance remains one correction at a time.
- `CaptureGuideOverlay` draws a dashed flat, angled, or centerfold target plus
  the mapped live quad, corner anchors, and detected centerfold gutter.
  `GuideOverlayGeometry` matches PreviewView's explicit `FIT_CENTER` transform.
- **Superseded 2026-09-04 by WO-2026-09-04-B:** framing and the five-frame hold
  are advisory. The user explicitly presses the shutter for every still; a
  captured slot remains closed until its exact saved JPEG is accepted or
  rejected, so correction/Ready oscillation cannot capture or replace a photo.
- Preview-space target alignment requires the selected candidate to occupy the
  visible guide. A laptop at the edge no longer satisfies Ready when paper is
  inside the target.
- Flat acceptance is deliberately strict for evidence shots: roll above 3
  degrees and taper above the narrow flat band stay in correction rather than
  reaching Ready.
- The plan picker and bottom controls use camera-safe surface scrims, the five
  served slots use a scrollable single-line tab row, and capture navigation is
  retained across activity recreation.
- Analyzer exceptions retain the explicit detector-unavailable/manual-shutter
  path. The server remains authoritative for captured-still quality.

## What was checked

- Classification correctness on synthetic quads at known angles:
  square-on rectangle classifies Flat (roll survives to 8 deg), tilted
  trapezoid classifies Angled with estimated tilt within 1.5 deg of true
  across 15-45 deg, non-convex and degenerate quads are None, mid-taper
  shapes fall in a hysteresis band classified None so jitter cannot flap
  archetypes frame to frame.
- Angle estimation model: the flat shot calibrates the angled shot.
  `estimateTiltDeg` inverts acos(meanWidth / calibratedFullWidth); the band is
  30 deg +/- 10 deg per mobile/CLAUDE.md. Square-on is a failure for the
  angled slot and produces the tilt correction.
- Ready-hold: fires exactly on the Nth consecutive good frame (N = 5), any
  miss resets the streak, fires again after another full streak.
- Capability floor: sustained slow frames (simulated throttling, per PRD)
  trip the floor after a full window of mostly-slow frames; isolated slow
  frames do not; fast frames clear it. While active, guidance degrades to the
  floor banner and auto-Ready never completes; the ViewModel keeps the shutter
  usable as manual-only.
- Guidance-message selection: table-tested per archetype. Exactly one
  correction at a time, never a checklist. Correction telemetry records each
  distinct firing only.
- Telemetry recorded from day one: achieved capture angle, correction fired
  (id + archetype), time from framing entry to Ready, capability-floor trips.
  Transport is a no-op logging sink until a real upload path exists.
- Pixel detector: synthetic luma frames cover a centered dark gutter, an
  angled trapezoid, a featureless rejection, 90-degree sensor rotation,
  non-zero plane-buffer position, and padded row stride.
- Centerfold: missing/off-center gutter corrections and five-frame Ready hold
  are tested through both the strategy and `CaptureViewModel`.
- Overlay geometry: complete-frame FIT_CENTER mapping, explicit border floors,
  gutter interpolation, and convex target shapes for all supported archetypes
  are pure JVM tests.
- Visible emulator review: API 35 virtual-scene camera in portrait, landscape,
  and a 720x1280 compact display. The active `raw_premium_v2` plan and all five
  slots survive rotation. The installed WorkManager gate remains passing.
- Physical Pixel 10 Pro Fold review: the capture route survives folded
  1080x2364 and unfolded 2076x2152 hinge transitions. Target geometry preserves
  comic-cover aspect on both displays, remains above bottom controls, and keeps
  background visible around the target. Dark-theme scrims and all five tabs
  remain readable.
- Physical paper/background calibration: an edge laptop did not cause an
  additional capture; deliberately angled paper stayed in `square_on`/rotation
  correction; squared paper reached Ready near 0-1.6 degrees and issued exactly
  one still.

## Commands that prove it

From `mobile/android/`:

```
bash ./gradlew :app:testDebugUnitTest :app:assembleDebug :app:assembleRelease
```

Result on 2026-08-24: BUILD SUCCESSFUL. JUnit XML contains 277 unit tests,
0 failures, 0 errors, and 6 intentional live-test skips across 48 XML files.
Both debug and release APKs assembled.

## Remaining physical scope

- Physical paper-on-table and background-distraction runs are complete on the
  Pixel 10 Pro Fold. They do not prove behavior across glossy comics, dark
  covers, bags/boards, glare, or cover-edge wear; those remain real-comic gates.
- Folded acquisition was noisier than unfolded acquisition during the paper
  run, though the stricter gate stayed fail-closed and only squared alignment
  captured. Recheck both states with representative comics before sign-off.
- Haptic feel was not assessed.
- The capability floor is verified by synthetic throttled frame timings, per
  the PRD; no low-end hardware was exercised here (android/CLAUDE.md asks for
  one genuinely low-end device before ship).
