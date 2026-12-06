-- Market Data Points Table
-- Stores historical pricing data from external sources (eBay, Heritage, etc.)

CREATE TABLE IF NOT EXISTS market_data_points (
    id SERIAL PRIMARY KEY,
    source VARCHAR(50) NOT NULL,
    source_id VARCHAR(100) NOT NULL,
    title TEXT NOT NULL,
    issue_key VARCHAR(100),
    grade VARCHAR(20),
    price DECIMAL(10,2) NOT NULL,
    currency VARCHAR(10) DEFAULT 'USD',
    date_sold TIMESTAMP NOT NULL,
    url TEXT,
    recorded_at TIMESTAMP DEFAULT NOW(),
    UNIQUE(source, source_id)
);

-- Indexes for common queries
CREATE INDEX IF NOT EXISTS idx_market_data_issue_key ON market_data_points(issue_key);
CREATE INDEX IF NOT EXISTS idx_market_data_date_sold ON market_data_points(date_sold DESC);
CREATE INDEX IF NOT EXISTS idx_market_data_source ON market_data_points(source);
