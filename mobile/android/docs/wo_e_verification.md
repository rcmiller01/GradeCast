# WO-E Verification

Date: 2026-08-23. Scope: mobile/android/ only. Exit check: full
`./gradlew clean assembleDebug testDebugUnitTest` from scratch, green.

Result: BUILD SUCCESSFUL in 1m 13s (clean build, no daemon).
JUnit XML: 36 suites, 216 tests, 0 failures, 0 errors, 5 skipped
(pre-existing skips). Per-suite for the touched areas:
AuthHeaderInterceptorTest 5/0, ScanSessionRepositoryTest 32/0,
CaptureViewModelTest 10/0.

## Finding 1: Bearer-capable auth seam

Fix: auth/IdentityProvider.kt now models credentials as a sealed
Credential hierarchy (UserId, BearerToken) plus an AuthHeader name/value
pair. The interface gains `authHeaders(): List<AuthHeader>` with a default
implementation that wraps the existing `userId()` as X-User-Id, so
DevIdentityProvider keeps its exact current wire behavior unchanged and
every existing test passes unmodified. A production JWT provider overrides
authHeaders() to yield "Authorization: Bearer <token>" and may also carry
its subject as X-User-Id.

AuthHeaderInterceptor.kt applies whatever the provider yields: it strips
any pre-existing values of every yielded header name first, then applies
the provider's values, so no header is ever ambiguous or duplicated. This
replaces the old X-User-Id-only stripping with per-name handling.

Tests (AuthHeaderInterceptorTest): the three pre-existing X-User-Id tests
pass unchanged; new "interceptor applies a Bearer credential as the
Authorization header" covers the JWT kind on the wire via MockWebServer;
new "interceptor strips stale Authorization headers exactly like identity
ones" covers a provider yielding both headers over stale caller values.
DevIdentityProvider and MainActivity wiring are untouched (additive only).

## Finding 2: Slab confirmFormat target validation

Fix: session/ScanSessionRepository.kt confirmFormat(asSlab = true) now
validates the passed plan against declaredPlan.slabSwitchesTo instead of
only null-checking it. Rejections are typed TransitionResult.Rejected and
leave state untouched:
- declared plan declares no slab_switches_to: rejected
- plan name does not exactly match slab_switches_to: rejected
- matching plan but deprecated == true: rejected
The correct-plan acceptance path is unchanged.

Tests (ScanSessionRepositoryTest): wrong-plan rejection (audit_single_v1
against raw_premium_v2's slab_switches_to) asserting reason and state
equality; deprecated-target rejection (slab_v1 copy marked deprecated);
no-switch-target rejection; and the existing correct-plan acceptance test
plus a new explicit one both still pass.

## Finding 3: Server-driven plan selection

Fix: ui/capture/CaptureViewModel.kt startSession() no longer references any
compiled-in plan name (the raw_premium_v1 lookup is deleted). Preference
order: (1) the session repository's effective then declared plan, since a
live session governs capture; (2) when Idle, the FIRST non-deprecated plan
in the served SlotPlansResponse order. SlotPlansResponse carries no
default-selection or entitlement field today, so the first-served-order
choice is documented in code as PROVISIONAL with a TODO(backend) asking the
backend to serve an explicit default_plan / entitlement selection. No
client-side entitlement rule was invented.

Tests (CaptureViewModelTest): all pre-existing tests pass unchanged; new
test proves a deprecated plan served first is skipped for a later live one
by served order, and a new test proves an already-declared session plan
wins over config catalog order.

## Files modified

- app/src/main/java/com/comicgrader/app/auth/IdentityProvider.kt
- app/src/main/java/com/comicgrader/app/auth/AuthHeaderInterceptor.kt
- app/src/main/java/com/comicgrader/app/session/ScanSessionRepository.kt
- app/src/main/java/com/comicgrader/app/ui/capture/CaptureViewModel.kt
- app/src/test/java/com/comicgrader/app/auth/AuthHeaderInterceptorTest.kt
- app/src/test/java/com/comicgrader/app/session/ScanSessionRepositoryTest.kt
- app/src/test/java/com/comicgrader/app/ui/capture/CaptureViewModelTest.kt

MainActivity.kt required no change: it composes DevIdentityProvider into
NetworkModule.okHttp behind the unchanged IdentityProvider interface, and
CaptureViewModel construction is unchanged. All edits elsewhere are
additive or behavior-tightening within the named files.

## Notes

- No em dashes anywhere in this document or in the changed sources' new
  comments.
- Backend follow-up (from finding 3): serve an explicit default plan or
  entitlement-based plan selection on GET /grading-pipeline/slot-plans so
  clients can drop the provisional first-served-order rule.
