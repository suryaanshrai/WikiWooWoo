"""An overview covers chosen questions instead of one chat, and can be of several kinds.

Revision ID: 0007_overview_questions
Revises: 0006_remove_optional_services
Create Date: 2026-12-22 23:00:00+00:00
"""

from __future__ import annotations

from alembic import op

revision = "0007_overview_questions"
down_revision = "0006_remove_optional_services"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # A saved text keeps the questions that it was written from: the newest 50 at that time.
    op.execute(
        """
        ALTER TABLE map_overviews
            ADD COLUMN kind text NOT NULL DEFAULT 'summary'
                CHECK (kind IN ('summary', 'compare', 'timeline')),
            ADD COLUMN run_ids uuid[];
        ALTER TABLE map_overviews ALTER COLUMN kind DROP DEFAULT;

        UPDATE map_overviews o
        SET run_ids = (
            SELECT array_agg(newest.id ORDER BY newest.id)
            FROM (
                SELECT r.id FROM runs r JOIN answers a ON a.run_id = r.id
                WHERE r.user_id = o.user_id AND a.created_at <= o.covers_until
                  AND (o.chat_id IS NULL OR r.chat_id = o.chat_id)
                ORDER BY r.created_at DESC, r.id DESC
                LIMIT 50
            ) newest
        );
        DELETE FROM map_overviews WHERE run_ids IS NULL;
        DELETE FROM map_overviews o USING map_overviews newer
        WHERE newer.user_id = o.user_id AND newer.run_ids = o.run_ids AND newer.id > o.id;

        ALTER TABLE map_overviews
            ALTER COLUMN run_ids SET NOT NULL,
            DROP COLUMN chat_id,
            DROP COLUMN covers_until,
            ADD UNIQUE (user_id, kind, run_ids);
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DELETE FROM map_overviews;
        ALTER TABLE map_overviews
            DROP COLUMN kind,
            DROP COLUMN run_ids,
            ADD COLUMN chat_id uuid REFERENCES chats ON DELETE CASCADE,
            ADD COLUMN covers_until timestamptz,
            ADD UNIQUE NULLS NOT DISTINCT (user_id, chat_id);
        """
    )
