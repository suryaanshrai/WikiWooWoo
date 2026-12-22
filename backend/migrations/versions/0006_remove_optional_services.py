"""Drop what only the captcha and the tracing service used.

Revision ID: 0006_remove_optional_services
Revises: 0005_research_map
Create Date: 2026-12-22 20:00:00+00:00
"""

from __future__ import annotations

from alembic import op

revision = "0006_remove_optional_services"
down_revision = "0005_research_map"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        DELETE FROM service_flags WHERE key = 'captcha_enabled';
        ALTER TABLE llm_usage DROP COLUMN trace_id;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        ALTER TABLE llm_usage ADD COLUMN trace_id text;
        INSERT INTO service_flags (key, value, updated_at)
        VALUES ('captcha_enabled', 'true'::jsonb, now())
        ON CONFLICT (key) DO NOTHING;
        """
    )
