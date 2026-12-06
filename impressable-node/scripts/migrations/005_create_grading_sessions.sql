-- Grading Sessions Schema
-- Multi-image grading workflows with session management

-- Grading sessions (multi-image grading workflows)
CREATE TABLE IF NOT EXISTS grading_sessions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id VARCHAR(100) NOT NULL,

    -- Session metadata
    session_name VARCHAR(255),
    description TEXT,
    status VARCHAR(20) DEFAULT 'in_progress',

    -- Comic identity (optional - can be set later)
    title TEXT,
    issue_number TEXT,
    publisher TEXT,
    year INTEGER,
    gcd_issue_id INTEGER,

    -- Aggregate grading results (computed from images)
    final_grade DECIMAL(3,1),
    grade_confidence DECIMAL(3,2),
    defect_count INTEGER DEFAULT 0,

    -- Session settings
    settings JSONB,  -- {auto_crop: true, model_version: "yolo26s", ...}

    -- Timestamps
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW(),
    completed_at TIMESTAMPTZ,

    -- Constraints
    CONSTRAINT valid_session_status CHECK (status IN ('in_progress', 'completed', 'archived'))
);

CREATE INDEX idx_grading_sessions_user_id ON grading_sessions(user_id);
CREATE INDEX idx_grading_sessions_status ON grading_sessions(status);
CREATE INDEX idx_grading_sessions_created_at ON grading_sessions(created_at DESC);

-- Session images (multiple images per session: front, back, interior, spine)
CREATE TABLE IF NOT EXISTS session_images (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    session_id UUID REFERENCES grading_sessions(id) ON DELETE CASCADE,
    user_id VARCHAR(100) NOT NULL,

    -- Image data
    image_url TEXT NOT NULL,  -- S3 URL
    image_type VARCHAR(20) NOT NULL,  -- 'front_cover', 'back_cover', 'interior', 'spine'

    -- Processing status
    processing_status VARCHAR(20) DEFAULT 'pending',

    -- Grading results for this image
    detected_defects JSONB,  -- Array of defect objects
    grade_result JSONB,  -- Full grading result
    model_version VARCHAR(50),

    -- Image metadata
    original_filename VARCHAR(255),
    file_size_bytes INTEGER,
    width INTEGER,
    height INTEGER,

    -- Timestamps
    uploaded_at TIMESTAMPTZ DEFAULT NOW(),
    processed_at TIMESTAMPTZ,

    -- Constraints
    CONSTRAINT valid_image_type CHECK (image_type IN ('front_cover', 'back_cover', 'interior', 'spine', 'other')),
    CONSTRAINT valid_processing_status CHECK (processing_status IN ('pending', 'processing', 'completed', 'failed'))
);

CREATE INDEX idx_session_images_session_id ON session_images(session_id);
CREATE INDEX idx_session_images_user_id ON session_images(user_id);
CREATE INDEX idx_session_images_uploaded_at ON session_images(uploaded_at DESC);

-- Trigger for grading_sessions updated_at
CREATE TRIGGER update_grading_sessions_updated_at BEFORE UPDATE ON grading_sessions
    FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();

-- Comments
COMMENT ON TABLE grading_sessions IS 'Multi-image grading sessions with workflow tracking';
COMMENT ON TABLE session_images IS 'Images uploaded to grading sessions with processing status';
