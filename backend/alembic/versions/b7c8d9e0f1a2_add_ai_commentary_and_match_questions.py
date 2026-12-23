"""add ai commentary and match questions

Revision ID: b7c8d9e0f1a2
Revises: a45c693e5c77
Create Date: 2026-12-23 19:50:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "b7c8d9e0f1a2"
down_revision: Union[str, Sequence[str], None] = "a45c693e5c77"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_unique_constraint("uq_balls_match_id_id", "balls", ["match_id", "id"])

    op.create_table(
        "match_commentary_cursors",
        sa.Column("match_id", sa.String(length=64), nullable=False),
        sa.Column("last_publish_seq", sa.BigInteger(), server_default="0", nullable=False),
        sa.CheckConstraint(
            "last_publish_seq >= 0",
            name="ck_match_commentary_cursors_last_publish_seq_non_negative",
        ),
        sa.ForeignKeyConstraint(["match_id"], ["matches.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("match_id"),
    )

    op.create_table(
        "ball_commentary",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("match_id", sa.String(length=64), nullable=False),
        sa.Column("ball_id", sa.Integer(), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="pending", nullable=False),
        sa.Column("text", sa.String(length=1000), nullable=True),
        sa.Column("model", sa.String(length=128), nullable=True),
        sa.Column("publish_seq", sa.BigInteger(), nullable=True),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "next_attempt_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("locked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lease_token", sa.Uuid(), nullable=True),
        sa.Column("last_error", sa.String(length=500), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('pending', 'processing', 'completed', 'failed')",
            name="ck_ball_commentary_status",
        ),
        sa.CheckConstraint(
            "attempts >= 0",
            name="ck_ball_commentary_attempts_non_negative",
        ),
        sa.CheckConstraint("seq > 0", name="ck_ball_commentary_seq_positive"),
        sa.CheckConstraint(
            "publish_seq IS NULL OR publish_seq > 0",
            name="ck_ball_commentary_publish_seq_positive",
        ),
        sa.ForeignKeyConstraint(
            ["match_id", "ball_id"],
            ["balls.match_id", "balls.id"],
            name="fk_ball_commentary_match_ball",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(["match_id"], ["matches.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("ball_id", name="uq_ball_commentary_ball_id"),
        sa.UniqueConstraint("match_id", "seq", name="uq_ball_commentary_match_seq"),
        sa.UniqueConstraint(
            "match_id",
            "publish_seq",
            name="uq_ball_commentary_match_publish_seq",
        ),
    )
    op.create_index(
        "ix_ball_commentary_status_next_attempt",
        "ball_commentary",
        ["status", "next_attempt_at"],
        unique=False,
    )
    op.create_index(
        "ix_ball_commentary_match_publish_seq",
        "ball_commentary",
        ["match_id", "publish_seq"],
        unique=False,
    )
    op.create_index(
        "ix_ball_commentary_match_seq",
        "ball_commentary",
        ["match_id", "seq"],
        unique=False,
    )

    op.create_table(
        "match_questions",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("match_id", sa.String(length=64), nullable=False),
        sa.Column("question", sa.String(length=500), nullable=False),
        sa.Column("answer", sa.String(length=4000), nullable=False),
        sa.Column("grounded", sa.Boolean(), nullable=False),
        sa.Column("snapshot_seq", sa.Integer(), nullable=False),
        sa.Column("citations", sa.JSON(), nullable=False),
        sa.Column("model", sa.String(length=128), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "snapshot_seq >= 0",
            name="ck_match_questions_snapshot_seq_non_negative",
        ),
        sa.ForeignKeyConstraint(["match_id"], ["matches.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_match_questions_user_created_at",
        "match_questions",
        ["user_id", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_match_questions_match_id_created_at",
        "match_questions",
        ["match_id", "created_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_match_questions_match_id_created_at", table_name="match_questions")
    op.drop_index("ix_match_questions_user_created_at", table_name="match_questions")
    op.drop_table("match_questions")

    op.drop_index("ix_ball_commentary_match_seq", table_name="ball_commentary")
    op.drop_index("ix_ball_commentary_match_publish_seq", table_name="ball_commentary")
    op.drop_index("ix_ball_commentary_status_next_attempt", table_name="ball_commentary")
    op.drop_table("ball_commentary")

    op.drop_table("match_commentary_cursors")

    op.drop_constraint("uq_balls_match_id_id", "balls", type_="unique")
