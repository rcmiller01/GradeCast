---
version: alpha
name: Slab Night (light)
description: Light theme of the Slab Night design system for Comic Grader. Same token names and components as DESIGN.md; light values.
colors:
  primary: "#006f66"
  surface-page: "#f3f4f6"
  surface: "#ffffff"
  surface-raised: "#eef0f2"
  surface-hover: "#e8ebee"
  surface-selected: "#e0f0ed"
  surface-sheet: "#ffffff"
  surface-inverse: "#20252c"
  scrim: "rgba(15,18,21,.42)"
  text-primary: "#14181d"
  text-secondary: "#434b56"
  text-muted: "#5c6570"
  text-disabled: "#9aa2ac"
  text-on-accent: "#ffffff"
  text-inverse: "#e9ecef"
  accent: "#006f66"
  accent-hover: "#005c55"
  accent-pressed: "#004c46"
  accent-subtle: "#dcefeb"
  accent-border: "#8cc9bf"
  accent-inverse: "#3fc8b4"
  focus-ring: "#006f66"
  border-subtle: "#e3e6ea"
  border: "#d5d9de"
  border-strong: "#7a838e"
  border-input: "#737c87"
  success: "#365c0e"
  success-subtle: "#e5f1dc"
  danger: "#c0303a"
  danger-subtle: "#fbe7e8"
  danger-border: "#eeb4b8"
  on-danger: "#ffffff"
  warning: "#7f5300"
  warning-subtle: "#fbf0d6"
  warning-border: "#e2c47c"
  info: "#1f5fbf"
  info-subtle: "#e3edfb"
  offline: "#46566a"
  offline-subtle: "#e6ebf1"
  offline-border: "#c3ccd7"
  sev-minor: "#4a5361"
  sev-moderate: "#9a6400"
  sev-negligible: "#8a939e"
  chart-value: "#007a70"
  chart-fill: "rgba(0,122,112,.12)"
  chart-invested: "#6b7480"
  chart-grid: "#e3e6ea"
  chart-bar: "#6f7984"
  chart-track: "#eef0f2"
  chart-slab: "#2c333c"
  chart-raw: "#8a939e"
  range-fill: "#c3c9d0"
  skeleton: "#e1e5ea"
  skeleton-hi: "#eef1f4"
  skeleton-strong: "#d5dae0"
  cover-edge: "rgba(16,24,40,.16)"
  focus-glow: "rgba(0,111,102,.18)"
  sticky-edge: "rgba(16,24,40,.12)"
  band-1: "#a68000"
  on-band-1: "#0d1013"
  band-2: "#2588c1"
  on-band-2: "#0d1013"
  band-3: "#2b50bd"
  on-band-3: "#ffffff"
  band-4: "#9c520d"
  on-band-4: "#ffffff"
  band-5: "#8e1a58"
  on-band-5: "#ffffff"
  band-6: "#6a677c"
  on-band-6: "#ffffff"
typography:
  display:
    fontFamily: Space Grotesk
    fontSize: 40px
    fontWeight: 600
    lineHeight: 1.05
    letterSpacing: -0.02em
    fontFeature: '"tnum" 1'
  headline-lg:
    fontFamily: Space Grotesk
    fontSize: 26px
    fontWeight: 600
    lineHeight: 1.15
    letterSpacing: -0.015em
  headline-md:
    fontFamily: Space Grotesk
    fontSize: 18px
    fontWeight: 600
    lineHeight: 1.25
  title:
    fontFamily: Space Grotesk
    fontSize: 15px
    fontWeight: 600
    lineHeight: 1.3
  body-md:
    fontFamily: Instrument Sans
    fontSize: 14px
    fontWeight: 400
    lineHeight: 1.45
  body-sm:
    fontFamily: Instrument Sans
    fontSize: 13px
    fontWeight: 400
    lineHeight: 1.4
  caption:
    fontFamily: Instrument Sans
    fontSize: 12px
    fontWeight: 500
    lineHeight: 1.35
  label-caps:
    fontFamily: Instrument Sans
    fontSize: 11px
    fontWeight: 600
    lineHeight: 1.2
    letterSpacing: 0.06em
  numeric:
    fontFamily: Instrument Sans
    fontSize: 13.5px
    fontWeight: 600
    lineHeight: 1.2
    fontFeature: '"tnum" 1'
  grade-number:
    fontFamily: Space Grotesk
    fontSize: 12.5px
    fontWeight: 700
    lineHeight: 1
    fontFeature: '"tnum" 1'
  mono:
    fontFamily: IBM Plex Mono
    fontSize: 12px
    fontWeight: 500
    lineHeight: 1.4
