"""Plain-language descriptions, categories and examples on tenant rules."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0020_rule_descriptions"
down_revision = "0019_signup_codes"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("rules", sa.Column("description", sa.Text(), nullable=True))
    op.add_column("rules", sa.Column("category", sa.Text(), nullable=True))
    op.add_column("rules", sa.Column("examples", JSONB(), nullable=True))


def downgrade():
    op.drop_column("rules", "examples")
    op.drop_column("rules", "category")
    op.drop_column("rules", "description")
