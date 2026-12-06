STATUS: ACTIVE v1. Generated from the live OpenAPI spec at commit
33946ea52 on 2026-08-22. Regenerate with:
`cd impressable-node && .venv/bin/python -c "from app.main import app; import json; print(json.dumps(app.openapi()))"`
then re-diff this document against the result before relying on it.

# Comic Grader Mobile Wire Contract v1

Reference document. It pins the HTTP surface the native apps build against.
The OpenAPI spec at `/openapi.json` remains the machine source; this document
names the subset the apps use, the invariants tests enforce, and what changes
require a contract version bump. Parity guards in
`impressable-node/tests/test_wire_contract_parity.py` fail when this document
and the live spec drift apart.

Mode: reference (facts for lookup). Behavioral background lives in the ADRs
and PRD, linked where modes meet.

## Source of truth and pinning

- Machine spec: `GET /openapi.json` on any running backend.
- This doc pins: which paths the apps call, required request fields, response
  fields the apps may rely on, and error codes.
- A change is BREAKING if it removes or renames a pinned field, narrows a type,
  adds a required request field, or changes an error-code meaning. Breaking
  changes bump the contract version in this file's title and require a note in
  docs/architecture_decisions/.
- Additive changes (new optional response fields, new endpoints) do not bump
  the version but must be listed in the changelog section below.

## Auth

| Mechanism | When |
|---|---|
| Cognito JWT bearer | production |
| `X-User-Id` header | local dev only (`dev_auth_fallbacks_allowed()`) |
| anonymous `dev_user_123` | local dev fallback when no header |

Apps send credentials on EVERY call to a mutating endpoint. The server resolves
identity per request; session ownership is recorded at first write and checked
on plan switches.

## Routes the Android app calls

Checked 2026-11-12 (alpha plan M4.5) against every Retrofit annotation in
`mobile/android/app/src/main/java`. Test D of the parity suite fails when a
route declared there is missing here, or when this list names one the app does
not declare. "Production" means the path a signed-in tester's phone takes
today; "kept, not on the production path" means the app still declares and
compiles the call but nothing a tester does reaches it. Sections further down
give request and response detail where it is pinned.

Android binds each authenticated request to the sign-in that supplied its bearer. Token rotation
keeps that sign-in eligible to retry a 401. A new login or sign-out ends it. The token store applies
a refresh response only while the originating sign-in and token bundle are still current.
If a refresh fails temporarily, requests already issued with that attempt share the failure.
The credentials stay available and a later request can refresh immediately.

Sign-in, sign-up and the account (`auth/AuthenticationClient.kt`,
`auth/AccountClient.kt`; production):

