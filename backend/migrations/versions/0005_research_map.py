"""Store what each answer is about as a vector, and the overviews written for the research map.

Revision ID: 0005_research_map
Revises: 0004_fast_by_default
Create Date: 2026-12-22 19:00:00+00:00
"""

from __future__ import annotations

from alembic import op

revision = "0005_research_map"
down_revision = "0004_fast_by_default"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE answers ADD COLUMN embedding halfvec(1536);

        -- Older answers get one too, as far as their articles are still stored.
        UPDATE answers a
        SET embedding = cited.embedding
        FROM (
            SELECT ci.run_id, avg(ch.embedding) AS embedding
            FROM citations ci
            JOIN run_evidence e ON e.run_id = ci.run_id AND e.label = ci.evidence_label
            JOIN chunks ch ON ch.id = e.chunk_id
            GROUP BY ci.run_id
        ) cited
        WHERE a.run_id = cited.run_id;

        CREATE TABLE map_overviews (
            id           uuid PRIMARY KEY,
            user_id      uuid NOT NULL REFERENCES users ON DELETE CASCADE,
            chat_id      uuid REFERENCES chats ON DELETE CASCADE,
            status       text NOT NULL CHECK (status IN ('queued', 'writing', 'ready', 'failed')),
            error        text CHECK (error IN ('spend_capped', 'failed')),
            content      jsonb,
            covers_until timestamptz,
            requested_at timestamptz NOT NULL DEFAULT now(),
            started_at   timestamptz,
            reserved_usd numeric(12,6) NOT NULL DEFAULT 0,
            cost_usd     numeric(12,6) NOT NULL DEFAULT 0,
            model        text,
            UNIQUE NULLS NOT DISTINCT (user_id, chat_id)
        );
        CREATE INDEX map_overviews_open ON map_overviews (requested_at)
            WHERE status IN ('queued', 'writing');
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE map_overviews")
    op.execute("ALTER TABLE answers DROP COLUMN embedding")
