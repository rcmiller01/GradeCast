# GradeCast retro-dark redesign — design QA

## Visual truth

- Approved source: `../docs/design/comic_grader_tools_redesign_20260722.html`
- Source capture: `design-qa-screenshots/source-tools-desktop.png`
- Final desktop capture: `design-qa-screenshots/implementation-tools-desktop.png`
- Final mobile capture: `design-qa-screenshots/implementation-tools-mobile.png`
- Side-by-side comparison: `design-qa-screenshots/comparison-tools-desktop.png`
- Comparison state: Tools directory, default signed-out state, node available.
- Desktop source and implementation: 1440 × 900 CSS pixels, DPR 1, 1440 × 900 output pixels.
- Mobile implementation: 375 × 812 CSS pixels, DPR 1.

## Source-to-build comparison

The final side-by-side comparison was evaluated with the source on the left and
the implementation on the right at the same desktop viewport. The build matches
the approved system: dark-navy chrome and surfaces, teal active navigation,
yellow-only premium treatment, pink comic-marketing hero, italic display
headings, mono status details, numbered three-lane tool cards, halftone texture,
and a persistent desktop sidebar. The focused hero/card comparison preserves
the source hierarchy and density while using only the three tools that exist in
the product. The 375 px capture confirms the same hierarchy maps to a one-column
layout with the existing bottom navigation retained.

Intentional P3 differences:

- Navigation and tool inventory are limited to existing product routes; the
  source mock's unimplemented destinations were not invented.
- The operational node-status pill remains visible on desktop because it is an
  existing application state; it is hidden on mobile to prevent content overlap.
- Existing route copy and behavior remain unchanged except for the additive,
  compositional Tools directory allowed by the work order.

## Findings and comparison history

1. Pass 1 — P1: the node banner rendered as a full-width bright-green strip.
   Replaced it with a compact, token-backed status pill.
2. Pass 2 — P2: the first implementation lacked the source hero hierarchy and
   the mobile status control overlapped content. Added the marketing hero and
   utility panels; removed the mobile overlap.
3. Pass 3 — P2: mobile horizontal overflow appeared on Bulk Import, Collection,
   Settings, Upgrade, and Test. Added route-specific responsive containment and
   retested all five at 375 px with no horizontal overflow.
4. Pass 4 — P2: several migrated semantic alerts/buttons inherited identical
   foreground and background colors. Converted alerts to semantic tint surfaces
   and solid controls to approved on-accent colors.
5. Pass 5 — P1: the already-open development tab retained the pre-redesign
   React shell after the Vite server restarted, showing the old orange header
   and an empty white route body. A fresh navigation loaded the current build;
   the tab had no service-worker controller, registrations, or cache entries.
6. Pass 6 — P1: the redesigned navigation omitted existing batch grading,
   bulk/folder import, and audit workflows; solid semantic controls on the audit
   route also inherited same-color foregrounds. Restored all three workflows to
   the desktop/mobile sidebar and Tools directory, and applied the dark on-accent
   foreground to audit buttons, status pills, banners, and summaries.
7. Final pass — no actionable P0, P1, or P2 visual defects remain.

## Functional and accessibility checks

- Crawled all 21 application routes at desktop and 375 px mobile widths.
- Verified mobile menu open/navigate/auto-close, desktop sidebar collapse,
  Tools navigation, and the hero Collection CTA.
- Confirmed no browser console errors. Existing React Router future-flag and
  custom Cognito endpoint warnings remain informational.
- Confirmed no horizontal overflow on the final Tools desktop or mobile views.
- Confirmed self-hosted font assets load with no runtime font/CDN dependency.
- Confirmed reduced-motion handling for new motion and CSS-only backdrop texture.
- Token-backed text pairs used by the UI pass AA: primary/surface 15.35:1,
  secondary/surface 10.13:1, muted/surface 5.99:1, deep/teal 10.83:1,
  deep/blue 5.48:1, deep/purple 5.09:1, deep/pink 5.85:1,
  deep/danger 7.29:1, and yellow-on/yellow 12.71:1. The approved faint token is
  retained only for disabled fills/borders; it is not used for normal UI text.

## Build verification

- `npx tsc -b --force`: passed.
- `npx vite build`: passed.
- `npx vitest run`: 302 passed, 8 failed. The same eight pre-existing failures
  remain in collection mapper/static ROI assumptions, collectionDB test-state
  isolation, and two stale copy/entitlement assertions. The six new UI-kit tests
  pass, and no failure is caused by the redesign.
- Acceptance greps: no `#e54d2e` under `src`, no hex literals under `src/routes`
  or `src/components`, and no runtime font/CDN URL.

final result: passed