POST /api/auth/login (email, password, device id; tokens)
POST /api/auth/refresh (the refresh token; new tokens)
POST /api/auth/logout (this device signs out)
POST /api/auth/logout-all (every device signs out)
POST /api/auth/register (email, password, invite code, the terms and privacy versions agreed to, the training choice; no tokens: the emailed link is followed first)
GET /api/auth/legal (the current terms and privacy versions)
GET /api/auth/legal/{name} (one document's text)
GET /api/auth/status (includes `support_email`, shown on the sign-in screen, and `providers`: Google's `client_id` and whether Google and Apple are on)
POST /api/auth/provider/{provider} (Continue with Google: Credential Manager's ID token, the raw nonce, device id; tokens as login, or 409 `signup_required` and the same token again with the invite code, the terms and privacy versions and the training choice)
POST /api/auth/provider/redeem (Continue with Apple: the browser hand-off's one-time code and the verifier, device id; answers as the token route, 409 included)
POST /api/auth/password-reset/request (email; the link is followed on the web)
POST /api/auth/resend-verification (email)
POST /api/auth/delete-account (password; an account made through Google or Apple sends `confirm: "DELETE"` instead; everything goes at once)
GET /api/auth/me (`has_password`, which decides how deletion is confirmed; absent means the account has one)
GET /account-settings/entitlement (plan, included books left, the account's own model key state)
GET /account-settings/gcd-search (the comics catalogue, for the wantlist's add form; "Title #issue" as query and issue_number)
GET /account-settings/result-email (the "ready" email choice)
PUT /account-settings/result-email (change it)

Served configuration (`network/ComicGraderApi.kt`, `network/GradeScaleApi.kt`;
production):

GET /grading-pipeline/slot-plans
GET /grading-pipeline/guide-strings
GET /quality/thresholds
GET /grading-pipeline/grade-scale

Capture and upload (`network/CaptureIntakeApi.kt`, used by
`upload/CaptureUploadUseCase.kt` through `WorkManagerUploadCarrier.capture`;
production). One submission per comic, one archived photo per slot, server
receipts before the phone deletes its copies:

POST /capture-submissions (create the submission)
PUT /capture-submissions/{submission_id}/slots/{slot} (one photo, multipart; returns a byte count and SHA-256 receipt)
POST /capture-submissions/{submission_id}/events:batch (capture telemetry)
POST /capture-submissions/{submission_id}/complete (starts the grading job; returns its id)
POST /capture-submissions/quality-check (advisory quality preview of one photo; used by the retake flow)

Job progress, recovery and retakes (`network/ComicGraderApi.kt`,
`network/CaptureRecoveryApi.kt`, `network/CaptureIntakeApi.kt`; production):

GET /capture-submissions/jobs/{job_id} (job state and served phase copy; once the job is complete it carries `submission_id` and `result: null`, and the result is read from the route below)
GET /capture-submissions/latest-job ("Resume last submission")
POST /capture-submissions/jobs/{job_id}/retry (a failed job, again)
GET /capture-submissions/retake-plans/pending
GET /capture-submissions/{submission_id}/retake-plan
POST /capture-submissions/{submission_id}/retake-plan:begin
POST /capture-submissions/{submission_id}/retake-plan:complete
GET /capture-submissions/{submission_id}/assets/{asset_id} (an archived photo, shown in a retake)

Results and History (`results/ResultClient.kt`, alpha plan M4.2; production):

GET /capture-submissions/audit-queue (History: `state=all&order=newest`, paged by `cursor`)
GET /capture-submissions/{submission_id}/result (where the comic stands; a grade only once its audit is locked)
POST /capture-submissions/{submission_id}/result (locks the grade after a completed audit; the audit itself is on the web)

The collection (`collection/sync/`; production, by the account's sync mode,
detail in "Collection change feed" below):

GET /api/collection/sync-mode
GET /api/collection/changes
POST /api/collection/ops (delete, restore, purge, empty, edit, and the one-time create)
POST /api/collection/wantlist (add a wanted comic; alpha plan M2.5 and M4.5)

Market values (`collection/sync/MarketValue.kt`, the book page's PriceCharting
card, 2026-11-15; production). The same routes the web's card uses, by the
node's collection id. A 404 on reading means the account does not see values
(or the comic is not found) and the app shows no card. Picking which
PriceCharting comic it is stays on the web; the app sends no search or match:

GET /api/collection/{item_id}/market-value (the match, the value at the published grades below and above the locked grade, `no_price`, and `history`, one point a day, oldest first)
POST /api/collection/{item_id}/market-value/refresh (empty JSON body; today's prices, same answer; 409 before the pick, 502 when PriceCharting does not answer, each with a `detail` the app shows)
GET /api/collection/market-values (every matched comic's value by comic id, for the Dashboard's total; 404 when the account does not see values)

Kept, not on the production path (`network/ComicGraderApi.kt`, reached only
through `WorkManagerUploadCarrier.canonical`, `PresignedUploadClient` or the
submission engine's fallback when a capture upload returns no job id):

POST /grading-pipeline/upload
POST /grading-pipeline/grade
POST /premium/uploads/presign

## Canonical surface: /grading-pipeline/*

This router serves the slot plans, guide strings and grade scale the phones
read. It also holds the per-view upload and grade routes below, which the
Android app no longer uses for a tester's comic: since the capture archive,
uploads go to `/capture-submissions` (see "Routes the Android app calls").
The identical router is mounted a second time under `/premium-grading/*` as a
legacy compatibility mirror; building new mobile code against it is
prohibited (mobile/CLAUDE.md).

### Slot plans and guides

GET /grading-pipeline/slot-plans
Returns `{plans: [{name, version, deprecated, slab_switches_to, slots: [...]}]}`.
Each slot carries its base fields (`id`, `archetype`, `order`,
`required_for_capture`, `required_for_finalization`, `guide_text_key`) plus a
resolved `guide` object (wo20260822G): `{key, title, body}`. Missing catalog
entries fall back to key-as-title with an empty body; serving never breaks.
Deprecated plans are included but flagged. Apps render capture checklists from
this alone. Never compile slot lists into the app.

GET /grading-pipeline/slot-plans/{name}
Same shape for one plan, top level `{name, ...plan, slots}`. Errors:
404 `{code: "unknown_slot_plan"}`.

GET /grading-pipeline/guide-strings
Returns `{catalog_version, strings: {key: {title, body}}}` (wo20260822G).
Prefetch once per session. Missing keys fall back to key-name rendering
server-side.

GET /grading-pipeline/grade-scale
Returns `{version, rungs: [{grade, grade_str, label, short}]}`, highest grade
first: the grade ladder with each rung's full name (`label`, e.g. "Near
Mint/Mint") and the short code printed beside a grade (`short`, e.g. "NM/M").
Unauthenticated and cacheable (`Cache-Control: public, max-age=3600`).
Best-effort display data: clients cache the last good copy, never block on it,
and print the grade alone until they have it. The node only produces grades on
these rungs; a hand-adjusted grade between rungs takes the rung below.

### Collection change feed

The collection is owned by the node; the phone keeps a synced cache (docs/PLAN_20261009_one_collection_android_sync.md).
This surface lives under `/api/collection`, the same router the web app uses (a documented exception to the
`/grading-pipeline/*` rule). Bearer token only; every row is the caller's.

GET /api/collection/sync-mode
Returns `{mode, reads, writes}` for the signed-in account: `mode` is `off`, `read_only` or `full`; `reads` is whether the change feed answers; `writes` is whether
`/api/collection/ops` answers. Never cached (`Cache-Control: no-store`). The node decides (per-account lists and a default in the node's environment, read on every
request); the phone only asks, and keeps the last answer it got. `off` is the default. Anything unreadable on the node's side means `off`.

GET /api/collection/changes
Query: `cursor` (int, default 0, `0` = full sync) and `limit` (1-500, default 500). Returns
`{items, purged, cursor, has_more}` in one cursor order. `items` are collection rows (`id`, `title`, `issue_number`,
`publisher`, `year`, `gcd_issue_id`, `state`, `grade`, `grade_source`, `fmv_value`, `fmv_last_updated`, `purchase_price`,
`notes`, `tags`, `job_id`, `capture_submission_id`, `updated_at`, `deleted_at`, `change_seq`, ...). A row with `deleted_at`
set is a tombstone (the comic is in Recently deleted). `purged` lists ids removed for good (Delete forever, Empty, the
30-day purge): drop them from the cache. Store the returned `cursor` and send it back; repeat while `has_more` is true.
The 30-day purge writes one entry for many ids, so a page can list more `purged` ids than `limit` in that case.
Writes go through `POST /api/collection/ops` below. While the account's mode is `off` this feed answers 403 `{detail: {code: "collection_sync_disabled", mode}}`.

POST /api/collection/ops
Body `{ops: [...]}`, at most 100 per request. Each op: `op_id` (client-generated, 1-64 chars, unique per account), `type`, and
`item_id` / `ids` / `fields` / `edited_at` as the type needs. Types: `create` (item_id = an id the phone chose, `fields`: see below; used once to move a phone's old local collection onto the node), `delete` (item_id, optional `deleted_at`; into Recently deleted), `restore` (item_id),
`purge` (ids; Delete forever, only comics already in Recently deleted), `empty` (all of the caller's deleted comics), `edit`
(item_id + `fields`). Ops run in order and each stands alone. Returns `{results: [{op_id, status, ...}]}` with status
`applied` (with the resulting `item`, `purged` ids for purge/empty, `possible_duplicate` for restore), `duplicate` (this `op_id`
was applied before: the stored result comes back and nothing changes, so retrying after a timeout is always safe), `not_found`
(nothing of the caller's matches), or `rejected` with `reason`: `field_not_editable`, `invalid_value`, `no_fields`, `deleted`
(an edit on a deleted comic: delete wins, restore first), `server_error`. Editable fields are the user's own: `purchase_price`,
`notes`, `location`, `state` (owned/wishlist/disposed) and `tags`; grade, identity, value and ids are never editable. Newest edit
wins per field by `edited_at` (ISO, defaults to now, clamped to server time): an older edit than the one on record is dropped for
that field and listed in `ignored_fields`, and the returned `item` is the winner.

`create` fields: `title` (required), `issue_number`, `publisher`, `year`, `state`, `grade` (0-10, needs `grade_source`), `grade_source` (`ai_fuzzy`, `ai_full`, `ai_premium`, `manual`, `certified`), `certification_number`, `notes`, `purchase_price`, `location`, `tags`, `comic_id` (the phone's own id, kept for reference), `created_at` (the original added date, clamped to now) and `deleted_at` (the row arrives already in Recently deleted with its original delete date). Anything else is `field_not_editable`. `item_id` must be a UUID: a repeated upload of the same id answers `duplicate` and never makes a second copy, an id that belongs to another account is `rejected` (`id_in_use`). A `delete` may carry `deleted_at` (clamped to now) so a comic the phone had already deleted keeps its original date and its 30 days do not restart. Malformed requests are 422 before any op runs. Unless the account's mode is `full` the request is refused with 403 `{detail: {code: "collection_sync_disabled", mode}}` and nothing is applied.

POST /api/collection/wantlist
The wantlist (alpha plan M2.5): a wanted comic is a collection row in the state `wishlist`, so it arrives in the change
feed, is removed with an ops `delete` (into Recently deleted for 30 days), and moves into the collection with an ops
`edit` of `state` to `owned`. This route is how one is added. Body: `title` (required, 1-300 characters, not blank),
`issue_number` (string, default `""`, at most 30), `publisher` (string, default `""`, at most 200), `year` (1800-2100 or
null), `variant` (at most 200 or null), `gcd_issue_id` (positive or null), `notes` (at most 10,000 or null). Send `""`,
not null, for an empty issue or publisher. Returns `{item, created}`: `item` is the collection row (its own shape, with
`id`, `title`, `issue_number`, `publisher`, `year`, `state`, `notes`, `created_at`, ...; no `change_seq`), and `created`
is false when the same issue was already on the account's wantlist (same `gcd_issue_id`, else the same title, issue and
variant, case and spacing ignored), in which case that entry comes back unchanged. Two devices adding at once take turns
per account. Not gated by the sync mode. Errors: 401, 422 (validation). The phone needs a connection to add and never
queues an add (as on the web); it shows the answer at once and the feed's copy replaces it. Not the `/wantlist/...`
routes, which are an operator-only deal-alert feature.

### Capture session

POST /grading-pipeline/upload
multipart/form-data. Required: `file`, `comic_id`, `view`. Optional:
`slot_plan` (first declaration locks; conflict gives 409
`conflict_slot_plan`), identity fields (`series_name`, `issue_number`,
`publisher`, `year`), `quality_acknowledged`.
Response `ViewUploadStatus`. Fields apps may rely on: `view`, `uploaded`,
`quality_gate` (full evidence with verdict plus failing_checks),
`intake_evidence`, `slab_metadata`, `slab_book_window`, `grading_ready`,
`effective_plan` (the plan actually governing the session after any slab
auto-switch), `intake_classification_blocked` (true when the intake VLM
could not resolve raw-versus-slab format and needs user confirmation,
NOT when a slab was confirmed), plus dimension/filename fields.
Errors: 400 non-image or empty file, 403 tier, 422 with structured detail:
`view_not_in_slot_plan`, `upload_quality_blocked` (with failing_checks and
retake_guidance), or a validation errors list.

Session ownership rule (wo20260822F): first upload creates the session bound
to the caller. Status probes never create sessions. Plan switches are
owner-only; foreign callers get 404.

GET /grading-pipeline/session/{comic_id}
Returns `PremiumSessionStatus`: `views[]`, `required_views[]`,
`optional_views[]`, `ready_to_grade`, `slot_plan`,
`plan_switched_at`, `plan_switch_reason` (currently set ONLY by the slab
auto-switch; manual switch-plan calls do not stamp these fields),
`slab_metadata`, `intake_evidence_by_view`, `metadata_edits`,
`cover_identity_evidence`.
`identity_match_verdict`, `identity`.
Absent comic returns a default empty status (200), never an error, never
creates one.

Slab auto-switch client obligation (wo20260822H): after ANY upload or poll,
if `slot_plan` differs from the plan you declared, refetch slot-plans and
re-render remaining slots. Treat `effective_plan` on upload responses and
`slot_plan`/`plan_switched_at`/`plan_switch_reason` on status as the truth;
never assume your declared plan still governs.

POST /grading-pipeline/sessions/{comic_id}/switch-plan
JSON body `{to}`. Owner-only, lookup-only, one-way raw to `slab_switches_to`
only. Errors: 401 unauthenticated, 404 unknown or foreign session,
409 `plan_switch_not_allowed`.

### Grading jobs

POST /grading-pipeline/grade
form-urlencoded: `comic_id` plus optional identity fields. Gates readiness
first: 422 `{message: "Missing required views", missing[], uploaded[]}` when
the session's declared plan is not satisfied. Success returns
`PremiumJobStatus`.

POST /grading-pipeline/grade-sync
form-urlencoded: `comic_id`. Synchronous grade; same readiness gate. Mobile
apps should prefer the async job flow above.

GET /grading-pipeline/job/{job_id}
Poll job state, returns `PremiumJobStatus`. Phase labels come from the job
payload; apps display served copy verbatim (never hardcode progress copy).

### Grade records

GET /grading-pipeline/grades
List grade records for the caller.

GET /grading-pipeline/grades/{record_id}
Returns `GradeRecordDetailResponse`.

POST /grading-pipeline/grades/{record_id}/confirm
form-urlencoded: optional `collection_item_id`. Returns
`GradeRecordResponse`.

POST /grading-pipeline/grades/{record_id}/feedback
JSON `FeedbackRequest`. Returns `FeedbackResponse`.

## Quality pre-check

POST /quality/check
multipart/form-data (`file`, optional `view`). Returns
`UploadQualityGateEvidence`: `verdict` pass/warn/block, `allowed`,
`issues[]` each `{issue, severity, score, message, details}`,
`recommendations[]`, `resolved_archetype`, `policy_version`.
Advisory only. The upload-time server gate is authoritative.

POST /quality/check-base64
JSON `QualityCheckRequest` (`image_base64` payload, optional `view`).
Same response shape as /quality/check.

GET /quality/thresholds
Serves the live threshold configuration, including per-archetype blocks.
Clients fetch and render these; they never compile thresholds in.

POST /capture-submissions/quality-check
Authenticated multipart/form-data (`view`, `file`) preview of the capture
submission gate. Returns `UploadQualityGateEvidence`, never archives or accepts
the uploaded bytes, and disables response caching.

## Legacy premium-jobs surface

Naming note: the canonical upload presign lives on the UPLOADS surface, not
jobs. Older audit/import flows documented it under `/premium/jobs/presign`;
the live path is POST /premium/uploads/presign. Both surfaces below remain
live for audit continuity; new mobile code targets /grading-pipeline/*.

POST /premium/uploads/presign
JSON `PresignRequest`. Returns `PresignResponse` with upload targets.

Stored upload objects are fetched through the uploads object route
(`/premium/uploads/object/{full_path:path}`), which is registered but
excluded from the machine OpenAPI spec.

POST /premium/jobs/finalize
JSON `FinalizeRequest`. Returns `FinalizeResponse`.

GET /premium/jobs/{job_id}
Returns `JobStatusResponse`.

POST /premium/jobs/{job_id}/collection
Owner-scoped, idempotent retry for saving a completed premium grade to the
collection. Returns `collection_item_id` and `user_id`; non-final or audit-only
jobs return 409, while a temporarily unavailable result/save returns 503.

GET /premium/jobs/{job_id}/images/{slot}
Returns a stored job image.

GET /premium/jobs/import-history
Returns `JobImportHistoryResponse`.

GET /premium/jobs/import-ready-results
Returns `JobImportReadyResultsResponse`.

These serve undeclared-plan sessions with LEGACY slot names in responses
(front_cover/back_cover) and canonical names for plan-declared sessions.

## Invariants (tested, not aspirational)

1. Status GET never creates a session or mutates state.
2. Upload validates view against the DECLARED plan even when the field is
   omitted on later uploads.
3. switch-plan is owner-only, lookup-only, one-way raw to slab.
4. Slot plans are data: adding a slot or plan is config, validated at startup.
5. Guide strings resolve server-side; clients receive rendered text, both in
   slot-plans `guide` objects and via /guide-strings.
6. Quality policy version travels in every gate payload
   (`policy_version`, currently `upload_quality_gate_v2`).
7. PWA's web_import_v1 path is byte-compatible: no tightening, ever.
8. Slab auto-switch is reported, never silent: `effective_plan` and
   `slot_plan` always reflect the governing plan, and switches carry
   `plan_switched_at` and `plan_switch_reason`.

## Changelog

- 2026-11-15 (M5b, later): Android reads `GET /api/auth/me` `has_password`; an account without a password deletes
  itself with `POST /api/auth/delete-account` `{"confirm": "DELETE"}` after typing DELETE. No breaking change.
- 2026-11-15 (M5b): the Android sign-in and sign-up screens offer Continue with Google
  (`POST /api/auth/provider/{provider}`) and Continue with Apple through the web hand-off
  (`POST /api/auth/provider/redeem`, returning to `<applicationId>://signin?code=`), when `GET /api/auth/status`
  `providers` turns them on; contract in `docs/PLAN_20261115_m5b_sign_in_contract.md`. No breaking change.
- 2026-11-15: added "Market values" to "Routes the Android app calls": the Android book page reads
  `GET /api/collection/{item_id}/market-value` and asks for today's prices with
  `POST /api/collection/{item_id}/market-value/refresh`, the routes the web uses. No breaking change.
- 2026-11-15 (later): the Dashboard adds up the PriceCharting values with `GET /api/collection/market-values`, the web list's route. No breaking change.
- 2026-11-12 (alpha plan M4.5): added "Routes the Android app calls", every route the Android app declares, checked by
  parity Test D in both directions. New in it since M4.1 and M4.2: the account routes under `/api/auth` (register,
  legal, status, password reset, resend verification, logout-all, delete-account) and `/account-settings`
  (entitlement, result email), History and the result under `/capture-submissions`, and the job's `submission_id`.
  Added `POST /api/collection/wantlist`, which the phone now calls. The per-view `/grading-pipeline/upload` and
  `/grade` and `/premium/uploads/presign` are marked as kept but not on the production path: phones upload to
  `/capture-submissions`. No breaking change.
- 2026-10-09: added `GET /grading-pipeline/grade-scale` (served grade labels).
- 2026-10-09: ops gain `create` (client-chosen id, for the phone migration) and a dated `delete`.
- 2026-10-09: added `GET /api/collection/sync-mode`; the change feed and ops are gated by the account's mode.
- 2026-10-09: added `POST /api/collection/ops` (delete, restore, purge, empty, edit; idempotent by op_id).
- 2026-10-09: added `GET /api/collection/changes` (collection change feed, phase 1 of the sync plan).

- v1 (regenerated 2026-08-22, commit 33946ea52): full regeneration from the
  live OpenAPI spec. Corrections: status DRAFT to ACTIVE; pin moved from
  11f6c3566 to 33946ea52; wo20260822G/H marked executed; presign path
  corrected from /premium/jobs/presign to /premium/uploads/presign; slot
  `guide` objects added; `effective_plan` and `intake_classification_blocked`
  added to upload response pins; grade-sync, grades, confirm, feedback,
  thresholds, check-base64, uploads/object, import-ready-results enumerated.
  Prior entry: initial pin at commit 11f6c3566 covering the wo20260822A-H
  surface.
