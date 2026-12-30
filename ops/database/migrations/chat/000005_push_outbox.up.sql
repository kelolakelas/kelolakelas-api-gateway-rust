-- KEL-305: durable transactional outbox for mobile push notifications.
CREATE TABLE IF NOT EXISTS push_notification_outbox (
    id uuid PRIMARY KEY,
    idempotency_key varchar(255) NOT NULL UNIQUE,
    target_user_id uuid,
    target_tenant_id uuid,
    target_permission varchar(64),
    exclude_user_id uuid,
    kind varchar(64) NOT NULL,
    title varchar(120) NOT NULL,
    body varchar(240) NOT NULL,
    data jsonb NOT NULL DEFAULT '{}'::jsonb,
    status varchar(32) NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'processing', 'sent', 'skipped', 'failed')),
    attempt_count integer NOT NULL DEFAULT 0,
    next_attempt_at timestamp with time zone NOT NULL DEFAULT now(),
    claimed_at timestamp with time zone,
    sent_at timestamp with time zone,
    last_error varchar(255),
    created_at timestamp with time zone NOT NULL DEFAULT now(),
    updated_at timestamp with time zone NOT NULL DEFAULT now(),
    CONSTRAINT push_outbox_target_check CHECK (
        target_user_id IS NOT NULL
        OR (target_tenant_id IS NOT NULL AND target_permission IS NOT NULL)
    )
);
CREATE INDEX IF NOT EXISTS idx_push_outbox_due
    ON push_notification_outbox(next_attempt_at, created_at)
    WHERE status IN ('pending', 'processing');
