"""chunks with embeddings

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-28
"""

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import HALFVEC

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.create_unique_constraint("uq_documents_id_workspace", "documents", ["id", "workspace_id"])
    op.create_table(
        "chunks",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("page", sa.Integer(), nullable=True),
        sa.Column("start", sa.Integer(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("embedding_key", sa.String(200), nullable=False),
        sa.Column("embedding", HALFVEC(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_chunks"),
        sa.ForeignKeyConstraint(
            ["document_id", "workspace_id"],
            ["documents.id", "documents.workspace_id"],
            ondelete="CASCADE",
            name="fk_chunks_document",
        ),
        sa.UniqueConstraint("document_id", "position", name="uq_chunks_document_position"),
    )
    op.create_index("ix_chunks_reuse", "chunks", ["workspace_id", "embedding_key", "content_hash"])
    op.create_index(
        "ix_chunks_embedding_768",
        "chunks",
        [sa.text("(embedding::halfvec(768)) halfvec_cosine_ops")],
        postgresql_using="hnsw",
        postgresql_where=sa.text("vector_dims(embedding) = 768"),
    )
    # "Ready" now means searchable, which nothing is yet. app.reindex processes these again.
    op.execute("UPDATE documents SET status = 'queued', attempts = 0 WHERE status = 'ready'")


def downgrade() -> None:
    op.drop_table("chunks")
    op.drop_constraint("uq_documents_id_workspace", "documents")
    # The extension stays: other schemas in the database may use it.
