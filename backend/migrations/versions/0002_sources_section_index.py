"""Index chunks.section_id so deleting sections does not scan every chunk.

``chunks.section_id`` cascades from ``sections``. Without an index each deleted section scans the
whole ``chunks`` table (about 13 ms at 48k chunks), so a purge batch of 100 articles runs into the
5 s statement timeout and never finishes (D-51).

Revision ID: 0002_sources_section_index
Revises: 0001_initial_schema
Create Date: 2026-12-22 12:00:00+00:00
"""

from __future__ import annotations

from alembic import op

revision = "0002_sources_section_index"
down_revision = "0001_initial_schema"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE INDEX chunks_section ON chunks (section_id)")


def downgrade() -> None:
    op.execute("DROP INDEX chunks_section")