rounded:
  xs: 3px
  sm: 6px
  md: 8px
  lg: 12px
  xl: 16px
  full: 999px
spacing:
  "1": 4px
  "2": 8px
  "3": 12px
  "4": 16px
  "5": 20px
  "6": 24px
  "8": 32px
  "10": 40px
components:
  app-background:
    backgroundColor: "{colors.surface-page}"
    textColor: "{colors.text-primary}"
    typography: "{typography.body-md}"
  page-secondary-text:
    backgroundColor: "{colors.surface-page}"
    textColor: "{colors.text-secondary}"
  page-meta:
    backgroundColor: "{colors.surface-page}"
    textColor: "{colors.text-muted}"
    typography: "{typography.caption}"
  card:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.text-primary}"
    rounded: "{rounded.lg}"
    padding: 16px
  card-secondary-text:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.text-secondary}"
    typography: "{typography.body-sm}"
  card-meta:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.text-muted}"
    typography: "{typography.caption}"
  card-outline:
    backgroundColor: "{colors.border-subtle}"
    height: 1px
  table-rule:
    backgroundColor: "{colors.border}"
    height: 1px
  table-header:
    backgroundColor: "{colors.surface-raised}"
    textColor: "{colors.text-secondary}"
    typography: "{typography.caption}"
    height: 40px
  table-row:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.text-primary}"
    typography: "{typography.numeric}"
    height: 52px
  table-row-hover:
    backgroundColor: "{colors.surface-hover}"
    textColor: "{colors.text-primary}"
  table-row-hover-meta:
    backgroundColor: "{colors.surface-hover}"
    textColor: "{colors.text-muted}"
  table-row-selected:
    backgroundColor: "{colors.surface-selected}"
    textColor: "{colors.text-primary}"
  table-row-selected-meta:
    backgroundColor: "{colors.surface-selected}"
    textColor: "{colors.text-muted}"
  table-sticky-edge:
    backgroundColor: "{colors.sticky-edge}"
    width: 10px
  button-primary:
    backgroundColor: "{colors.primary}"
    textColor: "{colors.text-on-accent}"
    typography: "{typography.body-sm}"
    rounded: "{rounded.md}"
    height: 36px
    padding: "0 14px"
  button-primary-hover:
    backgroundColor: "{colors.accent-hover}"
    textColor: "{colors.text-on-accent}"
  button-primary-pressed:
    backgroundColor: "{colors.accent-pressed}"
    textColor: "{colors.text-on-accent}"
  button-secondary:
    backgroundColor: "{colors.surface-raised}"
    textColor: "{colors.text-primary}"
    rounded: "{rounded.md}"
    height: 36px
  button-secondary-border:
    backgroundColor: "{colors.border-strong}"
    width: 1px
  button-disabled-label:
    backgroundColor: "{colors.text-disabled}"
    height: 1px
  button-danger:
    backgroundColor: "{colors.surface-raised}"
    textColor: "{colors.danger}"
    rounded: "{rounded.md}"
    height: 36px
  button-danger-border:
    backgroundColor: "{colors.danger-border}"
    width: 1px
  button-danger-solid:
    backgroundColor: "{colors.danger}"
    textColor: "{colors.on-danger}"
    rounded: "{rounded.md}"
    height: 36px
  focus-ring:
    backgroundColor: "{colors.focus-ring}"
    width: 2px
  focus-glow:
    backgroundColor: "{colors.focus-glow}"
    width: 4px
  input:
    backgroundColor: "{colors.surface-raised}"
    textColor: "{colors.text-primary}"
    rounded: "{rounded.md}"
    height: 36px
    padding: "0 12px"
  input-placeholder:
    backgroundColor: "{colors.surface-raised}"
    textColor: "{colors.text-muted}"
  input-border:
    backgroundColor: "{colors.border-input}"
    width: 1px
  filter-chip:
    backgroundColor: "{colors.surface-raised}"
    textColor: "{colors.text-secondary}"
    rounded: "{rounded.full}"
    height: 30px
  filter-chip-selected:
    backgroundColor: "{colors.accent-subtle}"
    textColor: "{colors.text-primary}"
    rounded: "{rounded.full}"
  filter-chip-selected-border:
    backgroundColor: "{colors.accent-border}"
    width: 1px
  link:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.accent}"
  nav-indicator-active:
    backgroundColor: "{colors.accent-subtle}"
    textColor: "{colors.accent}"
    rounded: "{rounded.xl}"
    width: 64px
    height: 32px
  fab-scan:
    backgroundColor: "{colors.accent}"
    textColor: "{colors.text-on-accent}"
    rounded: "{rounded.xl}"
    height: 56px
  bottom-sheet:
    backgroundColor: "{colors.surface-sheet}"
    textColor: "{colors.text-primary}"
    rounded: "{rounded.xl}"
  dialog:
    backgroundColor: "{colors.surface-sheet}"
    textColor: "{colors.text-primary}"
    rounded: "{rounded.xl}"
    width: 452px
    padding: 24px
  dialog-body:
    backgroundColor: "{colors.surface-sheet}"
    textColor: "{colors.text-secondary}"
    typography: "{typography.body-md}"
  scrim:
    backgroundColor: "{colors.scrim}"
  snackbar:
    backgroundColor: "{colors.surface-inverse}"
    textColor: "{colors.text-inverse}"
    rounded: "{rounded.md}"
    height: 48px
  snackbar-action:
    backgroundColor: "{colors.surface-inverse}"
    textColor: "{colors.accent-inverse}"
  value-gain:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.success}"
    typography: "{typography.numeric}"
  tag-gain:
    backgroundColor: "{colors.success-subtle}"
    textColor: "{colors.success}"
    rounded: "{rounded.xs}"
  value-loss:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.danger}"
    typography: "{typography.numeric}"
  error-panel:
    backgroundColor: "{colors.danger-subtle}"
    textColor: "{colors.danger}"
    rounded: "{rounded.lg}"
  tag-self-graded:
    backgroundColor: "{colors.warning-subtle}"
    textColor: "{colors.warning}"
    rounded: "{rounded.xs}"
    height: 22px
  tag-self-graded-border:
    backgroundColor: "{colors.warning-border}"
    width: 1px
  info-banner:
    backgroundColor: "{colors.info-subtle}"
    textColor: "{colors.info}"
    rounded: "{rounded.md}"
  info-text:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.info}"
  banner-offline:
    backgroundColor: "{colors.offline-subtle}"
    textColor: "{colors.text-primary}"
    rounded: "{rounded.md}"
  banner-offline-icon:
    backgroundColor: "{colors.offline-subtle}"
    textColor: "{colors.offline}"
  banner-offline-border:
    backgroundColor: "{colors.offline-border}"
    width: 1px
  defect-ring-minor:
    backgroundColor: "{colors.sev-minor}"
    width: 2px
  defect-ring-moderate:
    backgroundColor: "{colors.sev-moderate}"
    width: 2px
  defect-ring-negligible:
    backgroundColor: "{colors.sev-negligible}"
    width: 2px
  chart-value-line:
    backgroundColor: "{colors.chart-value}"
    height: 2px
  chart-value-area:
    backgroundColor: "{colors.chart-fill}"
  chart-invested-line:
    backgroundColor: "{colors.chart-invested}"
    height: 1.5px
  chart-gridline:
    backgroundColor: "{colors.chart-grid}"
    height: 1px
  chart-bar:
    backgroundColor: "{colors.chart-bar}"
    height: 10px
  chart-track:
    backgroundColor: "{colors.chart-track}"
    height: 10px
  chart-split-slabbed:
    backgroundColor: "{colors.chart-slab}"
    height: 8px
  chart-split-raw:
    backgroundColor: "{colors.chart-raw}"
    height: 8px
  grade-range-fill:
    backgroundColor: "{colors.range-fill}"
    height: 8px
  grade-pill-label:
    backgroundColor: "{colors.surface-raised}"
    textColor: "{colors.text-primary}"
    rounded: "{rounded.sm}"
    height: 22px
  grade-pill-top:
    backgroundColor: "{colors.band-1}"
    textColor: "{colors.on-band-1}"
    typography: "{typography.grade-number}"
    rounded: "{rounded.sm}"
  grade-pill-near-mint:
    backgroundColor: "{colors.band-2}"
    textColor: "{colors.on-band-2}"
    typography: "{typography.grade-number}"
    rounded: "{rounded.sm}"
  grade-pill-very-fine:
    backgroundColor: "{colors.band-3}"
    textColor: "{colors.on-band-3}"
    typography: "{typography.grade-number}"
    rounded: "{rounded.sm}"
  grade-pill-fine:
    backgroundColor: "{colors.band-4}"
    textColor: "{colors.on-band-4}"
    typography: "{typography.grade-number}"
    rounded: "{rounded.sm}"
  grade-pill-very-good:
    backgroundColor: "{colors.band-5}"
    textColor: "{colors.on-band-5}"
    typography: "{typography.grade-number}"
    rounded: "{rounded.sm}"
  grade-pill-low:
    backgroundColor: "{colors.band-6}"
    textColor: "{colors.on-band-6}"
    typography: "{typography.grade-number}"
    rounded: "{rounded.sm}"
  cover-thumb:
    backgroundColor: "{colors.surface-raised}"
    textColor: "{colors.text-muted}"
    rounded: "{rounded.xs}"
    width: 32px
  cover-edge:
    backgroundColor: "{colors.cover-edge}"
    width: 1px
  cover-skeleton:
    backgroundColor: "{colors.skeleton}"
    rounded: "{rounded.xs}"
  skeleton-highlight:
    backgroundColor: "{colors.skeleton-hi}"
  skeleton-strong:
    backgroundColor: "{colors.skeleton-strong}"
  surface-raised-panel:
    backgroundColor: "{colors.surface-raised}"
    textColor: "{colors.text-secondary}"
  deleted-row:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.text-primary}"
    typography: "{typography.body-md}"
    height: 52px
  deleted-row-meta:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.text-muted}"
    typography: "{typography.caption}"
  deleted-row-expiring:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.warning}"
    typography: "{typography.caption}"
  deleted-row-hover-expiring:
    backgroundColor: "{colors.surface-hover}"
    textColor: "{colors.warning}"
  deleted-row-hover-restore:
    backgroundColor: "{colors.surface-hover}"
    textColor: "{colors.accent}"
  deleted-row-hover-delete:
    backgroundColor: "{colors.surface-hover}"
    textColor: "{colors.danger}"
  deleted-row-selected:
    backgroundColor: "{colors.surface-selected}"
    textColor: "{colors.text-primary}"
  restore-action:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.accent}"
    typography: "{typography.body-sm}"
    height: 30px
  delete-forever-action:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.danger}"
    typography: "{typography.body-sm}"
    height: 30px
  button-empty-deleted:
    backgroundColor: "{colors.surface-raised}"
    textColor: "{colors.danger}"
    rounded: "{rounded.md}"
    height: 36px
  retention-note:
    backgroundColor: "{colors.info-subtle}"
    textColor: "{colors.text-primary}"
    rounded: "{rounded.md}"
    padding: "12px 16px"
  restored-snackbar:
    backgroundColor: "{colors.surface-inverse}"
    textColor: "{colors.text-inverse}"
    rounded: "{rounded.md}"
    height: 48px
  dialog-delete-forever:
    backgroundColor: "{colors.surface-sheet}"
    textColor: "{colors.text-primary}"
    rounded: "{rounded.xl}"
    width: 452px
    padding: 24px
  dialog-delete-forever-confirm:
    backgroundColor: "{colors.danger}"
    textColor: "{colors.on-danger}"
    rounded: "{rounded.md}"
    height: 36px
