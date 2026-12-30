-- KEL-300: persistent per-device sessions and rotating refresh tokens.
CREATE TABLE IF NOT EXISTS auth_sessions (
    id uuid PRIMARY KEY,
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    family_id uuid NOT NULL,
    tenant_id uuid REFERENCES tenants(id) ON DELETE SET NULL,
    role_id uuid REFERENCES roles(id) ON DELETE SET NULL,
    member_id uuid REFERENCES tenant_members(id) ON DELETE SET NULL,
    device_label varchar(120),
    expires_at timestamp with time zone NOT NULL,
    revoked_at timestamp with time zone,
    last_refreshed_at timestamp with time zone NOT NULL DEFAULT now(),
    created_at timestamp with time zone NOT NULL DEFAULT now(),
    updated_at timestamp with time zone NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_auth_sessions_user_active
    ON auth_sessions(user_id) WHERE revoked_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_auth_sessions_family
    ON auth_sessions(family_id);

CREATE TABLE IF NOT EXISTS auth_refresh_tokens (
    token_hash varchar(64) PRIMARY KEY,
    session_id uuid NOT NULL REFERENCES auth_sessions(id) ON DELETE CASCADE,
    family_id uuid NOT NULL,
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires_at timestamp with time zone NOT NULL,
    used_at timestamp with time zone,
    revoked_at timestamp with time zone,
    replaced_by_hash varchar(64),
    created_at timestamp with time zone NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_auth_refresh_tokens_session
    ON auth_refresh_tokens(session_id);
CREATE INDEX IF NOT EXISTS idx_auth_refresh_tokens_family
    ON auth_refresh_tokens(family_id);
CREATE INDEX IF NOT EXISTS idx_auth_refresh_tokens_user_active
    ON auth_refresh_tokens(user_id) WHERE revoked_at IS NULL AND used_at IS NULL;
