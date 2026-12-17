"""Keep recognition suggestions separate from user-edited drafts."""

import sqlalchemy as sa

from alembic import op

revision = "0018_receipt_suggestions"
down_revision = "0017_oidc_identities"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("receipts") as batch:
        batch.add_column(sa.Column("suggested_category", sa.String(30), nullable=True))
        batch.add_column(sa.Column("suggested_account_id", sa.Uuid(), nullable=True))
        batch.create_foreign_key(
            "fk_receipts_suggested_account", "accounts", ["suggested_account_id"], ["id"],
            ondelete="SET NULL",
        )


def downgrade():
    with op.batch_alter_table("receipts") as batch:
        batch.drop_constraint("fk_receipts_suggested_account", type_="foreignkey")
        batch.drop_column("suggested_account_id")
        batch.drop_column("suggested_category")
