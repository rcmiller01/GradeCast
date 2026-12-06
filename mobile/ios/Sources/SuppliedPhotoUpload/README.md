# Supplied-photo upload integration core

Local module only; the product iOS Host does not instantiate this transport or
send account uploads. The coordinator and registry have synthetic contract tests;
private native probes are separately scoped in the September 12 continuation
report. Full five-photo native acceptance is in progress.

## Host seam

1. Restore `CaptureSession` using its current app-data location. Serialize UI
   changes, finish all pending review, and obtain an explicit same-physical-comic
   acknowledgment. Use the served plan's required-slot union.
2. Call `UploadCoordinator.prepare(directory:snapshot:originals:accountID:
   sameComicAcknowledged:)` once to freeze photo IDs, byte hashes/sizes, slot
   assignments, plan/version, provenance, and deterministic fractional ISO dates.
   Repeating preparation must match that immutable manifest. Retakes after this
   point require a separate scan; queued originals are retained.
3. Restore a transport with the same account and scan ID and the upload directory
   (its request body files live directly in that directory). Restore the
   coordinator with the current `OriginalStore`, trusted API origin, and runtime
   authorization closure. No credentials are persisted in application journals.
4. Explicitly call `resume()`. It performs create, per-slot original-file upload,
   server readback, and complete. Each operation retains its idempotency identity.
   Upload progress or archival alone never produces the `queued` phase. Readback
   must match every frozen current slot, size, hash, and source/selected time.
5. Before changing accounts, await `suspendForAccountChange()`. Cancellation is
   attempted even if saving attention state fails. The old transport is fenced
   permanently; if that same owner later returns, construct a fresh transport
   with the same identifier/journal. Never rebind an old scan to a new account.
6. The application-lifetime `UploadService` registry restores one transport and
   coordinator per account/scan independently of SwiftUI views. An eventual app
   delegate routes its exact callback through the service. Unknown or wrong-owner
   callbacks require the injected rejection handler and never acquire credentials.
   The host owns credential refresh; this module adds no automatic retry loop.
7. `processingBegan()` establishes application-processing debt before credential
   acquisition can suspend. Response processing releases background callbacks only
   after the next OS task is durably bound and resumed, or after the coordinator
   commits terminal/attention state and calls `processingCheckpoint()`. Delegate
   events must also be drained. A checkpoint is not a successful assessment.
8. Account cancellation awaits session invalidation before a replacement can
   reuse the stable identifier. Late callbacks cannot recreate a retired session.
   The registry must be shut down explicitly when its application lifetime ends;
   dropping a view reference is not session retirement.

`needsAttention` is durable and resumable after network/auth failure. A validated
completion receipt with server state `failed` preserves the job ID and manifest
hash in `needsAttention`; subsequent resume returns that known state without
retrying grading. `queued` means accepted transport handoff, not a completed
assessment. `serverSubmissionState` distinguishes queued/audit_ready/protected.
Unknown local capture time stays nil; independently returned valid EXIF time is
recorded as server-reported time, never relabeled as an authenticated timestamp.

Originals are resolved by immutable photo ID through the current OriginalStore,
not persisted absolute sandbox paths. Multipart/JSON body bindings persist a
relative filename and hash. An opaque root fingerprint prevents reattaching an
OS task created under a previous container root: that task is canceled, and a
later explicit resume reconciles/replays the same operation ID. All originals,
request files, and old-owner task receipts remain retained.

## Unresolved real background acceptance gate

The transport adds a session-level server-trust challenge gate using the immutable
origin restored from its account/scan journal. It compares the HTTPS scheme,
case-normalized hostname, and effective port (443 when omitted from the origin).
Unexpected origins, proxy challenges, unsupported authentication methods, and
challenges after account suspension are canceled. Matching challenges receive
default system handling with no supplied credential: this does not accept an
invalid certificate, install pins, or relax ATS. TLS challenges cannot enforce
the API path prefix.

This is additive hardening, **not proven complete redirect prevention**. Apple
supports [server-trust challenges in background sessions](https://developer.apple.com/forums/thread/28713),
including resuming/relaunching the app to answer them, with potential scheduling
delays. However, trust decisions are session-wide and URLSession supports
[cross-host HTTP/2 connection coalescing](https://developer.apple.com/videos/play/wwdc2018/714/).
The local policy tests do not prove a fresh challenge before every redirected
request on a reused connection. Physical-device tests with controlled HTTPS
redirect endpoints must measure zero body bytes at disallowed origins across
suspension, relaunch, port changes, and connection reuse before accepting that
security boundary.

Apple explicitly states that background URLSession tasks always follow redirects
and do not invoke the HTTP-redirection delegate. The delegate in this module cannot prevent redirects for either its background
uploads or background download readbacks. Final-origin checking
on a background response detects a redirect **after transfer**, and cannot prevent
photo bytes or request credentials from reaching another origin. Therefore the
provided `BackgroundFileTransport` is not accepted for authenticated host use.
Do not interpret its constructor's HTTPS allowlist as redirect prevention.

Primary platform reference: [Apple: Downloading files in the background](https://developer.apple.com/documentation/foundation/downloading-files-in-the-background).

Application journals exclude bearer tokens, Authorization headers, and raw server
response bodies. The operating system necessarily retains background requests,
including their credentials. The policy tests do not constitute hardware or
actual OS acceptance of this TLS gate. Cross-origin redirects, auth expiry/refresh while the
process is absent, background completion wakeups, termination/relaunch, and live
account switching remain integration acceptance criteria. A trusted upload
protocol/security boundary and actual host authentication must be resolved before
this module is activated; substituting foreground transport is not equivalent.

GET readbacks now use OS-owned download tasks with method/kind/account/origin
journal bindings. Their temporary response files are consumed synchronously with
a 2 MiB limit before the delegate returns; raw response bodies remain memory-only.
Lost responses require the existing idempotent replay/readback. Error bodies,
headers and tokens are not copied into application journals. These mechanisms
still need complete native restoration and real-account acceptance.

The local contract tests cover generated JPEG byte preservation, precise date
restart, lost create/upload/complete replies, idempotent current-asset readback,
terminal failed-job replay, invalid receipt/provenance/completion refusal,
account fences, journal-write failure cancellation, malformed queued records,
container relocation, incomplete input, and original tampering. They do not
claim OS-managed task scheduling, redirect prevention, or real grading results.
