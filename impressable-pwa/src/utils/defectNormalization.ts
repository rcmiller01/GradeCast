/**
 * Frontend defect type normalization — safety net for VLM raw names
 * that slip through backend normalization.
 *
 * Mirrors impressable-node/app/core/defect_normalization.py
 */

export const CANONICAL_DEFECT_TYPES = [
    'spine_stress',
    'corner_wear',
    'crease_bend',
    'tear_chip',
    'stain',
    'foxing',
    'surface_wear',
    'writing_marking',
    'tape',
    'spine_issue',
    'detached_cover',
    'missing_piece',
    'water_damage',
    'color_fading',
    'staple_issue',
] as const;

export type CanonicalDefectType = typeof CANONICAL_DEFECT_TYPES[number];

const NORMALIZE_MAP: Record<string, string> = {
    // → spine_stress
    spine_tick: 'spine_stress',
    stress_lines: 'spine_stress',
    spine_roll: 'spine_stress',
    stress_line: 'spine_stress',
    spine_stress_line: 'spine_stress',
    spine_stress_lines: 'spine_stress',
    // → corner_wear
    corner_blunt: 'corner_wear',
    corner_blunting: 'corner_wear',
    corner_chip: 'corner_wear',
    edge_wear: 'corner_wear',
    // → crease_bend
    corner_crease: 'crease_bend',
    edge_crease: 'crease_bend',
    surface_crease: 'crease_bend',
    finger_bends: 'crease_bend',
    subscription_crease: 'crease_bend',
    reader_crease: 'crease_bend',
    indent: 'crease_bend',
    cover_fold: 'crease_bend',
    // → tear_chip
    tearing: 'tear_chip',
    edge_tear: 'tear_chip',
    cover_tear: 'tear_chip',
    page_tear: 'tear_chip',
    // → stain
    colour_break: 'stain',
    color_break: 'stain',
    water_stain: 'stain',
    oil_stain: 'stain',
    food_stain: 'stain',
    smoke_damage: 'stain',
    mold: 'stain',
    // → surface_wear
    surface_scratch: 'surface_wear',
    soiling: 'surface_wear',
    scuff: 'surface_wear',
    gloss_loss: 'surface_wear',
    fingerprints: 'surface_wear',
    surface_dirt: 'surface_wear',
    // → writing_marking
    writing: 'writing_marking',
    name_on_cover: 'writing_marking',
    stamp: 'writing_marking',
    distribution_ink: 'writing_marking',
    ink_touchup: 'writing_marking',
    // → tape
    tape_residue: 'tape',
    tape_pull: 'tape',
    tape_stain: 'tape',
    tape_glue: 'tape',
    sticker: 'tape',
    // → spine_issue (legacy/source-gold structural-spine label)
    spine_split: 'spine_issue',
    spine_separation: 'spine_stress',
    crushed_spine: 'spine_stress',
    brittleness_splitting: 'spine_stress',
    // → staple_issue (folded: staple_detached)
    staple_detached: 'staple_issue',
    staple_tear: 'staple_issue',
    burst_staple: 'staple_issue',
    // → detached_cover
    loose_cover: 'detached_cover',
    cover_detached: 'detached_cover',
    // → missing_piece
    hole: 'missing_piece',
    chews: 'missing_piece',
    wormhole: 'missing_piece',
    punch_hole: 'missing_piece',
    bindery_chip: 'missing_piece',
    burn: 'missing_piece',
    // → water_damage
    warping: 'water_damage',
    rippling: 'water_damage',
    cockling: 'water_damage',
    butterfly: 'water_damage',
    page_cockling: 'water_damage',
    // → color_fading
    fading: 'color_fading',
    tanning: 'color_fading',
    browning: 'color_fading',
    color_loss: 'color_fading',
    // → staple_issue
    staple_rust: 'staple_issue',
    rust_migration: 'staple_issue',
    staple_missing: 'staple_issue',
    staple_oxidation: 'staple_issue',
    misaligned_staple: 'staple_issue',
    staple_recessed: 'staple_issue',
    // → foxing (passthrough but also catch variants)
    fox_spots: 'foxing',
};

/**
 * Normalize a defect type string to one of the 14 canonical classes.
 * Unknown types pass through unchanged.
 */
export function normalizeDefectType(raw: string): string {
    const key = raw.toLowerCase().replace(/ /g, '_').trim();
    // Already canonical?
    if ((CANONICAL_DEFECT_TYPES as readonly string[]).includes(key)) return key;
    return NORMALIZE_MAP[key] || key;
}
