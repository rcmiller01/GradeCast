-- Authentication Schema (Cognito-style user management)
-- Implements JWT-based authentication with refresh tokens

-- Users table (Cognito-style user pool)
CREATE TABLE IF NOT EXISTS users (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),

    -- Cognito sub equivalent (unique user identifier)
    sub VARCHAR(100) UNIQUE NOT NULL,

    -- Identity
    email VARCHAR(255) UNIQUE NOT NULL,
    email_verified BOOLEAN DEFAULT FALSE,
    username VARCHAR(100) UNIQUE,
    phone_number VARCHAR(20),
    phone_number_verified BOOLEAN DEFAULT FALSE,

    -- Profile
    given_name VARCHAR(100),
    family_name VARCHAR(100),
    picture_url TEXT,

    -- Account status
    enabled BOOLEAN DEFAULT TRUE,
    account_status VARCHAR(20) DEFAULT 'CONFIRMED',

    -- Security
    password_hash TEXT,  -- bcrypt hash
    mfa_enabled BOOLEAN DEFAULT FALSE,
    mfa_secret TEXT,

    -- Timestamps
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW(),
    last_login_at TIMESTAMPTZ,

    -- Constraints
    CONSTRAINT valid_account_status CHECK (account_status IN ('UNCONFIRMED', 'CONFIRMED', 'ARCHIVED', 'COMPROMISED', 'RESET_REQUIRED'))
);

CREATE INDEX idx_users_sub ON users(sub);
CREATE INDEX idx_users_email ON users(email);
CREATE INDEX idx_users_username ON users(username);

-- Refresh tokens (for JWT refresh flow)
CREATE TABLE IF NOT EXISTS refresh_tokens (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID REFERENCES users(id) ON DELETE CASCADE,

    token_hash VARCHAR(64) UNIQUE NOT NULL,  -- SHA256 of refresh token
    device_id VARCHAR(100),
    user_agent TEXT,
    ip_address INET,

    expires_at TIMESTAMPTZ NOT NULL,
    revoked_at TIMESTAMPTZ,

    created_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX idx_refresh_tokens_user_id ON refresh_tokens(user_id);
CREATE INDEX idx_refresh_tokens_expires_at ON refresh_tokens(expires_at);

-- Email verification tokens
CREATE TABLE IF NOT EXISTS verification_tokens (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID REFERENCES users(id) ON DELETE CASCADE,

    token_hash VARCHAR(64) UNIQUE NOT NULL,
    token_type VARCHAR(20) NOT NULL,  -- 'email_verify', 'password_reset', 'mfa_setup'

    expires_at TIMESTAMPTZ NOT NULL,
    used_at TIMESTAMPTZ,

    created_at TIMESTAMPTZ DEFAULT NOW(),

    CONSTRAINT valid_token_type CHECK (token_type IN ('email_verify', 'password_reset', 'mfa_setup'))
);

CREATE INDEX idx_verification_tokens_user_id ON verification_tokens(user_id);
CREATE INDEX idx_verification_tokens_expires_at ON verification_tokens(expires_at);

-- Updated_at trigger for users table
CREATE TRIGGER update_users_updated_at BEFORE UPDATE ON users
    FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();

-- Comments
COMMENT ON TABLE users IS 'User accounts with Cognito-style authentication';
COMMENT ON TABLE refresh_tokens IS 'Refresh tokens for JWT token refresh flow';
COMMENT ON TABLE verification_tokens IS 'Email verification and password reset tokens';
