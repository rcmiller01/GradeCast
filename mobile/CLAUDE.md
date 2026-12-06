# Mobile — shared constraints (iOS + Android)

Everything for native mobile development lives under `mobile/`.
`mobile/ios/` is Swift, `mobile/android/` is Kotlin. They are **separate
codebases against one shared backend**, not a shared codebase with two shells.

## Authority

This file is a **distilled working constraint list, not a specification.** The
routes, fields and error codes the apps rely on are pinned in
`mobile/wire_contract_v1.md`, which a parity test checks against the server and
the Android app. Where this file and the wire contract disagree, the wire
contract wins and this file should be fixed. Visual language, tokens and
components come from `DESIGN.md`, `DESIGN.light.md` and `design-system/`
(shared with the web app).

---

## Hard constraints

### Never regress the PWA
The existing web import workflow (front + back only) must keep working exactly
as it does today. Every change is a **new named plan or a new optional
capability, never a tightening of an existing path:** the premium photo set is
additive, and this rule applies it to the slot contract.

### Grading is server-side. Always.
The apps are **capture and display clients.** Never implement grade computation,
severity bands, deduction logic, or the 14-class taxonomy on-device. Two native
reimplementations will drift, and the failure is silent — the same book grading
differently on iPhone than on Pixel.

### Target `/grading-pipeline/*`
`/premium-grading/*` is the same router mounted twice and is documented in-tree
as legacy compatibility. Building against it is the one mistake that costs
double here.

**Exception: the collection.** The synced collection (change feed, ops, Recently deleted, the wantlist) is served
under `/api/collection/*`, the same router the PWA uses (decided 2026-10-09). Those routes are documented in
`mobile/wire_contract_v1.md` and covered by its parity test.

**Since the capture archive and the alpha (M4), Android also calls** the account routes (`/api/auth/*`,
`/account-settings/*`) and the capture archive (`/capture-submissions/*`: upload, job progress, retakes, results and
History), the same routes the web uses. Its per-view `/grading-pipeline/upload` and `/grade` calls are kept but no
tester's comic reaches them. `mobile/wire_contract_v1.md`, "Routes the Android app calls", lists every route the app
declares; its parity test fails when that list and the app's Retrofit annotations differ.

### Never hardcode what the server serves
These arrive from the backend and must not be compiled in:

- **Slot plans** — which slots, their order, requiredness, tolerances
- **Quality thresholds** — `/quality/thresholds`, including per-archetype blocks
- **Grade scale labels** — `/grading-pipeline/grade-scale`: the ladder's full names and short codes (NM/M, VF-)
- **Phase labels and flavour text** — job progress copy
- **Entitlement** — tiers, caps, what a user may do

Hardcoding any of these reintroduces exactly the drift the server-driven
decisions exist to prevent.

---

## Slot plans

Plans are **named and versioned**, and a session declares which one it runs.
Requiredness is a property of the plan, not of the book.

| Plan | Slots | Run by |
|---|---|---|
| `raw_premium_v1` | 6 — front, angled front, back, angled back, **spine**, centerfold | these apps |
| `slab_v1` | 2 — front flat, back flat | these apps, on slab detection |
| `web_import_v1` | 2 — front flat, back flat | **PWA — do not touch** |

Slab detection runs after the first accepted shot and is a **plan switch**, not
a mutation of the current plan.

## Capture archetypes

| Archetype | Guide | Verified by |
|---|---|---|
| `flat` | rectangle, square-on | quad match |
| `angled` | **trapezoid**, 30° ± 10° | quad geometry (attitude only guides) |
| `spine` | band incl. adjacent cover | head/tail edges; line-fit residual = roll |
| `centerfold` | gutter centred | quad match, loosened shadow |

- Angled views should show the cover from the side. Angle estimates are diagnostic, never a capture restriction.
- Guide the user to a **distance and height**, not to an abstract angle.
- The **flat shot calibrates the angled shot** — it supplies that book's true
  aspect ratio.
- Framing status is advisory; an open slot always uses an explicit **manual
  shutter** and never captures merely because Ready holds.
- The live preview uses a **fixed guide**. Do not render moving detector outlines, angle corrections, Ready/Locking prompts, or other per-frame changes that resize the preview.
- **Haptic confirms a saved still**; detector readiness remains diagnostic telemetry only.

## Credits

One credit is consumed when a job **delivers a usable result**. Nothing else.

Never consumed: failed grades, input-degraded results needing a retake,
in-session retakes, or editing a delivered grade. A user-initiated re-grade with
fresh photos does consume one. Slab and raw cost the same.

## Grade provenance

Four states, and the display wording must **travel with the grade into exports,
shares, and generated listings** — not just the results screen.

| State | Display |
|---|---|
| `ai` | Graded |
| `ai_human_edited` | Graded, user-adjusted |
| `self_graded` | **Self-graded** |
| `certified` | Certified |

## Visual rules

- **Teal is the only action colour.** If something is teal and not tappable, the
  system is lying.
- **The grade bands are reserved.** The six Slab Night bands (`DESIGN.md`, "Grade
  bands") encode a numeric grade and must never be borrowed for decoration,
  charts, or status. The grade number is always printed beside its colour. (This
  replaces the earlier eight-hue scale, which `DESIGN.md` superseded on 2026-10-08.)
- **Theme: Slab Night, dark and light.** The app follows the system theme by
  default; Settings -> Appearance saves a Dark or Light override per device. The
  camera viewfinder stays dark in both. Tokens come from `DESIGN.md` /
  `DESIGN.light.md` via the generated `SlabColors.kt`; a parity test fails if they
  drift.
- **Mono is semantic, not stylistic** — grades, money, deltas, quotas.
- **One primary action per screen.**
- Tokens and components: `design-system/`.

## Destinations

Four. Structure is specified; presentation is per-platform.

| Destination | Contains |
|---|---|
| Scan | capture, job progress, results, **History** |
| Collection | states, both lenses, **Tools**, visual search |
| Pulse | market brief, reports, alert settings |
| Settings | account, entitlement, notifications, permissions |

Tools are reached from **the book they act on**, not from a tab. Visual search
is a **camera affordance in the collection search field**, not a capture flow —
a free user must never think it spent a grade.

## Telemetry — required from day one

Per shot: **achieved capture angle** (not just pass/fail), which correction
fired and how often, time from framing entry to Ready, and every override with
its slot and failure count.

These are free to capture now and impossible to reconstruct later. The ±10° band
cannot be tuned from data that was never recorded.

## Specification style

Flows are **state machines**: states, transitions, entry/exit conditions, and
the data each state needs. They do **not** specify layout, navigation
containers, or control affordances.

Where behaviour depends on platform capability, the spec states a **guaranteed
outcome**, not a mechanism. "The user learns a grade is ready whether the app is
foreground, background, or killed" — how each platform achieves that is its own
business.
