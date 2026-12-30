ALTER TABLE configuration_versions
    ADD COLUMN IF NOT EXISTS reason text NOT NULL DEFAULT '';

ALTER TABLE configuration_reports
    DROP CONSTRAINT IF EXISTS configuration_reports_status_check;

ALTER TABLE configuration_reports
    ADD CONSTRAINT configuration_reports_status_check
    CHECK (status IN ('pending', 'partial', 'applied', 'failed', 'rollback'));

ALTER TABLE configuration_reports
    ADD COLUMN IF NOT EXISTS reason text NOT NULL DEFAULT '';

ALTER TABLE configuration_reports
    ADD COLUMN IF NOT EXISTS deployments jsonb NOT NULL DEFAULT '[]'::jsonb;

-- Secret Manager rotation metadata only; plaintext secret values are never stored here.
CREATE TABLE IF NOT EXISTS secret_rotations (
    id bigserial PRIMARY KEY,
    environment varchar(64) NOT NULL,
    secret_key varchar(128) NOT NULL,
    gcp_secret_name varchar(255) NOT NULL,
    target_secret_version varchar(64) NOT NULL,
    previous_secret_version varchar(64),
    status varchar(24) NOT NULL CHECK (status IN ('pending', 'partial', 'applied', 'failed', 'rolled_back')),
    reason text NOT NULL DEFAULT '',
    deployments jsonb NOT NULL DEFAULT '[]'::jsonb,
    initiated_by uuid NOT NULL REFERENCES users(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_secret_rotations_scope_created
    ON secret_rotations (environment, secret_key, created_at DESC);
