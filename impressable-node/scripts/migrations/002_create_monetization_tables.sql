-- Monetization Tier System - Database Schema
-- Creates user_accounts and usage_counters tables

-- User Accounts Table
CREATE TABLE IF NOT EXISTS user_accounts (
    id SERIAL PRIMARY KEY,
    user_id VARCHAR(100) NOT NULL UNIQUE,
    email VARCHAR(255),
    tier VARCHAR(20) NOT NULL DEFAULT 'free',
    tier_expires_at TIMESTAMP,
    created_at TIMESTAMP DEFAULT NOW(),
    
    -- Soft unlock tracking
    soft_unlock_active BOOLEAN DEFAULT FALSE,
    soft_unlock_expires_at TIMESTAMP,
    
    -- Indexes
    CONSTRAINT valid_tier CHECK (tier IN ('free', 'pro', 'pro_plus'))
);

CREATE INDEX IF NOT EXISTS idx_user_accounts_user_id ON user_accounts(user_id);
CREATE INDEX IF NOT EXISTS idx_user_accounts_tier ON user_accounts(tier);

-- Usage Counters Table (monthly tracking)
CREATE TABLE IF NOT EXISTS usage_counters (
    id SERIAL PRIMARY KEY,
    user_id VARCHAR(100) NOT NULL,
    month VARCHAR(7) NOT NULL,  -- YYYY-MM format
    
    -- Grading counts
    fuzzy_grades INTEGER DEFAULT 0,
    full_grades INTEGER DEFAULT 0,
    
    -- Collection metrics
    books_uploaded INTEGER DEFAULT 0,
    collection_size INTEGER DEFAULT 0,
    
    -- Engagement tracking
    locked_panel_views INTEGER DEFAULT 0,
    
    -- Prevent duplicates
    UNIQUE(user_id, month)
);

CREATE INDEX IF NOT EXISTS idx_usage_counters_user_month ON usage_counters(user_id, month);

-- Add columns to existing owned_items table (if exists)
-- These support multiple copies and grading state tracking

-- copy_id: Distinguishes multiple copies of same issue
-- grading_state: fuzzy / full / regraded

-- TODO: Run this only if owned_items table exists in your collection DB
-- ALTER TABLE owned_items ADD COLUMN IF NOT EXISTS copy_id VARCHAR(50);
-- ALTER TABLE owned_items ADD COLUMN IF NOT EXISTS grading_state VARCHAR(20) DEFAULT 'fuzzy';
