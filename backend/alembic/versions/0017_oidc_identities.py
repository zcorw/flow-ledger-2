"""Add user_oidc_identities and ephemeral oidc_auth_states tables."""

import sqlalchemy as sa

from alembic import op

revision = "0017_oidc_identities"
down_revision = "0016_institution_payment"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "user_oidc_identities",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("issuer", sa.String(length=512), nullable=False),
        sa.Column("subject", sa.String(length=255), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("issuer", "subject", name="uq_user_oidc_identities_issuer_subject"),
    )
    op.create_index(
        "ix_user_oidc_identities_user_id",
        "user_oidc_identities",
        ["user_id"],
        unique=True,
    )

    op.create_table(
        "oidc_auth_states",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("state_hash", sa.String(length=64), nullable=False),
        sa.Column("tx_hash", sa.String(length=64), nullable=False),
        sa.Column("nonce", sa.String(length=128), nullable=False),
        sa.Column("code_verifier", sa.String(length=256), nullable=False),
        sa.Column("redirect_uri", sa.String(length=512), nullable=False),
        sa.Column("return_to", sa.String(length=512), nullable=False),
        sa.Column("intent", sa.String(length=16), server_default="login", nullable=False),
        sa.Column("bind_user_id", sa.Uuid(), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["bind_user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_oidc_auth_states_state_hash",
        "oidc_auth_states",
        ["state_hash"],
        unique=True,
    )
    op.create_index("ix_oidc_auth_states_tx_hash", "oidc_auth_states", ["tx_hash"], unique=False)
    op.create_index(
        "ix_oidc_auth_states_bind_user_id", "oidc_auth_states", ["bind_user_id"], unique=False
    )
    op.create_index(
        "ix_oidc_auth_states_expires_at", "oidc_auth_states", ["expires_at"], unique=False
    )


def downgrade():
    op.drop_index("ix_oidc_auth_states_expires_at", table_name="oidc_auth_states")
    op.drop_index("ix_oidc_auth_states_bind_user_id", table_name="oidc_auth_states")
    op.drop_index("ix_oidc_auth_states_tx_hash", table_name="oidc_auth_states")
    op.drop_index("ix_oidc_auth_states_state_hash", table_name="oidc_auth_states")
    op.drop_table("oidc_auth_states")

    op.drop_index("ix_user_oidc_identities_user_id", table_name="user_oidc_identities")
    op.drop_table("user_oidc_identities")
