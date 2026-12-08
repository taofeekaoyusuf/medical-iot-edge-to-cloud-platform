"""Globally unique telemetry identities, bounded quarantine and transactional outbox."""

from alembic import op

revision = "0002_telemetry"
down_revision = "0001_registry"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    CREATE SCHEMA telemetry;
    CREATE TABLE telemetry.budget (
        singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
        events bigint NOT NULL DEFAULT 0,
        payload_bytes bigint NOT NULL DEFAULT 0,
        rejections bigint NOT NULL DEFAULT 0,
        outbox bigint NOT NULL DEFAULT 0
    );
    INSERT INTO telemetry.budget DEFAULT VALUES;
    CREATE TABLE telemetry.event_keys (
        device_id text NOT NULL, event_id uuid NOT NULL, digest text NOT NULL,
        committed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        PRIMARY KEY (device_id,event_id)
    );
    CREATE TABLE telemetry.boots (
        device_id text NOT NULL, boot_sequence bigint NOT NULL, boot_id uuid NOT NULL,
        PRIMARY KEY(device_id,boot_sequence)
    );
    CREATE TABLE telemetry.sequences (
        device_id text NOT NULL, boot_sequence bigint NOT NULL, sequence bigint NOT NULL,
        event_id uuid NOT NULL, PRIMARY KEY(device_id,boot_sequence,sequence)
    );
    CREATE TABLE telemetry.events (
        device_id text NOT NULL, event_id uuid NOT NULL,
        payload jsonb NOT NULL, ingress jsonb NOT NULL,
        PRIMARY KEY(device_id,event_id),
        FOREIGN KEY(device_id,event_id) REFERENCES telemetry.event_keys
    );
    CREATE TABLE telemetry.quarantine (
        digest text NOT NULL, reason text NOT NULL, device_id text, event_id uuid,
        observed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        PRIMARY KEY(digest,reason)
    );
    CREATE TABLE telemetry.outbox (
        outbox_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        kind text NOT NULL CHECK(kind IN ('receipt','domain')),
        device_id text NOT NULL, event_id uuid NOT NULL, digest text NOT NULL,
        payload jsonb NOT NULL, revision bigint NOT NULL DEFAULT 1,
        lease_token uuid, lease_until timestamptz, delivered_at timestamptz,
        UNIQUE(kind,device_id,event_id,digest)
    );
    CREATE INDEX outbox_pending ON telemetry.outbox(outbox_id) WHERE delivered_at IS NULL;
    """)


def downgrade():
    op.execute("DROP SCHEMA telemetry CASCADE")
