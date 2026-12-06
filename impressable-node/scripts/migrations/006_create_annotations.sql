-- Annotations Schema
-- Store VLM/YOLO training datasets with versioning

-- Annotations (VLM/YOLO training data)
CREATE TABLE IF NOT EXISTS annotations (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id VARCHAR(100) NOT NULL,

    -- Annotation metadata
    annotation_name VARCHAR(255),
    dataset_version VARCHAR(50),  -- "v5", "v6", etc.
    annotation_type VARCHAR(20) NOT NULL,  -- 'vlm', 'yolo', 'human_corrected'

    -- COCO format data
    coco_data JSONB NOT NULL,  -- Full COCO annotation JSON

    -- Statistics
    image_count INTEGER,
    annotation_count INTEGER,
    defect_types_count INTEGER,

    -- Timestamps
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW(),

    CONSTRAINT valid_annotation_type CHECK (annotation_type IN ('vlm', 'yolo', 'human_corrected', 'hybrid'))
);

CREATE INDEX idx_annotations_user_id ON annotations(user_id);
CREATE INDEX idx_annotations_dataset_version ON annotations(dataset_version);
CREATE INDEX idx_annotations_created_at ON annotations(created_at DESC);

-- Trigger for annotations updated_at
CREATE TRIGGER update_annotations_updated_at BEFORE UPDATE ON annotations
    FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();

-- Comments
COMMENT ON TABLE annotations IS 'VLM/YOLO training datasets with COCO format annotations';
COMMENT ON COLUMN annotations.coco_data IS 'Full COCO JSON with images, annotations, and categories';
