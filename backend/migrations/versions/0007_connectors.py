"""external connectors

Revision ID: 0007
Revises: 0006
Create Date: 2027-01-02
"""

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def _time(name: str, **kwargs) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), **kwargs)


def upgrade() -> None:
    op.create_table(
        "connections",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid()),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("account_id", sa.String(255), nullable=False),
        sa.Column("account_label", sa.String(320), nullable=False),
        sa.Column("credentials", sa.Text()),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("selection", sa.JSON(), nullable=False),
        sa.Column("error", sa.String(300)),
        sa.Column("warning", sa.String(300)),
        sa.Column("failures", sa.Integer(), nullable=False),
        _time("queued_at"),
        _time("finished_at"),
        _time("cycle_started_at"),
        _time("last_synced_at"),
        _time("confirmed_at"),
        _time("created_at", server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_connections"),
        sa.UniqueConstraint(
            "workspace_id", "user_id", "provider", name="uq_connections_workspace_id"
        ),
        sa.CheckConstraint(
            "status IN ('active', 'revoked', 'disconnected')", name=op.f("ck_connections_status")
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            ondelete="CASCADE",
            name="fk_connections_workspace_id_workspaces",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], ondelete="SET NULL", name="fk_connections_user_id_users"
        ),
    )
    op.create_index("ix_connections_workspace_id", "connections", ["workspace_id"])
    op.create_index("ix_connections_user_id", "connections", ["user_id"])

    op.add_column("documents", sa.Column("connection_id", sa.Uuid()))
    op.add_column("documents", sa.Column("source", sa.String(32)))
    op.add_column("documents", sa.Column("external_id", sa.String(255)))
    op.add_column("documents", sa.Column("external_version", sa.String(255)))
    op.add_column("documents", _time("checked_at"))
    op.create_foreign_key(
        "fk_documents_connection_id_connections",
        "documents",
        "connections",
        ["connection_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_unique_constraint(
        "uq_documents_connection_item", "documents", ["connection_id", "external_id"]
    )

    op.create_table(
        "document_principals",
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("principal", sa.String(400), nullable=False),
        _time("expires_at"),
        sa.PrimaryKeyConstraint("document_id", "principal", name="pk_document_principals"),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["documents.id"],
            ondelete="CASCADE",
            name="fk_document_principals_document_id_documents",
        ),
    )


def downgrade() -> None:
    # Older code would show every imported document to every member.
    imported = op.get_bind().scalar(
        sa.text("SELECT count(*) FROM documents WHERE connection_id IS NOT NULL")
    )
    if imported:
        raise RuntimeError(f"{imported} imported documents would become visible to all.")
    op.drop_table("document_principals")
    op.drop_constraint("uq_documents_connection_item", "documents")
    op.drop_constraint("fk_documents_connection_id_connections", "documents")
    for column in ("checked_at", "external_version", "external_id", "source", "connection_id"):
        op.drop_column("documents", column)
    op.drop_table("connections")
