---
version: alpha
name: Slab Night
description: Comic Grader final design system. Covers first, one teal accent, six colour-blind-safe grade bands. Dark-first with an equal light theme; same semantic token names, values swap. This file carries the dark values; DESIGN.light.md carries light.
colors:
  primary: "#3fc8b4"
  surface-page: "#0f1215"
  surface: "#171b20"
  surface-raised: "#20252c"
  surface-hover: "#2a3038"
  surface-selected: "#1a2b2b"
  surface-sheet: "#20252c"
  surface-inverse: "#e9ecef"
  scrim: "rgba(5,7,9,.62)"
  text-primary: "#e9ecef"
  text-secondary: "#b4bcc6"
  text-muted: "#8f99a5"
  text-disabled: "#5f6874"
  text-on-accent: "#06201c"
  text-inverse: "#171b20"
  accent: "#3fc8b4"
  accent-hover: "#5fd6c4"
  accent-pressed: "#7ae0d0"
  accent-subtle: "#183230"
  accent-border: "#2c5a53"
  accent-inverse: "#006f66"
  focus-ring: "#7ae0d0"
  border-subtle: "#2c323a"
  border: "#363d46"
  border-strong: "#79828e"
  border-input: "#757e8a"
  success: "#9cd36c"
  success-subtle: "#1f2a17"
  danger: "#f07a7f"
  danger-subtle: "#33201f"
  danger-border: "#6b3a35"
  on-danger: "#1a0708"
  warning: "#e9b949"
  warning-subtle: "#2e2816"
  warning-border: "#6b5a26"
  info: "#7db4ff"
  info-subtle: "#182538"
  offline: "#a9b8c9"
  offline-subtle: "#1e252e"
  offline-border: "#3d4855"
  sev-minor: "#d7dde4"
  sev-moderate: "#e9b949"
  sev-negligible: "#8f99a5"
  chart-value: "#3fc8b4"
  chart-fill: "rgba(63,200,180,.16)"
  chart-invested: "#8f99a5"
  chart-grid: "#2c323a"
  chart-bar: "#9aa4b0"
  chart-track: "#20252c"
  chart-slab: "#c6ccd4"
  chart-raw: "#6b7480"
  range-fill: "#4a525d"
  skeleton: "#20252c"
  skeleton-hi: "#29303a"
  skeleton-strong: "#262c34"
  cover-edge: "rgba(255,255,255,.06)"
  focus-glow: "rgba(63,200,180,.25)"
  sticky-edge: "rgba(0,0,0,.45)"
  band-1: "#f7e08a"
  on-band-1: "#0d1013"
  band-2: "#b7deff"
  on-band-2: "#0d1013"
  band-3: "#5f9cf5"
  on-band-3: "#0d1013"
  band-4: "#ee9443"
  on-band-4: "#0d1013"
  band-5: "#df5f8c"
  on-band-5: "#0d1013"
  band-6: "#aaa3bc"
  on-band-6: "#0d1013"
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

Slab Night is the final design system for Comic Grader: covers first, graphite or paper chrome, one teal accent, and six grade bands that read without colour vision. The feel is a well-lit long box. Dark is the home theme, the one Robert picked. Light is an equal peer, not an afterthought: it uses the **same semantic token names**, and only the values swap. Every screen, state and component in the mockups renders in both from the same HTML (`?theme=light|dark`). Both themes pass the same contrast and colour-vision checks (see `contrast.md`).

Desktop is dense, built for working through 41 books (or 4,000) in a real table. Phones keep the same tokens and shapes, with Material 3 structure on Android.

**How the two themes live in this file.** The DESIGN.md format (alpha) has one `colors` map and no notion of modes. So the front matter holds the **dark** values. The **light** values for the same names are in the table under Colors, and in the companion `DESIGN.light.md`. That file has an identical component map with light values and lints separately with 0 errors and 0 warnings. A tool that reads only this file gets a correct, complete dark theme. A tool that needs light reads the companion. `tools/themes.py` is the single source for both files, `theme.css`, `contrast.md` and the Compose tables, so the two can't drift apart.

### Decisions (Robert, 2026-10-08)

These five points are settled; the rest of this file is written to match them.

