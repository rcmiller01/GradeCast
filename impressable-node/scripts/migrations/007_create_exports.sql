-- Exports Schema
-- Track PDF reports, CSV exports, and other export operations

-- Export history (PDF reports, CSV exports, etc.)
CREATE TABLE IF NOT EXISTS exports (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id VARCHAR(100) NOT NULL,

    -- Export metadata
    export_type VARCHAR(20) NOT NULL,  -- 'pdf_report', 'csv_collection', 'json_backup'
    export_format VARCHAR(20),

    -- Related entity
    entity_type VARCHAR(50),  -- 'grading_session', 'collection', 'scan'
    entity_id UUID,

    -- File information
    file_url TEXT,  -- S3 URL of exported file
    file_size_bytes INTEGER,

    -- Export settings
    settings JSONB,  -- {include_images: true, watermark: false, ...}

    -- Status
    status VARCHAR(20) DEFAULT 'pending',
    error_message TEXT,

    -- Timestamps
    created_at TIMESTAMPTZ DEFAULT NOW(),
    completed_at TIMESTAMPTZ,
    expires_at TIMESTAMPTZ,  -- Auto-delete after 7 days

    CONSTRAINT valid_export_type CHECK (export_type IN ('pdf_report', 'csv_collection', 'json_backup', 'coco_annotations')),
    CONSTRAINT valid_export_status CHECK (status IN ('pending', 'processing', 'completed', 'failed'))
);

CREATE INDEX idx_exports_user_id ON exports(user_id);
CREATE INDEX idx_exports_entity ON exports(entity_type, entity_id);
CREATE INDEX idx_exports_status ON exports(status);
CREATE INDEX idx_exports_created_at ON exports(created_at DESC);
CREATE INDEX idx_exports_expires_at ON exports(expires_at);

-- Comments
COMMENT ON TABLE exports IS 'Export history for PDF reports, CSV exports, and backups';
COMMENT ON COLUMN exports.expires_at IS 'Auto-delete after this timestamp (typically 7 days)';
