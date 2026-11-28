"""Registry-owned device identities, credentials and durable operations."""

from alembic import op

revision = "0001_registry"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    CREATE SCHEMA registry;
    CREATE TABLE registry.devices (
        device_id text PRIMARY KEY CHECK (device_id ~ '^PUMP-[0-9]{5}$'
            AND substring(device_id from 6)::int BETWEEN 1 AND 50000),
        label text NOT NULL CHECK (length(label) BETWEEN 1 AND 80),
        status text NOT NULL CHECK (status IN
            ('pending','active','rotating','disabling','disabled')),
        created_at timestamptz NOT NULL DEFAULT now()
    );
    CREATE TABLE registry.operations (
        operation_id uuid PRIMARY KEY,
        actor text NOT NULL,
        route text NOT NULL,
        idempotency_key uuid,
        request_hash text NOT NULL,
        device_id text NOT NULL REFERENCES registry.devices,
        kind text NOT NULL CHECK (kind IN ('register','rotate','disable')),
        status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','succeeded')),
        created_at timestamptz NOT NULL DEFAULT now(),
        completed_at timestamptz,
        UNIQUE(actor, route, idempotency_key)
    );
    CREATE UNIQUE INDEX one_pending_operation ON registry.operations(device_id)
        WHERE status = 'pending';
    CREATE TABLE registry.credentials (
        serial text PRIMARY KEY,
        device_id text NOT NULL REFERENCES registry.devices,
        operation_id uuid NOT NULL REFERENCES registry.operations,
        certificate text NOT NULL,
        expires_at timestamptz NOT NULL,
        retire_at timestamptz,
        revoked_at timestamptz
    );
    CREATE TABLE registry.audit (
        audit_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        operation_id uuid NOT NULL REFERENCES registry.operations,
        action text NOT NULL,
        reason text,
        happened_at timestamptz NOT NULL DEFAULT now()
    );
    """)


def downgrade():
    # Explicit migration rollback only; never invoked by the runner.
    op.execute("DROP SCHEMA registry CASCADE")