---

## Overview

Light theme companion to `DESIGN.md` (Slab Night). It uses the same semantic token names, the same typography, spacing, radii and component map, and only the colour values differ. It exists because the DESIGN.md format holds one colour set per file. Generated from `tools/themes.py`; do not edit by hand. All rationale, rules and the Compose mapping live in `DESIGN.md`.

### Decisions (Robert, 2026-10-08)

These five points are settled; the rest of this file is written to match them.

1. **Default theme is System** on both the PWA and Android: the app follows the OS. A Dark or Light override in Settings → Appearance is saved per device.
2. **Deletes are recoverable for 30 days.** A delete shows a 10-second undo (toast on the PWA, snackbar on Android). After that, the comic sits in **Recently deleted** for 30 days, where it can be restored with all its data. See Components → Recently deleted.
3. **The light-theme Top band stays the deeper gold #a68000.** It reads a little mustard next to slab gold, and that is accepted as is.
4. **The camera viewfinder stays dark** (#07090b) in the light theme.
5. **Light-theme cards keep their soft shadow.** This is the one accepted exception to audit R17's flat rule; dark stays flat.

## Colors

The page is cool grey #f3f4f6, cards are white, and teal #006f66 is the accent. Gain is #365c0e and loss #c0303a. Bands keep their dark-theme hue families with deeper fills: gold #a68000 (mustard-leaning, accepted as is), sky #2588c1, royal #2b50bd, burnt orange #9c520d, deep rose #8e1a58, pewter #6a677c. Ink on the bands is dark on gold and sky, white on the rest. 155 required pairs, **0 failures**. Lowest: text 4.71:1 (`danger` on `surface-hover`), UI boundary 3.11:1 (`sev-negligible` on `surface`), band fill 3.07:1 (`band-1` on `surface-hover`), ink on band 4.88:1, chart mark 3.11:1.

## Elevation & Depth

White cards on the grey page get a 1 px `border-subtle` inset plus a soft two-layer shadow. Overlays use `0 12px 32px rgba(16,24,40,.18)` plus a hairline. Raised elements (table header, inputs, chips) sit one step darker, recessed. The card shadow is the accepted exception to audit R17's flat rule (decided 2026-10-08).

## Components

Identical to `DESIGN.md`. Every component reads the same token names. The Recently deleted spec is repeated here so the light file stands on its own; its token table shows dark / light values.

### Recently deleted (30-day restore)

Every delete is soft for 30 days. The comic leaves the collection, totals, charts and saved views straight away. It keeps its record, grades, defect photos, price history and audit trail in **Recently deleted** until it is restored, deleted forever, or purged automatically 30 days after the delete. Only **Delete forever**, **Empty Recently deleted** and the 30-day purge are permanent.

#### Flow

1. **Delete from the collection.** A single row (row ⋮ → Delete) is deleted at once, with no dialog. Two or more rows open the count-stating confirm dialog first. The dialog note now reads: "You can undo for 10 seconds, or restore from Recently deleted for 30 days." (The existing confirm render still shows the earlier copy, "You can undo for 10 seconds after deleting.")
2. **Undo for 10 seconds.**
   - PWA: a toast ("2 comics deleted · ASM #129, Giant-Size X-Men #1 · Undo").
   - Android: an M3 Snackbar ("Giant-Size X-Men #1 deleted · Undo", `SnackbarDuration` set to 10 s).
   - Undo puts the rows back exactly where they were.
3. **After 10 seconds**, the comics are in Recently deleted with a 30-day clock that started at the delete.
4. **Restore, Delete forever, or let the purge run.**

#### Entry points (one primary per platform)

| Platform | Primary entry point | Notes |
|---|---|---|
| PWA desktop | **Left rail → "Recently deleted"**, the last item of the Saved views group, below a divider so it never mixes with your own saved views. Trash icon, with a count when there is anything in it. | Always visible, even when empty (count hidden), so the 30-day promise can be found before it's needed. |
| PWA mobile | **Collection app bar ⋮ → "Recently deleted"**, with the count beside the label. | The bottom nav keeps its five items. |
| Android | **Collection top app bar ⋮ (overflow) → "Recently deleted"**, with the count beside the label. | Opens a full screen with a back arrow, not a sheet. The NavigationBar is unchanged. |

No other entry points: the undo toast and snackbar don't link here, and there is no Settings item.

#### URL and navigation

- **PWA:** `/collection/deleted`. Query keys follow the collection rules (R6): `q`, `sort` (`expires` | `deleted` | `title` | `fmv`), `dir`, `page`, `size`. Defaults are omitted, so the default view is plain `/collection/deleted` (expires, soonest first). Keystrokes use `replace` and discrete changes `push`.
- **Selection is not in the URL.** As in the collection, it is in memory and is cleared on navigation and after any action.
- **Android:** route `collection/deleted`, with the same keys in `SavedStateHandle`.
- **Page header:** "Recently deleted" (t-h1), then "7 comics · $9,850 FMV" (text-muted), then the retention note.

#### Retention note (always shown above the list)

An `info-subtle` banner with an `info` clock icon and `text-primary` copy:

> Comics you delete stay here for 30 days. After that they're deleted forever, along with their grades, defect photos and price history.

#### List row

| Part | PWA desktop (table) | Android / PWA mobile (list row) | Tokens |
|---|---|---|---|
| Select | Checkbox column, sticky with Comic | Long-press to enter selection mode; a checkbox then replaces the cover | `border-strong`; checked `accent` |
| Cover | 32 px `Cover` (2:3, skeleton, missing fallback) | 40 dp `Cover` | `surface-raised`, `cover-edge` |
| Title / issue | "The Amazing Spider-Man #129" plus "Marvel · 1974" | Same, two lines | `text-primary`, `text-muted` |
| Grade | Grade pill with label (22 px) | Grade pill | `band-N` / `on-band-N`, label on `surface-raised` |
| FMV | Right-aligned, tabular, value as of the delete | Right-aligned under the pill | `text-primary`, `numeric` |
| Deleted / days left | "Deleted Oct 2 · 24 days left" | Same, on the meta line | `text-muted`. 3 days or fewer: clock icon + "Expires in 2 days" / "Expires tomorrow" / "Expires today" in `warning` (number + words, never colour alone) |
| Actions | **Restore** (secondary button, small), then ⋮ → **Delete forever** | Trailing **Restore** text button (`accent`); ⋮ → **Delete forever** | Restore: `surface-raised` + `border-strong` / `accent` text. Delete forever: `danger` text |
| Hover / selected | `surface-hover` / `surface-selected` + checked box | Pressed `surface-hover`; selected `surface-selected` | All row text, Restore, the countdown and Delete forever are checked on both |

- **Days left** is `30 − whole days since the delete`, counted in the node's time zone. "1 day left" is singular, and on the last day it reads "Expires today".
- **Desktop columns, in order:** checkbox, Comic (sticky), Grade, FMV, Deleted, Expires (sorted), actions. The data-table rules apply: tabular numbers, sticky header, `aria-sort`, "—" for nulls, density preference.

#### Sort, select and bulk actions

- **Default sort is soonest to expire first** (`sort=expires&dir=asc`, omitted from the URL), so the comics about to be lost are on top. Other sorts: Recently deleted (newest first), Title, FMV.
- **Bulk select:**
  - The header checkbox selects the page; a "Select all 7" link selects everything.
  - The PWA shows the batch bar (`accent-subtle`): "3 selected · $5,150 FMV · **Restore** · **Delete forever…**".
  - Android shows a contextual top app bar: "3 selected", then Restore and Delete forever icons with labels, then close.
- **Empty Recently deleted…** is a danger outline button (`danger` text, `danger-border` ring) at the right of the page header on desktop, and the last item in the screen's ⋮ menu on Android and PWA mobile. It is disabled (`text-disabled`) when the list is empty.

#### Restore

- **Single:** Restore on the row. **Bulk:** Restore in the batch bar or contextual bar. No confirm: restoring is safe, and deleting again is one action.
- **What comes back:** the comic returns to the collection with all its data: grade and grade history, sub-scores, defects and defect photos, price history, purchase details, notes and audit trail. It keeps its original Added date. The activity log gets "Restored". Totals, charts and saved views recompute, and price history is backfilled at the next nightly price update.
- **Feedback:** toast or snackbar on `surface-inverse` with `text-inverse` copy and an `accent-inverse` action:
  - "Restored The Amazing Spider-Man #129 · View". View opens the comic in the collection.
  - Bulk: "Restored 3 comics · View" opens the collection filtered to those three.
- **The original box or location no longer exists:**
  - The comic is restored to **Unassigned** (no box).
  - The toast says so: "Restored to Unassigned · Box 2 no longer exists".
  - Bulk: "Restored 3 comics · 1 moved to Unassigned".
  - The comic's detail page shows an `info` tag "Location: Unassigned" until you set one.
  - A saved view the comic used to match picks it up again through its filters. Nothing is restored "into" a view.
- **Duplicates:** if a comic with the same cert number was added while this one was deleted, restore still goes ahead and both rows get an `info` "Possible duplicate" tag.

#### Delete forever and Empty Recently deleted (permanent)

- **Delete forever** (single from the row ⋮, or bulk from the batch bar) always opens a confirm dialog (`dialog` on `surface-sheet`, `scrim` behind, `shadow-overlay`):
  - **Title** names the book: "Delete The Amazing Spider-Man #129 forever?" For more than one: "Delete 3 comics forever?"
  - **Body:** "This can't be undone. Their grades, defect photos and price history will be erased." Then the books, each with cover, title, grade pill and FMV (up to 5, then "+ 4 more").
  - **Buttons:** Cancel (secondary, focused by default; Esc and a scrim click also cancel) and **Delete forever** / **Delete 3 forever** (`button-danger-solid`: `danger` fill, `on-danger` label).
  - **After confirming there is no undo.** The plain toast or snackbar ("Deleted forever", or "3 comics deleted forever") has no action button.
- **Empty Recently deleted:** the same dialog pattern.
  - Title: "Empty Recently deleted?"
  - Body: "All 7 comics ($9,850 FMV) will be deleted forever. This can't be undone." The list shows the first 5 books.
  - Button: **Empty Recently deleted** (danger solid).
  - Afterwards: "Recently deleted emptied", with no undo.

#### Automatic purge after 30 days

- **When:** a node job runs daily at 03:00 node time and permanently removes every comic deleted 30 or more days earlier, with its grades, photos and history. If the node was off at 03:00, the job runs at the next start-up.
- **What it never does:** purge early. Only Delete forever and Empty Recently deleted remove things before day 30.
- **Notice:** no prompt or notification. The countdown on every row is the warning, and the activity log records "3 comics removed after 30 days". Clients drop purged rows at the next sync.

#### States

| State | Copy and treatment | Tokens |
|---|---|---|
| Empty | Trash icon tile. "Nothing in Recently deleted". "Comics you delete stay here for 30 days, then they're removed for good." Button: **Back to collection** (secondary). The retention note is hidden; Empty is disabled. | `surface`, `text-primary`, `text-muted`, `border-strong` |
| Loading | After 300 ms, 5 skeleton rows matching density (cover, two lines, pill, FMV), with `aria-busy="true"`. | `skeleton`, `skeleton-hi`, `skeleton-strong` |
| Error | Inline panel with `role="alert"`: "Couldn't load Recently deleted", then the real error ("Failed to fetch. The grading node didn't respond.") and the last successful sync, then **Retry**. Cached rows stay visible below when there are any. | `danger-subtle`, `danger`, `danger-border`, `text-primary` |
| Offline | Offline banner in the flow: "Offline · Restore and Delete forever need the grading node. Reconnect to make changes." Cached rows are shown; Restore, Delete forever and Empty are disabled. Days left keep counting from the cached delete date. | `offline-subtle`, `offline-border`, `offline`, `text-disabled` |
| No results (search) | "No deleted comics match “hulk”", then **Clear search**. | as collection |
| Restore or delete failed | Toast or snackbar "Couldn't restore ASM #129 · Retry". The row stays in the list. | `surface-inverse`, `accent-inverse` |

#### Tokens and contrast for each part (dark / light)

| Part | Tokens (dark / light) | Contrast (dark / light) |
|---|---|---|
| Row text | `text-primary` #e9ecef / #14181d on `surface` #171b20 / #ffffff | 14.59 / 17.82 |
| Deleted · days left | `text-muted` #8f99a5 / #5c6570 on surface, hover, selected | 5.99 / 5.91 · hover 4.60 / 4.94 · selected 5.10 / 5.03 |
| Expiring soon | `warning` #e9b949 / #7f5300 on surface, hover, selected | 9.47 / 6.69 · 7.29 / 5.59 · 8.07 / 5.69 |
| Restore (text button) | `accent` #3fc8b4 / #006f66 on surface, hover, selected | 8.35 / 6.06 · 6.42 / 5.06 · 7.11 / 5.15 |
| Restore (secondary button) | `text-primary` #e9ecef / #14181d on `surface-raised` #20252c / #eef0f2, ring `border-strong` #79828e / #7a838e | 13.00 / 15.60, ring 4.45 / 3.84 |
| Delete forever (link) | `danger` #f07a7f / #c0303a on surface, hover, selected, sheet | 6.42 / 5.64 · 4.94 / 4.71 · 5.47 / 4.79 · 5.72 / 5.64 |
| Delete forever / Empty (confirm button) | `on-danger` #1a0708 / #ffffff on `danger` #f07a7f / #c0303a | 7.23 / 5.64 |
| Empty Recently deleted… (outline) | `danger` #f07a7f / #c0303a on `surface-raised` #20252c / #eef0f2, ring `danger-border` #6b3a35 / #eeb4b8 | 5.72 / 4.93 |
| Retention note | `text-primary` #e9ecef / #14181d / icon `info` #7db4ff / #1f5fbf on `info-subtle` #182538 / #e3edfb | 13.02 / 15.09 · icon 7.24 / 5.16 |
| Restored / Deleted forever toast | `text-inverse` #171b20 / #e9ecef and `accent-inverse` #006f66 / #3fc8b4 on `surface-inverse` #e9ecef / #20252c | 14.59 / 13.00 · 5.11 / 7.44 |
| Confirm dialog | `text-primary` #e9ecef / #14181d / `text-secondary` #b4bcc6 / #434b56 on `surface-sheet` #20252c / #ffffff | 13.00 / 17.82 · 8.04 / 8.83 |
| Selected row | `surface-selected` #1a2b2b / #e0f0ed + checked box (`accent`) | text 12.43 / 15.16 |

Every pair above is in `contrast.md` for both themes; the hover pairs for Restore, the countdown and Delete forever were added for this screen. There are no new colour tokens. In `DESIGN.md` and `DESIGN.light.md` the components are `deleted-row`, `deleted-row-meta`, `deleted-row-expiring`, `deleted-row-hover-*`, `restore-action`, `delete-forever-action`, `button-empty-deleted`, `retention-note`, `restored-snackbar` and `dialog-delete-forever`, each with its light values in the light file.

**No render was added.** The page reuses rendered parts: the table, batch bar, confirm dialog, undo toast and snackbar, and the states boards. This spec plus the token table pins it down.
