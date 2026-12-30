-- KEL-304: per-session mobile push notification device token registry.
CREATE TABLE IF NOT EXISTS user_device_tokens (
    id uuid PRIMARY KEY,
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    session_id uuid NOT NULL REFERENCES auth_sessions(id) ON DELETE CASCADE,
    tenant_id uuid REFERENCES tenants(id) ON DELETE SET NULL,
    platform varchar(16) NOT NULL CHECK (platform IN ('ios', 'android')),
    provider varchar(16) NOT NULL CHECK (provider IN ('fcm', 'apns')),
    token_hash varchar(64) NOT NULL,
    token text NOT NULL,
    app_version varchar(64),
    last_seen_at timestamp with time zone NOT NULL DEFAULT now(),
    revoked_at timestamp with time zone,
    created_at timestamp with time zone NOT NULL DEFAULT now(),
    updated_at timestamp with time zone NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_user_device_tokens_active_token_hash
    ON user_device_tokens(token_hash) WHERE revoked_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_user_device_tokens_user_active
    ON user_device_tokens(user_id) WHERE revoked_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_user_device_tokens_session_active
    ON user_device_tokens(session_id) WHERE revoked_at IS NULL;
