# iOS — Swift

Native Swift. Read `mobile/CLAUDE.md` first — the shared constraints apply here
in full and are not repeated. This file covers only what is iOS-specific.

## App Store requirements — these are review gates, not preferences

- **Sign in with Apple is mandatory** once any third-party sign-in (Google) is
  offered. Its absence is a routine rejection.
- **In-app account deletion is mandatory** for any app supporting account
  creation. An actual in-app path, not a link to support email.
- Deleting an account **does not cancel a StoreKit subscription.** The flow must
  say so explicitly and deep-link the user to cancel, or they will keep being
  billed and charge back.
- Digital subscriptions and credit packs go through **StoreKit**. Credits are
  **consumables**; tiers are auto-renewing subscriptions.
- Steering users to buy on the web to avoid commission is riskier than it looks.
  Don't build around it.

## Frameworks

| Need | Use |
|---|---|
| Capture | AVFoundation, manual exposure/focus lock |
| Live angle guidance | CoreMotion (guides only — quad geometry verifies) |
| Quad / edge detection | Vision (`VNDetectRectanglesRequest`) or CoreImage |
| On-device OCR | Vision (`VNRecognizeTextRequest`) |
| Resumable upload | **background `URLSession`** — survives suspension |
| Haptics | Core Haptics |
| Purchases | StoreKit 2 |

## Uploads

Use a **background `URLSession` configuration.** An in-process upload dies the
moment the user checks a message mid-scan, and five high-resolution photos take
long enough that they will.

The guaranteed outcome: *a submitted scan completes its upload without the user
keeping the app foregrounded.* URLSession is how iOS reaches it.

Do not layer application retries on top of URLSession's transport retries —
delays multiply. Handle application-level failure only.

## Permissions

`AVCaptureDevice.requestAccess` shows the system dialog **once, ever.** Request
it **in context at first capture**, after a short explanation. Settings shows
*status* plus a deep link to `UIApplication.openSettingsURLString`; the ask
itself never lives there.

Visual search is a second camera entry point — a user who does it before ever
grading must hit the same in-context request.

## Notifications

Poll while foreground, push when backgrounded. Never a user-facing setting for
the mechanism; settings exposes only "notify me when a grade is ready".

Requires APNs device-token registration — provisioning has lead time, so do it
early rather than at integration.

## Sustained-capture caveat

AVFoundation plus per-frame CV heats devices quickly and iOS will throttle under
thermal pressure. The framing loop must degrade gracefully — reduce analysis
frame rate rather than dropping guidance entirely, and never let thermal state
silently change what the gate accepts.
