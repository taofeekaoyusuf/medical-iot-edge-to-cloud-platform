"""Durable health snapshots, transition outbox and operational incident audit."""

from alembic import op

revision = "0003_health"
down_revision = "0002_telemetry"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    CREATE SCHEMA health;
    CREATE SCHEMA notifications;
    CREATE TABLE health.budget (
        singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
        transitions bigint NOT NULL DEFAULT 0
    );
    INSERT INTO health.budget DEFAULT VALUES;
    CREATE TABLE health.device_state (
        device_id text PRIMARY KEY, state jsonb NOT NULL,
        version bigint NOT NULL DEFAULT 0, updated_at timestamptz NOT NULL,
        next_check timestamptz NOT NULL
    );
    CREATE INDEX health_due ON health.device_state(next_check);
    CREATE TABLE health.outbox (
        device_id text NOT NULL, version bigint NOT NULL, conditions jsonb NOT NULL,
        created_at timestamptz NOT NULL, delivered_at timestamptz,
        PRIMARY KEY(device_id,version)
    );
    CREATE INDEX health_pending ON health.outbox(created_at) WHERE delivered_at IS NULL;
    CREATE TABLE notifications.incidents (
        incident_id uuid PRIMARY KEY, device_id text NOT NULL, rule text NOT NULL,
        opened_at timestamptz NOT NULL, resolved_at timestamptz,
        acknowledged_at timestamptz, acknowledged_by text
    );
    CREATE UNIQUE INDEX one_open_incident ON notifications.incidents(device_id,rule)
        WHERE resolved_at IS NULL;
    CREATE TABLE notifications.audit (
        incident_id uuid NOT NULL REFERENCES notifications.incidents,
        action text NOT NULL CHECK(action IN ('opened','acknowledged','resolved')),
        at timestamptz NOT NULL, actor text NOT NULL,
        PRIMARY KEY(incident_id,action)
    );
    """)


def downgrade():
    op.execute("DROP SCHEMA notifications CASCADE; DROP SCHEMA health CASCADE")
