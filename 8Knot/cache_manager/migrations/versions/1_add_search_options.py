"""add search_options

Revision ID: 1
Revises:
Create Date: 2026-12-04
"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "1"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    # IF NOT EXISTS: caches created by earlier builds of this branch already have the table.
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    op.execute(
        """
        CREATE UNLOGGED TABLE IF NOT EXISTS search_options(
            value text PRIMARY KEY,
            label text NOT NULL,
            search_text text NOT NULL,
            item_type text NOT NULL,
            search_tsv tsvector GENERATED ALWAYS AS (
                to_tsvector('simple', regexp_replace(search_text, '[-_./]+', ' ', 'g'))
            ) STORED
        )
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS search_options_fts_idx
        ON search_options
        USING GIN (search_tsv) WITH (fastupdate = off)
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS search_options_trgm_idx
        ON search_options
        USING GIN (search_text gin_trgm_ops) WITH (fastupdate = off)
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS search_options")
