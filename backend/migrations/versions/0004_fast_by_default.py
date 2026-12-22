"""Move users to the new default mode, Fast.

The old default was saved with every account, so a saved "detailed" does not mean that the user
chose it.

Revision ID: 0004_fast_by_default
Revises: 0002_sources_section_index
Create Date: 2026-12-22 18:00:00+00:00
"""

from __future__ import annotations

from alembic import op

revision = "0004_fast_by_default"
down_revision = "0002_sources_section_index"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        UPDATE users
        SET settings = settings || '{"default_mode": "fast"}'
        WHERE settings ->> 'default_mode' = 'detailed'
        """
    )


def downgrade() -> None:
    """Nothing to undo: "fast" is a valid setting in the old version too."""
