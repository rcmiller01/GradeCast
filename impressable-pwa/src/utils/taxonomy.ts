export interface TaxonomyDefectType {
    id: string;
    display_name: string;
    description?: string;
    pressable?: boolean | 'sometimes';
}

export interface TaxonomyCategory {
    id: string;
    label: string;
    defect_types: TaxonomyDefectType[];
}

// 8-class YOLO-detected defects (from trained YOLOv26 model)
export const YOLO_DEFECT_TAXONOMY: TaxonomyCategory[] = [
    {
        id: "structural",
        label: "Structural Defects",
        defect_types: [
            { id: "spine_stress", display_name: "Spine stress / ticks", pressable: true },
            { id: "corner_wear", display_name: "Corner wear / blunting", pressable: "sometimes" },
            { id: "crease_bend", display_name: "Creases / bends", pressable: "sometimes" },
            { id: "tear_chip", display_name: "Tears / chips", pressable: false },
        ]
    },
    {
        id: "surface",
        label: "Surface Defects",
        defect_types: [
            { id: "stain", display_name: "Staining / water damage", pressable: false },
            { id: "foxing", display_name: "Foxing / mold spots", pressable: false },
            { id: "surface_wear", display_name: "Surface wear / scuffing", pressable: false },
            { id: "writing_marking", display_name: "Writing / markings", pressable: false },
        ]
    },
];

// Full taxonomy: YOLO classes + additional grading-rules types
export const DEFECT_TAXONOMY: TaxonomyCategory[] = [
    ...YOLO_DEFECT_TAXONOMY,
    {
        id: "spine_binding",
        label: "Spine / Binding (Additional)",
        defect_types: [
            { id: "spine_roll", display_name: "Spine roll", pressable: "sometimes" },
            { id: "spine_issue", display_name: "Spine issue / separation", pressable: false },
            { id: "staple_rust", display_name: "Staple rust / oxidation", pressable: false }
        ]
    },
    {
        id: "tears_detachments",
        label: "Tears / Detachments",
        defect_types: [
            { id: "staple_tear", display_name: "Staple tears", pressable: false },
            { id: "detached_cover", display_name: "Detached cover", pressable: false }
        ]
    },
    {
        id: "color_paper",
        label: "Color / Paper",
        defect_types: [
            { id: "color_loss", display_name: "Color / gloss loss", pressable: false },
        ]
    },
    {
        id: "interior_pages",
        label: "Interior Page Defects",
        defect_types: [
            { id: "loose_page", display_name: "Loose / detached pages", pressable: false },
            { id: "page_tear", display_name: "Page tears", pressable: false },
            { id: "rust_migration", display_name: "Rust migration", pressable: false }
        ]
    },
    {
        id: "restoration",
        label: "Restoration",
        defect_types: [
            { id: "tape_glue", display_name: "Tape / glue repairs", pressable: false },
            { id: "ink_touchup", display_name: "Color touch-up", pressable: false },
            { id: "reinserted_page", display_name: "Re-inserted pages", pressable: false }
        ]
    }
];

export const ALL_YOLO_DEFECT_TYPES = YOLO_DEFECT_TAXONOMY.flatMap(c => c.defect_types);

// Combine both taxonomies, YOLO first, then grading-rules types (deduped)
export const ALL_DEFECT_TYPES = [
    ...YOLO_DEFECT_TAXONOMY.flatMap(c => c.defect_types),
    ...DEFECT_TAXONOMY.flatMap(c => c.defect_types),
].filter((dt, i, arr) => arr.findIndex(d => d.id === dt.id) === i);

export const SEVERITY_OPTIONS = [
    { value: 'minor', label: 'Minor' },
    { value: 'moderate', label: 'Moderate' },
    { value: 'major', label: 'Major' },
    { value: 'critical', label: 'Critical' }
];

export function getDefectMeta(typeId: string): TaxonomyDefectType | undefined {
    return ALL_DEFECT_TYPES.find(d => d.id === typeId);
}
