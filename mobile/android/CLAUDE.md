# Android — Kotlin

Native Kotlin. Read `mobile/CLAUDE.md` first — the shared constraints apply here
in full and are not repeated. This file covers only what is Android-specific.

## Play Store requirements

- Digital subscriptions and credit packs go through **Play Billing**. Credits
  are **consumable** products; tiers are subscriptions.
- **In-app account deletion is required**, and Play also requires a
  web-accessible deletion route. Deleting the account does **not** cancel a Play
  subscription — say so and deep-link to Play's subscription management.
- The 15% rate applies below $1M annual revenue, same as iOS.

## Frameworks

| Need | Use |
|---|---|
| Capture | CameraX, with Camera2 interop where manual control is needed |
| Live angle guidance | SensorManager / rotation vector (guides only) |
| Quad / edge detection | ML Kit, or OpenCV if the geometry needs it |
| On-device OCR | ML Kit Text Recognition |
| Resumable upload | **WorkManager** with a foreground service for long transfers |
| Haptics | `VibrationEffect` / `HapticFeedbackConstants` |
| Purchases | Play Billing Library |

## Uploads

Use **WorkManager**, with a foreground service where a transfer will outlive
normal background allowances. Constraints should require network and survive
process death.

The guaranteed outcome is identical to iOS: *a submitted scan completes its
upload without the user keeping the app foregrounded.* The mechanism differs and
that is fine — do not try to mirror URLSession's shape.

Do not stack application retries on WorkManager's own backoff.

## Device variance — the constraint iOS does not have

Android spans an enormous range of camera hardware and compute. The capture
pipeline depends on reliable **quad detection and per-frame analysis**, and
low-end devices will not sustain it.

- Establish a **capability floor** and decide what happens below it: degraded
  guidance, manual-shutter-only, or an explicit unsupported message. Silently
  shipping a framing loop that cannot keep up is the worst option.
- Camera2 capabilities differ per device. Never assume manual exposure or focus
  lock is available — feature-detect and degrade.
- Test on at least one genuinely low-end device, not only flagships.

## Permissions

The runtime permission lifecycle has a state iOS lacks: **"don't ask again."**
After two denials the system dialog stops appearing entirely.

Request **in context at first capture**, use
`shouldShowRequestPermissionRationale` to decide whether to show an explanation
first, and once permanently denied route to app settings via
`ACTION_APPLICATION_DETAILS_SETTINGS`. Settings shows status and that deep link;
the ask never originates there.

Visual search is a second camera entry point and must hit the same in-context
request.

## Notifications

Poll while foreground, push (FCM) when backgrounded. Never a user-facing setting
for the mechanism.

Note `POST_NOTIFICATIONS` is itself a runtime permission on Android 13+, so the
notification opt-in is a permission request, not only a preference toggle.
