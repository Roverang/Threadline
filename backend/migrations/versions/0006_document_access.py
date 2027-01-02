"""document visibility and grants

Revision ID: 0006
Revises: 0005
Create Date: 2027-01-02
"""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Existing documents stay readable by every member, as they were.
    op.add_column(
        "documents",
        sa.Column("visibility", sa.String(16), server_default="workspace", nullable=False),
    )
    op.create_check_constraint(
        op.f("ck_documents_visibility"), "documents", "visibility IN ('workspace', 'restricted')"
    )
    # One copy per uploader, not per workspace: refusing a file because a hidden document has
    # the same content would reveal that the document exists.
    op.drop_constraint("uq_documents_workspace_content", "documents")
    op.create_unique_constraint(
        "uq_documents_workspace_content_uploader",
        "documents",
        ["workspace_id", "content_hash", "uploaded_by"],
    )
    op.create_table(
        "document_grants",
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.PrimaryKeyConstraint("document_id", "user_id", name="pk_document_grants"),
        sa.ForeignKeyConstraint(
            ["document_id", "workspace_id"],
            ["documents.id", "documents.workspace_id"],
            ondelete="CASCADE",
            name="fk_document_grants_document",
        ),
        # Only members can hold a grant, and it goes when the membership does.
        sa.ForeignKeyConstraint(
            ["workspace_id", "user_id"],
            ["memberships.workspace_id", "memberships.user_id"],
            ondelete="CASCADE",
            name="fk_document_grants_membership",
        ),
    )
    op.create_index("ix_document_grants_member", "document_grants", ["workspace_id", "user_id"])


def downgrade() -> None:
    # Older code shows every document to every member.
    restricted = op.get_bind().scalar(
        sa.text("SELECT count(*) FROM documents WHERE visibility = 'restricted'")
    )
    if restricted:
        raise RuntimeError(f"{restricted} restricted documents would become visible to all.")
    op.drop_table("document_grants")
    op.drop_constraint("uq_documents_workspace_content_uploader", "documents")
    op.create_unique_constraint(
        "uq_documents_workspace_content", "documents", ["workspace_id", "content_hash"]
    )
    op.drop_constraint(op.f("ck_documents_visibility"), "documents")
    op.drop_column("documents", "visibility")
