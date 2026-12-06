# Ticket 04 Verification: Session + slot-plan repository

Date: 2026-08-23
Scope: `app/src/main/java/com/comicgrader/app/session/` (new, pure Kotlin) and
`app/src/test/java/com/comicgrader/app/session/`. No Android framework deps in
the session package; it depends only on the kotlinx.serialization models in
`network/ConfigModels.kt` (read-only) and kotlinx.coroutines flows.

## What was checked

- State machine is a sealed class hierarchy (`ScanSessionState`: Idle,
  Capturing(declaredPlan, effectivePlan, slots),
  BlockedPendingFormatConfirmation, ReadyToSubmit). No scattered booleans.
- Per-slot state is an enum (Empty / Captured / Accepted), so illegal per-slot
  moves are unrepresentable rather than guarded by flags.
- Effective plan handling per wire contract wo20260822H: a differing
  `effective_plan` on an upload outcome is adopted as a slab auto-switch;
  carried-over slot states remap by slot id; new ids start Empty.
- `intake_classification_blocked` routes to BlockedPendingFormatConfirmation;
  confirming raw resumes Capturing under the current plan, confirming slab
  resumes under the provided slab plan.
- Guide strings resolve per slot from the parsed fixture plans for the future
  capture UI.

Proof command:

```
cd mobile/android && JAVA_HOME=/opt/homebrew/opt/openjdk@17/libexec/openjdk.jdk/Contents/Home ANDROID_HOME=/opt/homebrew/share/android-commandlinetools ./gradlew assembleDebug testDebugUnitTest
```

Result: BUILD SUCCESSFUL. 47 unit tests across the module, 0 failures;
ScanSessionRepositoryTest contributes 28 tests (transition tables plus guide
reads plus fixture-shape checks).

Note on concurrent workers: two earlier runs failed to compile in
auth/config test files owned by another worker mid-edit; those resolved on
their own and this green run covers the whole module including them.

## Transition table

Legal transitions (each covered by a named test):

| From | Command | To | Notes |
|---|---|---|---|
| Idle | start(plan) | Capturing(plan, plan, all Empty) | only entry point |
| Capturing | capture(slotId), slot Empty or Captured | Capturing | retake stays Captured |
| Capturing | accept(slotId), slot Captured, required slots unmet | Capturing | |
| Capturing | accept(slotId), slot Captured, last required slot | ReadyToSubmit | automatic readiness; optional slots may remain uncaptured and capture is then closed |
| Capturing | onUploadOutcome(effectivePlan same or null, not blocked) | Capturing | no-op |
| Capturing | onUploadOutcome(different effective_plan, not blocked) | Capturing (switched) or ReadyToSubmit | slab auto-switch; slot states remap by id |
| Capturing | onUploadOutcome(intake_classification_blocked=true) | BlockedPendingFormatConfirmation | pendingViewId carried |
| BlockedPendingFormatConfirmation | confirmFormat(asSlab=false) | Capturing (or ReadyToSubmit if already satisfied) | |
| BlockedPendingFormatConfirmation | confirmFormat(asSlab=true, slabPlan) | Capturing under slab plan | |
| ReadyToSubmit | submit() | Idle | session consumed |
| any | reset() | Idle | always legal |

Illegal transitions (all asserted rejected with state untouched):

| From | Command | Why illegal |
|---|---|---|
| non-Idle | start(plan) | session already open |
| Idle | capture / accept / submit / onUploadOutcome | nothing is open or ready |
| Capturing | capture(unknown slotId) | slot not in effective plan |
| Capturing | capture(Accepted slot) | accepted slots are closed |
| Capturing | accept(Empty slot) | must capture first |
| Capturing | submit | required slots unmet |
| BlockedPendingFormatConfirmation | capture / accept / submit | blocked until format confirmed |
| BlockedPendingFormatConfirmation | confirmFormat(asSlab=true, slabPlan=null) | slab confirmation needs the slab plan |
| non-Blocked | confirmFormat | nothing pending |
| ReadyToSubmit | capture / accept / onUploadOutcome | submission-ready is closed |
| non-ReadyToSubmit | submit | not ready |

A final sweep drives every command against repositories in each setup state
and asserts typed results (never exceptions): rejections are represented as
`TransitionResult.Rejected`, so callers cannot crash the machine.

## Honest scope notes

- The repository is in-memory client-side view state only; persistence and
  process-death survival belong to tickets 05/11.
- Plan data comes from the captured fixture `slot_plans.json`
  (audit_single_v1, legacy_premium_v1, raw_premium_v1/v2, slab_v1,
  web_import_v1); nothing about plans is compiled into app code.
- No em dashes used in code comments or docs, per house style.
