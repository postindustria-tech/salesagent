"""add publisher_tokens

Revision ID: d4f1a7c92b10
Revises: cd97752b50a2
Create Date: 2026-12-21 16:00:00.000000

One personal access token per admin-UI user, for the publisher MCP server. The table
stores the hash and a display prefix, never the token.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "d4f1a7c92b10"
down_revision: str | Sequence[str] | None = "cd97752b50a2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "publisher_tokens",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("tenant_id", sa.String(50), sa.ForeignKey("tenants.tenant_id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", sa.String(50), sa.ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("token_prefix", sa.String(16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("user_id"),
        sa.UniqueConstraint("token_hash"),
    )
    op.create_index("idx_publisher_tokens_tenant", "publisher_tokens", ["tenant_id"])


def downgrade() -> None:
    op.drop_index("idx_publisher_tokens_tenant", table_name="publisher_tokens")
    op.drop_table("publisher_tokens")
