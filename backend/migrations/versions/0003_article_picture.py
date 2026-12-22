"""Keep the lead picture that Wikipedia shows for an article: url, width, height and file page.

Revision ID: 0003_article_picture
Revises: 0002_sources_section_index
Create Date: 2026-12-22 18:00:00+00:00
"""

from __future__ import annotations

from alembic import op

revision = "0003_article_picture"
down_revision = "0002_sources_section_index"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE articles ADD COLUMN picture jsonb")


def downgrade() -> None:
    op.execute("ALTER TABLE articles DROP COLUMN picture")
