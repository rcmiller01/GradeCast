-- Collections and Scans Tables
-- Replaces IndexedDB with PostgreSQL for cross-device sync

-- Collections table (replaces IndexedDB collection store)
CREATE TABLE IF NOT EXISTS collections (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id VARCHAR(100) NOT NULL,  -- Cognito sub

    -- Comic identity
    title TEXT NOT NULL,
    issue_number TEXT,
    publisher TEXT,
    year INTEGER,
    volume TEXT,
    variant TEXT,
    gcd_issue_id INTEGER,

    -- Collection state
    state VARCHAR(20) NOT NULL DEFAULT 'owned',  -- 'owned', 'wishlist', 'disposition'

    -- State-specific fields (JSONB for flexibility)
    state_details JSONB,  -- acquisition_cost, sale_price, location, etc.

    -- Grading information
    grade DECIMAL(3,1),
    grade_source VARCHAR(20),  -- 'ai_fuzzy', 'ai_full', 'manual', 'certified'
    grade_confidence DECIMAL(3,2),
    certification_number TEXT,
    grading_state VARCHAR(20) DEFAULT 'fuzzy',  -- 'fuzzy', 'full', 'regraded'

    -- Multiple copies support
    copy_id VARCHAR(50),

    -- Images
    cover_image_url TEXT,  -- S3 URL
    cover_embedding vector(1536),  -- For image similarity search (pgvector)

    -- Pricing
    fmv_value DECIMAL(10,2),
    fmv_currency VARCHAR(10) DEFAULT 'USD',
    fmv_last_updated TIMESTAMP,
    purchase_price DECIMAL(10,2),
    purchase_date DATE,

    -- Additional data
    notes TEXT,
    tags TEXT[],
    extra_data JSONB,  -- Renamed from 'metadata' (reserved by SQLAlchemy)

    -- Timestamps
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW(),

    -- Constraints
    CONSTRAINT valid_state CHECK (state IN ('owned', 'wishlist', 'disposition')),
    CONSTRAINT valid_grade_source CHECK (grade_source IN ('ai_fuzzy', 'ai_full', 'manual', 'certified')),
    CONSTRAINT valid_grading_state CHECK (grading_state IN ('fuzzy', 'full', 'regraded'))
);

-- Indexes for common queries
CREATE INDEX IF NOT EXISTS idx_collections_user_id ON collections(user_id);
CREATE INDEX IF NOT EXISTS idx_collections_state ON collections(state);
CREATE INDEX IF NOT EXISTS idx_collections_title ON collections(title);
CREATE INDEX IF NOT EXISTS idx_collections_gcd_issue_id ON collections(gcd_issue_id);
CREATE INDEX IF NOT EXISTS idx_collections_created_at ON collections(created_at DESC);

-- Scans/grading history
CREATE TABLE IF NOT EXISTS scans (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id VARCHAR(100) NOT NULL,
    collection_item_id UUID REFERENCES collections(id) ON DELETE SET NULL,

    -- Image data
    image_url TEXT NOT NULL,  -- S3 URL
    view VARCHAR(20),  -- 'front_cover', 'back_cover', 'interior', 'spine'

    -- Grading results
    grade_result JSONB NOT NULL,  -- Full AnalysisResult from backend
    defects JSONB,  -- Detected defects array
    dimension_scores JSONB,  -- CIL dimension breakdown

    -- Confidence and quality
    confidence_score DECIMAL(3,2),
    confidence_display VARCHAR(50),  -- "8.0-8.5 (85% confidence)"
    grade_range JSONB,  -- [min, max]

    -- ROI data
    roi_data JSONB,

    -- Model metadata
    model_version VARCHAR(50),
    mode VARCHAR(20),  -- 'stub', 'yolo', 'vlm', 'ensemble'

    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- Indexes for scan queries
CREATE INDEX IF NOT EXISTS idx_scans_user_id ON scans(user_id);
CREATE INDEX IF NOT EXISTS idx_scans_collection_item_id ON scans(collection_item_id);
CREATE INDEX IF NOT EXISTS idx_scans_created_at ON scans(created_at DESC);

-- Comic identification cache (for GCD/API lookups)
CREATE TABLE IF NOT EXISTS comic_identification_cache (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),

    -- Identity keys
    title TEXT NOT NULL,
    issue_number TEXT,
    publisher TEXT,
    year INTEGER,
    volume TEXT,

    -- External IDs
    metron_id INTEGER,
    gcd_id INTEGER,
    gcd_issue_id INTEGER,
    marvel_id TEXT,

    -- Additional info
    cover_url TEXT,
    series_info JSONB,
    extra_data JSONB,  -- Renamed from 'metadata' (reserved by SQLAlchemy)

    last_updated TIMESTAMPTZ DEFAULT NOW(),

    -- Uniqueness constraint
    UNIQUE(title, issue_number, publisher, volume)
);

CREATE INDEX IF NOT EXISTS idx_comic_cache_title ON comic_identification_cache(title);
CREATE INDEX IF NOT EXISTS idx_comic_cache_gcd_id ON comic_identification_cache(gcd_id);
CREATE INDEX IF NOT EXISTS idx_comic_cache_gcd_issue_id ON comic_identification_cache(gcd_issue_id);

-- FMV history tracking (price snapshots over time)
CREATE TABLE IF NOT EXISTS fmv_history (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    collection_item_id UUID REFERENCES collections(id) ON DELETE CASCADE,

    grade DECIMAL(3,1),
    value DECIMAL(10,2),
    currency VARCHAR(10) DEFAULT 'USD',
    source VARCHAR(50),  -- 'ebay', 'gpa', 'heritage', 'manual'

    recorded_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_fmv_history_collection_item ON fmv_history(collection_item_id);
CREATE INDEX IF NOT EXISTS idx_fmv_history_recorded_at ON fmv_history(recorded_at DESC);

-- Updated_at trigger function
CREATE OR REPLACE FUNCTION update_updated_at_column()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- Trigger for collections table
CREATE TRIGGER update_collections_updated_at BEFORE UPDATE ON collections
    FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();

-- Row Level Security (RLS) policies
-- Note: Enable RLS when using Cognito authentication

-- ALTER TABLE collections ENABLE ROW LEVEL SECURITY;
-- CREATE POLICY "Users can view own collections" ON collections
--     FOR SELECT USING (auth.uid() = user_id);
-- CREATE POLICY "Users can insert own collections" ON collections
--     FOR INSERT WITH CHECK (auth.uid() = user_id);
-- CREATE POLICY "Users can update own collections" ON collections
--     FOR UPDATE USING (auth.uid() = user_id);
-- CREATE POLICY "Users can delete own collections" ON collections
--     FOR DELETE USING (auth.uid() = user_id);

-- ALTER TABLE scans ENABLE ROW LEVEL SECURITY;
-- CREATE POLICY "Users can view own scans" ON scans
--     FOR SELECT USING (auth.uid() = user_id);
-- CREATE POLICY "Users can insert own scans" ON scans
--     FOR INSERT WITH CHECK (auth.uid() = user_id);
