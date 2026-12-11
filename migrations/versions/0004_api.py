"""Notification request idempotency and indexes for bounded application queries."""

from alembic import op

revision = "0004_api"
down_revision = "0003_health"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
    CREATE TABLE notifications.requests (
        actor text NOT NULL, route text NOT NULL, key uuid NOT NULL, digest text NOT NULL,
        response jsonb NOT NULL, comment text NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY(actor,route,key)
    );
    CREATE INDEX telemetry_latest ON telemetry.events
        (device_id, ((payload->>'boot_sequence')::bigint) DESC,
         ((payload->>'sequence')::bigint) DESC);
    CREATE INDEX incident_page ON notifications.incidents(opened_at,incident_id);
    """)


def downgrade():
    op.execute("""DROP INDEX notifications.incident_page;
        DROP INDEX telemetry.telemetry_latest; DROP TABLE notifications.requests""")