1. **Default theme is System** on both the PWA and Android: the app follows the OS. A Dark or Light override in Settings → Appearance is saved per device.
2. **Deletes are recoverable for 30 days.** A delete shows a 10-second undo (toast on the PWA, snackbar on Android). After that, the comic sits in **Recently deleted** for 30 days, where it can be restored with all its data. See Components → Recently deleted.
3. **The light-theme Top band stays the deeper gold #a68000.** It reads a little mustard next to slab gold, and that is accepted as is.
4. **The camera viewfinder stays dark** (#07090b) in the light theme.
5. **Light-theme cards keep their soft shadow.** This is the one accepted exception to audit R17's flat rule; dark stays flat.

## Colors

### Principles

- **One teal accent** (`accent`, alias `primary`) marks what you can act on: primary buttons, links, focus, selection, the active nav item. It is never decorative and never a data colour. The portfolio value line is the one exception: it is the app's own number.
- **Gain is yellow-green and loss is red, both well away from teal.** In B, gain #5fd39a sat next to teal #3fc8b4 (ΔE00 10.8 normal, **2.3 tritan**). Gain is now #9cd36c (dark) / #365c0e (light): LCh hue about 127°, against teal's 181–185°. Teal vs gain is ≥11.3 ΔE00 in every vision type in both themes. Gains always carry “+” and losses a real “−”.
- **Loss red is kept away from the rose band** (LCh hue 22–27° vs rose 352–1°). A signed red number also never sits in a pill slot, so it can't be mistaken for a VG grade.
- **Surfaces:** in dark, three steps get lighter as they come forward. In light, the page is cool grey #f3f4f6, cards are white, and soft shadows carry elevation. `surface-hover` is a state layer, not a fourth level. `surface-selected` is a teal-tinted neutral for selected rows. `surface-sheet` is for dialogs, sheets, menus and tooltips. `surface-inverse` is for snackbars.
- **Borders:** `border-subtle` and `border` are decorative hairlines. Cards never rely on them alone: in dark they also step in surface, and in light they also cast a shadow. `border-strong` (buttons, checkboxes, segmented controls) and `border-input` (fields) reach at least 3:1 on every surface they sit on.
- **Text:** primary, secondary and muted all pass 4.5:1 on every surface, including hover, selected and sheet. `text-disabled` is exempt under WCAG 1.4.3 and is never used for information.

### Light and dark values (same names)

**Surfaces**

| Token | Dark | Light | Role |
|---|---|---|---|
| `surface-page` | #0f1215 | #f3f4f6 | App/page background (level 0) |
| `surface` | #171b20 | #ffffff | Cards, table body, list (level 1) |
| `surface-raised` | #20252c | #eef0f2 | Table header, inputs, chips, pill label (level 2) |
| `surface-hover` | #2a3038 | #e8ebee | Hover / pressed state layer |
| `surface-selected` | #1a2b2b | #e0f0ed | Selected table row / list row |
| `surface-sheet` | #20252c | #ffffff | Bottom sheets, dialogs, menus, tooltips |
| `surface-inverse` | #e9ecef | #20252c | Snackbar / toast |
| `scrim` | rgba(5,7,9,.62) | rgba(15,18,21,.42) | Behind sheets and dialogs |

**Text**

| Token | Dark | Light | Role |
|---|---|---|---|
| `text-primary` | #e9ecef | #14181d | Primary text |
| `text-secondary` | #b4bcc6 | #434b56 | Secondary text |
| `text-muted` | #8f99a5 | #5c6570 | Muted text, captions, table meta |
| `text-disabled` | #5f6874 | #9aa2ac | Disabled text (WCAG-exempt) |
| `text-on-accent` | #06201c | #ffffff | Label on accent fills |
| `text-inverse` | #171b20 | #e9ecef | Text on surface-inverse |

**Accent (the only accent)**

| Token | Dark | Light | Role |
|---|---|---|---|
| `accent` | #3fc8b4 | #006f66 | Actions, links, active nav, selection |
| `accent-hover` | #5fd6c4 | #005c55 | Accent hover |
| `accent-pressed` | #7ae0d0 | #004c46 | Accent pressed |
| `accent-subtle` | #183230 | #dcefeb | Selected chip / nav indicator / batch bar fill |
| `accent-border` | #2c5a53 | #8cc9bf | Outline of accent-subtle fills (decorative) |
| `accent-inverse` | #006f66 | #3fc8b4 | Action text on surface-inverse (Undo) |
| `focus-ring` | #7ae0d0 | #006f66 | 2px focus ring, 2px offset |
| `focus-glow` | rgba(63,200,180,.25) | rgba(0,111,102,.18) | Input focus glow |

**Borders**

| Token | Dark | Light | Role |
|---|---|---|---|
| `border-subtle` | #2c323a | #e3e6ea | Hairline dividers (decorative) |
| `border` | #363d46 | #d5d9de | Card / panel outline (decorative) |
| `border-strong` | #79828e | #7a838e | Outline buttons, checkboxes, segmented (>=3:1) |
| `border-input` | #757e8a | #737c87 | Text inputs, selects (>=3:1) |

**States**

| Token | Dark | Light | Role |
|---|---|---|---|
| `success` | #9cd36c | #365c0e | Gain (always signed +) |
| `success-subtle` | #1f2a17 | #e5f1dc | Success banner fill |
| `danger` | #f07a7f | #c0303a | Loss (always signed −), destructive |
| `danger-subtle` | #33201f | #fbe7e8 | Error panel fill |
| `danger-border` | #6b3a35 | #eeb4b8 | Error panel outline (decorative) |
| `on-danger` | #1a0708 | #ffffff | Label on destructive button |
| `warning` | #e9b949 | #7f5300 | Warnings, self-graded, glare |
| `warning-subtle` | #2e2816 | #fbf0d6 | Warning banner fill |
| `warning-border` | #6b5a26 | #e2c47c | Warning outline (decorative) |
| `info` | #7db4ff | #1f5fbf | Info, sync, neutral notices |
| `info-subtle` | #182538 | #e3edfb | Info fill |
| `offline` | #a9b8c9 | #46566a | Offline / node unreachable |
| `offline-subtle` | #1e252e | #e6ebf1 | Offline banner fill |
| `offline-border` | #3d4855 | #c3ccd7 | Offline outline (decorative) |

**Defect severity (rings in lists)**

| Token | Dark | Light | Role |
|---|---|---|---|
| `sev-minor` | #d7dde4 | #4a5361 | Minor defect ring |
| `sev-moderate` | #e9b949 | #9a6400 | Moderate defect ring |
| `sev-negligible` | #8f99a5 | #8a939e | Negligible defect ring |

**Charts**

| Token | Dark | Light | Role |
|---|---|---|---|
| `chart-value` | #3fc8b4 | #007a70 | Portfolio value line |
| `chart-fill` | rgba(63,200,180,.16) | rgba(0,122,112,.12) | Area under value line |
| `chart-invested` | #8f99a5 | #6b7480 | Invested (cost) line, dashed |
| `chart-grid` | #2c323a | #e3e6ea | Gridlines (decorative) |
| `chart-bar` | #9aa4b0 | #6f7984 | Neutral bars (era, publisher, sub-scores) |
| `chart-track` | #20252c | #eef0f2 | Bar track |
| `chart-slab` | #c6ccd4 | #2c333c | Slabbed share |
| `chart-raw` | #6b7480 | #8a939e | Raw share |
| `range-fill` | #4a525d | #c3c9d0 | Grade confidence range |

**Skeleton, cover, sticky edge**

| Token | Dark | Light | Role |
|---|---|---|---|
| `skeleton` | #20252c | #e1e5ea | Skeleton base |
| `skeleton-hi` | #29303a | #eef1f4 | Skeleton shimmer highlight |
| `skeleton-strong` | #262c34 | #d5dae0 | Skeleton title line |
| `cover-edge` | rgba(255,255,255,.06) | rgba(16,24,40,.16) | 1px edge so covers hold on any surface |
| `sticky-edge` | rgba(0,0,0,.45) | rgba(16,24,40,.12) | Shadow on sticky column edge when scrolled |

Shadows are themed too: `shadow-card` is `0 0 #0000` in dark (no shadow) and `0 1px 2px rgba(16,24,40,.05), 0 1px 3px rgba(16,24,40,.05)` in light. `shadow-overlay` is `0 12px 32px rgba(0,0,0,.45)` + 1 px `border-subtle` ring in dark and `0 12px 32px rgba(16,24,40,.18)` + ring in light.

### Grade bands (both themes)

There is one band function, `gradeInfo()` in `_shared/grade.js`, used everywhere. The grade **number and label are always printed beside the colour**. Each band keeps its hue family in both themes. The light fills are darker so they hold 3:1 on white. Ink is per band: in light, the gold and sky fills carry dark ink and the others carry white. That split keeps gold and orange apart for deutan and protan viewers, which all-white ink could not.

| Band | Grades | Hue family | Dark fill | Dark ink | Light fill | Light ink | Fill on page/card (dark · light) | Ink on fill (dark · light) |
|---|---|---|---|---|---|---|---|---|
| 1 Top | 9.8–10.0 | gold | #f7e08a | #0d1013 | #a68000 | #0d1013 | 14.3/13.2 · 3.3/3.7 | 14.5 · 5.2 |
| 2 Near Mint | 9.0–9.6 | ice / sky blue | #b7deff | #0d1013 | #2588c1 | #0d1013 | 13.3/12.3 · 3.6/3.9 | 13.5 · 4.9 |
| 3 Very Fine | 8.0–8.5 | royal blue | #5f9cf5 | #0d1013 | #2b50bd | #ffffff | 6.8/6.2 · 6.4/7.0 | 6.9 · 7.0 |
| 4 Fine | 6.0–7.5 | orange / burnt orange | #ee9443 | #0d1013 | #9c520d | #ffffff | 8.0/7.4 · 5.3/5.8 | 8.1 · 5.8 |
| 5 Very Good | 4.0–5.5 | rose / deep rose | #df5f8c | #0d1013 | #8e1a58 | #ffffff | 5.5/5.1 · 7.8/8.6 | 5.6 · 8.6 |
| 6 Low | 0.5–3.5 | pewter | #aaa3bc | #0d1013 | #6a677c | #ffffff | 7.8/7.1 · 5.0/5.5 | 7.9 · 5.5 |

Closest band pair ΔE00, dark: normal 18.1 (band-2 / band-3) · deutan 13.0 (band-1 / band-4) · protan 14.2 (band-3 / band-6) · tritan 10.2 (band-4 / band-5). Light: normal 20.5 (band-1 / band-4) · deutan 11.1 (band-5 / band-6) · protan 14.5 (band-1 / band-4) · tritan 10.2 (band-4 / band-5). The light Top band #a68000 leans mustard next to slab gold. A brighter gold fails 3:1 on white, and it is **accepted as is (decided 2026-10-08)**. In light, Very Fine shifts about 15° toward violet in LCh (it reads royal blue, not cornflower), so it stays clear of the sky-blue Near Mint band.

### Contrast and colour vision (summary of `contrast.md`)

- **Dark:** 155 required pairs, **0 failures**. Lowest: text 4.60:1 (`text-muted` on `surface-hover`), UI boundary 3.24:1 (`border-input` on `surface-hover`), band fill 3.90:1 (`band-5` on `surface-hover`), ink on band 5.59:1, chart mark 3.65:1.
- **Light:** 155 required pairs, **0 failures**. Lowest: text 4.71:1 (`danger` on `surface-hover`), UI boundary 3.11:1 (`sev-negligible` on `surface`), band fill 3.07:1 (`band-1` on `surface-hover`), ink on band 4.88:1, chart mark 3.11:1.

| Theme | Bands ΔE00 normal | deutan | protan | tritan | Teal vs gain (min over all four) | Gain vs loss (min) |
|---|---:|---:|---:|---:|---:|---:|
| dark | 18.1 | 13.0 | 14.2 | 10.2 | 12.9 | 10.7 |
| light | 20.5 | 11.1 | 14.5 | 10.2 | 11.3 | 11.4 |

### Theme switching

- **PWA:**
  - **Default: System (decided).** The PWA follows `prefers-color-scheme`.
  - Settings → Appearance offers **System / Dark / Light** (specified, not drawn in the mockups). A Dark or Light override is saved per device in `localStorage["cg.theme"]`; System clears it.
  - The choice is not synced to the account: a phone and a desktop in different rooms can differ.
  - The inline head script below applies an override before first paint.
  - `<meta name="theme-color">` follows the active theme. With an override, JS rewrites it from `--surface-page`.
  - The mockups use `?theme=` instead of localStorage and render dark when no theme is given. That is a mockup convenience; the product default is System.

```css
/* theme.css: generated by tools/themes.py. Dark is the default, so an unknown or missing preference never flashes white. */
:root, :root[data-theme="dark"] { color-scheme: dark;  --surface-page: #0f1215; --text-primary: #e9ecef; --accent: #3fc8b4; /* …72 tokens */ }
:root[data-theme="light"]       { color-scheme: light; --surface-page: #f3f4f6; --text-primary: #14181d; --accent: #006f66; /* same 72 names */ }
@media (prefers-color-scheme: light) {
  :root:not([data-theme])       { color-scheme: light; /* the light block again: "System" with the OS in light mode */ }
}
/* tokens.css: components only ever read semantic tokens */
[data-band="4"] { --band: var(--band-4); --on-band: var(--on-band-4); }
.gp b { background: var(--band); color: var(--on-band); }
```

```html
<!-- in <head>, before any CSS paints: no flash of the wrong theme -->
<meta name="theme-color" content="#0f1215" media="(prefers-color-scheme: dark)">
<meta name="theme-color" content="#f3f4f6" media="(prefers-color-scheme: light)">
<script>
  try { const t = localStorage.getItem("cg.theme");           // "system" | "dark" | "light", per device
        if (t === "dark" || t === "light") document.documentElement.dataset.theme = t; } catch (e) {}
</script>
```

- **Android:**
  - **Default: System (decided).** The app follows the OS theme. It no longer forces dark, which supersedes audit R12's "dark only".
  - Settings → Appearance offers the same System / Dark / Light override, saved per device in DataStore.
  - The status bar and gesture area are edge to edge and take their colour from the screen underneath: `surface-page` behind top bars, `surface` behind the NavigationBar, `surface-sheet` when a sheet is open, and the scrim colour while a sheet or dialog dims the screen.
  - Icon colour flips with the theme (dark icons in light).
  - **The camera viewfinder stays dark (#07090b) in light mode too (decided).** It's a viewfinder, not chrome.

```kotlin
enum class ThemePref { System, Dark, Light }            // DataStore key "theme", per device, default System

@Composable
fun ComicGraderTheme(pref: ThemePref = ThemePref.System, content: @Composable () -> Unit) {
    val dark = when (pref) { ThemePref.System -> isSystemInDarkTheme(); ThemePref.Dark -> true; ThemePref.Light -> false }
    val scheme = if (dark) SlabDarkColors else SlabLightColors           // no dynamicColor: the brand teal stays
    val ext    = if (dark) SlabDarkExtended else SlabLightExtended       // success, warning, info, offline, band1..6, onBand1..6, chart*
    val view = LocalView.current
    if (!view.isInEditMode) SideEffect {
        val w = (view.context as Activity).window
        WindowCompat.getInsetsController(w, view).apply {
            isAppearanceLightStatusBars = !dark; isAppearanceLightNavigationBars = !dark }
    }
    CompositionLocalProvider(LocalSlabColors provides ext) {
        MaterialTheme(colorScheme = scheme, typography = SlabType, shapes = SlabShapes, content = content)
    }
}
// MainActivity: enableEdgeToEdge(), then AppCompatDelegate.setDefaultNightMode(...) with
// MODE_NIGHT_FOLLOW_SYSTEM, MODE_NIGHT_YES or MODE_NIGHT_NO from the same preference, so the splash screen and windowBackground match before Compose draws.
// res/values/themes.xml  parent="Theme.Material3.DayNight.NoActionBar", windowBackground @color/surface_page
// res/values-night/colors.xml holds the dark values, res/values/colors.xml the light ones (generated from themes.py).
```

#### Compose ColorScheme mapping (Material 3)

| M3 role | Token | Dark | Light | Notes |
|---|---|---|---|---|
| `primary` | `accent` | #3fc8b4 | #006f66 | buttons, FAB, switches, progress |
| `onPrimary` | `text-on-accent` | #06201c | #ffffff |  |
| `primaryContainer` | `accent-subtle` | #183230 | #dcefeb | selected chip, nav indicator |
| `onPrimaryContainer` | `text-primary` | #e9ecef | #14181d |  |
| `inversePrimary` | `accent-inverse` | #006f66 | #3fc8b4 | Snackbar action |
| `secondary` | `text-secondary` | #b4bcc6 | #434b56 | no second accent; neutral |
| `onSecondary` | `surface` | #171b20 | #ffffff |  |
| `secondaryContainer` | `accent-subtle` | #183230 | #dcefeb | M3 NavigationBar indicator reads this role |
| `onSecondaryContainer` | `text-primary` | #e9ecef | #14181d |  |
| `tertiary` | `info` | #7db4ff | #1f5fbf |  |
| `onTertiary` | `surface` | #171b20 | #ffffff |  |
| `tertiaryContainer` | `info-subtle` | #182538 | #e3edfb |  |
| `onTertiaryContainer` | `info` | #7db4ff | #1f5fbf |  |
| `background` | `surface-page` | #0f1215 | #f3f4f6 |  |
| `onBackground` | `text-primary` | #e9ecef | #14181d |  |
| `surface` | `surface-page` | #0f1215 | #f3f4f6 | M3 'surface' is the screen |
| `onSurface` | `text-primary` | #e9ecef | #14181d |  |
| `surfaceVariant` | `surface-raised` | #20252c | #eef0f2 |  |
| `onSurfaceVariant` | `text-secondary` | #b4bcc6 | #434b56 |  |
| `surfaceTint` | `surface-page` | #0f1215 | #f3f4f6 | set equal to the page so tonal elevation adds no teal cast |
| `surfaceDim` | `surface-page` | #0f1215 | #f3f4f6 |  |
| `surfaceBright` | `surface-hover` | #2a3038 | #e8ebee |  |
| `surfaceContainerLowest` | `surface-page` | #0f1215 | #f3f4f6 |  |
| `surfaceContainerLow` | `surface` | #171b20 | #ffffff | cards, list |
| `surfaceContainer` | `surface` | #171b20 | #ffffff | NavigationBar |
| `surfaceContainerHigh` | `surface-sheet` | #20252c | #ffffff | ModalBottomSheet (set containerColor), AlertDialog, menus |
| `surfaceContainerHighest` | `surface-raised` | #20252c | #eef0f2 | filled inputs, table header |
| `inverseSurface` | `surface-inverse` | #e9ecef | #20252c | Snackbar |
| `inverseOnSurface` | `text-inverse` | #171b20 | #e9ecef |  |
| `error` | `danger` | #f07a7f | #c0303a |  |
| `onError` | `on-danger` | #1a0708 | #ffffff |  |
| `errorContainer` | `danger-subtle` | #33201f | #fbe7e8 |  |
| `onErrorContainer` | `danger` | #f07a7f | #c0303a |  |
| `outline` | `border-strong` | #79828e | #7a838e | ≥3:1 boundaries |
| `outlineVariant` | `border-subtle` | #2c323a | #e3e6ea | decorative dividers |
| `scrim` | `scrim` (opaque part) | #050709 | #0f1215 | Compose applies its own alpha (0.32 default); sheets and dialogs pass the token alpha (.62 dark / .42 light) via `scrimColor` |

Roles M3 does not have go in `LocalSlabColors`: success, warning, info, offline (each with subtle and border), band1–6 with onBand1–6, sev*, chart*, skeleton*, surfaceSelected and focusRing. A JUnit test asserts that every value equals `themes.py` (audit R1).

## Typography

- **Faces:** Space Grotesk 600 for display, page titles, big money figures and the grade number in the pill. Instrument Sans 400/500/600 for all UI text. IBM Plex Mono only for IDs and cert numbers.
- **Numbers:** every column or stack of numbers uses `font-variant-numeric: tabular-nums`, and both families ship real `tnum` glyphs.
- **Sizes:** 40/26/18/15 for display and headings, 14/13/12/11 for UI. Labels are 11 px caps at +0.06em.
- **Android:** the same three families are bundled as `res/font` (R18). Compose uses `fontFeatureSettings = "tnum"` on the numeric styles (R4).
- **Light theme:** the faces, weights and sizes are identical. Light needed no weight bump; text-secondary #434b56 is 8.8:1 on white.

## Layout

- **Grid:** 4 px base (4, 8, 12, 16, 20, 24, 32, 40). Only these steps; no undefined `--space-7/9` (R13).
- **Desktop:** 208 px left rail (Recently deleted is the last item of its Saved views group), 24 px gutters. The collection table has 52 px rows, or 36 px in compact. The detail page has three columns: 252 px cover viewer, then grade and defects, then a 372 px value and press column.
- **PWA mobile:** 56 px app bar and a five-item bottom nav with Scan in the centre.
- **Android:** 64 dp top app bar, 80 dp NavigationBar with a 64×32 indicator, 56 dp extended FAB for Scan, bottom sheets for filter and sort.
- **Touch targets:** at least 48 dp on Android and 44 px on the PWA.
- **Notices sit in the page flow** and never float over content (R11).

## Elevation & Depth

| | Dark | Light |
|---|---|---|
| Page | `surface-page` #0f1215 | `surface-page` #f3f4f6 |
| Card / table | step up to `surface` #171b20 + 1 px `border-subtle` inset, **no shadow** | white `surface` + 1 px `border-subtle` inset + `shadow-card` (2-layer, 5% ink) |
| Header row, input, chip | `surface-raised` (one more step) | `surface-raised` #eef0f2 (one step *darker*, recessed) |
| Overlay (dialog, sheet, menu, tooltip, FAB) | `surface-sheet` #20252c + `shadow-overlay` (45% black) + hairline | white `surface-sheet` + `shadow-overlay` (18% ink) + hairline |
| Scrim | rgba(5,7,9,.62) | rgba(15,18,21,.42) |

In dark, a lighter surface means closer, and shadows only separate overlays. In light, a lighter surface can't mean closer because cards are already white, so shadows do the job. **Soft card shadows in light are the accepted exception to audit R17's flat rule (decided 2026-10-08).** Dark stays flat. Buttons and banners never get shadows in either theme. The sticky first column gets a soft edge shadow (`sticky-edge`) only while the table is scrolled horizontally.

## Shapes

- **Radius scale:** 3, 6, 8, 12, 16 and full. Identical in both themes.
- **Covers:** 3 px, the corner of a real comic.
- **Grade pills and tags:** 3–6 px.
- **Buttons and inputs:** 8 px.
- **Cards:** 12 px.
- **Sheets, dialogs, FAB and nav indicator:** 16 px, as in Material 3.
- **Filter chips:** full pills on the PWA, 8 px on Android (M3 filter chips).

## Components

Every component reads semantic tokens only, so none has a light-specific rule. The exception is photo overlays such as defect markers drawn *on* a cover: they keep fixed dark-chip colours because they sit on artwork, not chrome.

- **Grade pill:**
  - The number sits on its band fill (`band-N` / `on-band-N` via `[data-band]`), then the label (VF-, NM/M) on `surface-raised`.
  - Sizes 22, 28 and 56 px; the 56 px pill adds the full name.
  - The `over` variant sits on a cover's corner.
  - "Ungraded" shows an em dash, never a colour (R3, R19).
- **Buttons:**
  - Primary: teal, with hover and pressed steps.
  - Secondary: `surface-raised` with a `border-strong` ring.
  - Ghost.
  - Danger outline: `danger` text with a `danger-border` ring. Opens the confirm.
  - Danger solid: `danger` fill with `on-danger` text, used only inside the confirm dialog.
  - Focus: 2 px `focus-ring` with a 2 px offset, plus `focus-glow` on inputs.
- **Inputs, chips, segmented controls, checkboxes:** boundaries use `border-input` or `border-strong` (≥3:1). Selected chips are `accent-subtle` with an `accent-border` ring and a check icon, so selection never depends on tint alone.
- **Collection table:** see the data-table rules below.
- **Batch bar:** teal-tinted (`accent-subtle`), showing the count and FMV. Actions: Move to, Re-grade, Export CSV, Delete…
- **Confirm dialog** (`dialog`, 452 px, `surface-sheet`, `shadow-overlay`, `scrim` behind):
  - The title states the count ("Delete 2 comics?").
  - The body states the consequence and the FMV impact, and lists the items with cover, pill and FMV.
  - It notes the undo window.
  - Buttons: Cancel (secondary, focused by default) and "Delete 2 comics" (danger solid).
  - Esc or a scrim click cancels (R10).
- **Undo toast / snackbar:**
  - `surface-inverse` with `text-inverse` text and an `accent-inverse` Undo.
  - Desktop: a toast centred over the content with a countdown ("8s") and a close button.
  - Android: an M3 Snackbar above the NavigationBar; the FAB moves up.
  - A single-row delete skips the dialog and shows the undo straight away (R10).
- **Bottom sheet (Android filter and sort):** `surface-sheet` with a grab handle, radio sort, era and band chips, "Press candidates only", Reset and "Show N comics".
- **Banners:**
  - Offline: `offline-subtle` / `offline-border` / `offline` icon with `text-primary` copy. Slate, deliberately not warning amber.
  - Warning: self-graded, glare.
  - Error: `danger-subtle` panel with Retry.
  - Info.
  - Every banner has text (R11).
- **Charts:**
  - The value line is `chart-value` over a `chart-fill` area; invested is a dashed `chart-invested` line.
  - Gridlines use `chart-grid` (decorative), neutral bars `chart-bar` on `chart-track`, and the slabbed/raw split `chart-slab` / `chart-raw`.
  - Grade-distribution bars use the band colours, always with counts and values printed (R3).
  - Every chart mark holds 3:1 on its card in both themes.
- **Defects:** numbered markers on the cover keep fixed photo-overlay colours. In lists, the severity ring uses themed `sev-minor` / `sev-moderate` / `sev-negligible`. Severity follows R16: low is neutral, medium is warning, high is danger.
- **Camera:** stays dark in both themes (decided; status bar fixed to #07090b), with a 2:3 frame and corner brackets.

### Data-table rules

1. **Numbers:** tabular and right-aligned, including the header. Money uses `Intl.NumberFormat`, nulls show "—", and deltas are signed (R4).
2. **Sticky:** the header sticks to the top of the scroll container. The checkbox and Comic (cover + title) columns stick to the left. The table has `min-width: 1184px`, so narrower viewports scroll horizontally instead of squeezing. While scrolled, the sticky column casts a `sticky-edge` shadow (rendered: `collection-scrolled-1180-*.png`) (R5).
3. **Columns, in order:** checkbox, Comic, Grade (pill), Source, Potential, Paid, FMV, Gain/loss, Recommendation, Added, actions.
4. **Sort:** click a header to cycle desc → asc. The header carries `aria-sort` and an arrow icon; unsorted sortable headers show a muted ⇅.
5. **Filters, sort and page live in the URL** (`?era=silver,bronze&sort=fmv&dir=desc&page=1`). Defaults are omitted. Keystrokes use `replace` and discrete changes `push`. Android keeps the same keys in `SavedStateHandle` (R6).
6. **Filter overflow:** below 1320 px the secondary facets (Grade source, Slabbed/raw, Press candidates) fold into a "More filters" button.
7. **Density:** Comfortable (52 px rows, 32 px covers) or Compact (36 px rows). It's a per-device preference in localStorage, not in the URL (R7).
8. **Selection:**
   - Row selection fills with `surface-selected` and shows a checked box, never tint alone.
   - The header checkbox shows a mixed state.
   - Bulk actions appear in the batch bar.
9. **Destructive bulk actions:** a count-stating confirm dialog, then a 10-second undo (toast on the PWA, M3 snackbar on Android; the render catches the toast at 8 s). After that, the comics wait in Recently deleted for 30 days (see Recently deleted).

### Cover rules

- **One `Cover` component:** 2:3 aspect at 20, 32, 40, 96, 132 and 200 px, with `object-fit: cover`, 3 px radius and a 1 px `cover-edge` inner line. The edge line is darker in light, so pale covers don't melt into white cards (R8).
- **Skeleton:** a `skeleton` block with a `skeleton-hi` sweep, held static under `prefers-reduced-motion`.
- **Missing:** a `surface-raised` tile with an image icon, “#182” and “No cover”. Never an empty cell.
- **Upscaling:** never past 200 css px from 400×600 sources.

### States (every list and dashboard card)

| State | Treatment |
|---|---|
| Empty | Icon tile, a plain sentence and one primary action ("Open audit queue"). |
| Loading | After 300 ms, skeleton rows or cards matching the density, with `aria-busy`. |
| Error | Inline panel with `role="alert"`, the real error, the last successful sync and **Retry**. Stale rows stay visible when there are any. |
| Offline | `offline` banner in the page flow ("Node offline. Showing 41 cached comics · 2 changes waiting to sync"), with cached data below. |
| No results | "No comics match these filters", the hidden count and **Clear all filters**. |
| Missing cover | Fallback tile (see Cover rules). |

All six are rendered for desktop and Android in both themes: `renders/states-*-dark.png` and `renders/states-*-light.png` (R9).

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

## Do's and Don'ts

- Do read only semantic tokens. A component that needs a different value in light is a missing token, not a special case.
- Do show a grade as number + label + band colour together. Never use colour alone.
- Do sign every delta (+$154, −$125) and use tabular numerals in any column.
- Do confirm bulk deletes with a count-stating dialog, offer a 10-second undo after any delete, and keep deleted comics restorable in Recently deleted for 30 days.
- Do confirm every permanent delete (Delete forever, Empty Recently deleted) with a dialog that names the books. There is no undo after it.
- Do keep the first table column sticky and let the table scroll rather than squeeze.
- Do follow the system theme by default (System), with a Dark or Light override in Settings saved per device on both platforms.
- Don't add a second accent, use teal for data, or use gain green near teal.
- Don't compute grade bands locally. Call `gradeInfo()`.
- Don't rely on hairline borders for structure in light. Use the surface step and shadow.
- Don't use `text-disabled` for anything a user needs to read.
- Don't hard-code hex in components (R14). Photo overlays on covers are the only exception.

## Audit fixes folded in (R1–R20 from comic_grader_DESIGN.md)

| Fix | How the final system covers it |
|---|---|
| R1 one token source | `tools/themes.py` → `theme.css`, DESIGN.md, DESIGN.light.md, contrast checks and the Compose tables. Android unit test asserts parity. |
| R2 one grade scale | One `gradeInfo()` and six display bands (Top, NM, VF, F, VG, Low) with the CGC label always printed. The 25-step CGC scale is `SCALE` in `_shared/grade.js`; exporting it as a JSON fixture for Vitest and JUnit is a repo task. |
| R3 colour never alone | Number + label + band, and ink ≥4.5:1 on every band in both themes. Band fills ≥3:1 on every surface. |
| R4 tabular numbers | Data-table rule 1 and the `numeric` type token. |
| R5 table rules | Sticky header and first column, column order, pill in the Grade column (rule 2–3, rendered scrolled). |
| R6 URL state | Rule 5 and the URL shown in the browser chrome in every desktop render. |
| R7 density | Rule 7 (comfortable/compact toggle in the toolbar). |
| R8 covers | Cover rules. |
| R9 states | States table, rendered in both themes. |
| R10 confirm / undo | Confirm dialog plus a 10-second undo toast or snackbar (rendered), plus Recently deleted with 30-day restore (specified in Components). |
| R11 notices in flow | Offline banner sits in the flow with text. |
| R12 Android dark only | **Superseded.** Android follows the system theme with an override, because light is now designed and checked. The error-colour half stands: `onError` = `on-danger` (≥4.5:1). |
| R13 spacing tokens | Only the 4 px steps exist. |
| R14 no hard-coded hex | Components read tokens. Lint guard recommended. |
| R15 grade hues for grades only | Success, warning and danger are separate tokens; bands are used only for grades and the grade-distribution chart. |
| R16 severity palette | `sev-*` tokens: low neutral, medium warning, high danger. |
| R17 flat depth | Dark: no card shadows. Light: a 5% two-layer card shadow, **the accepted exception (decided 2026-10-08)**. Overlay shadow only on overlays. |
| R18 Android fonts | Typography section. |
| R19 badge cleanup | Provenance chip (Graded, Self-graded, CGC) beside the pill. Hero grade on `surface`, not teal. |
| R20 dead code | Repo task, out of scope for mockups. |

## Weaknesses in B and how they are fixed

- **Teal vs gain green were too close** (ΔE00 2.3 under tritan). Fixed in both themes; see Principles.
- **The delete confirm and undo were never rendered.** Now rendered on desktop (dialog and toast) and Android (snackbar), in both themes.
- **The sticky first column was never visible.** A 1180 px render scrolled 300 px shows the checkbox and Comic columns pinned, with an edge shadow, and the toolbar folds extra facets into "More filters".
- **B forced dark on Android.** It now follows the system theme with an override.
