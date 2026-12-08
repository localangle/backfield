"""Unified Stylebook review: review runs and verdict cache replace the separate AI reviews.

Drops the candidate and cleanup AI review tables (their proposals are superseded by
review-run recommendations), adds ``stylebook_review_run`` and ``stylebook_review_verdict``,
links check runs to a review run, stores a recommendation on check results, and lets AI call
records belong to a review run instead of a project.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "087_stylebook_review_run"
down_revision: str | None = "086_cleanup_action_no_canonical"
branch_labels: Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_IN_FLIGHT = "status IN ('queued', 'running')"


def upgrade() -> None:
    op.execute("DROP TABLE IF EXISTS stylebook_cleanup_ai_proposal")
    op.execute("DROP TABLE IF EXISTS stylebook_cleanup_ai_review")
    op.execute("DROP TABLE IF EXISTS stylebook_candidate_ai_review")

    op.create_table(
        "stylebook_review_run",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("stylebook_id", sa.Integer(), sa.ForeignKey("stylebook.id"), nullable=False),
        sa.Column(
            "organization_id",
            sa.Integer(),
            sa.ForeignKey("backfield_organization.id"),
            nullable=False,
        ),
        sa.Column("status", sa.Text(), server_default="queued", nullable=False),
        sa.Column("phase", sa.Text(), nullable=True),
        sa.Column("progress_json", sa.JSON(), nullable=False),
        sa.Column("cursor_json", sa.JSON(), nullable=True),
        sa.Column(
            "model_config_id",
            sa.Text(),
            sa.ForeignKey("backfield_ai_model_config.id"),
            nullable=True,
        ),
        sa.Column("provider_model_id", sa.Text(), nullable=True),
        sa.Column("estimate_json", sa.JSON(), nullable=True),
        sa.Column("model_call_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("actual_cost", sa.Numeric(18, 12), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column(
            "created_by_user_id",
            sa.Integer(),
            sa.ForeignKey("backfield_user.id"),
            nullable=True,
        ),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
    )
    op.create_index("ix_stylebook_review_run_stylebook_id", "stylebook_review_run", ["stylebook_id"])
    op.create_index(
        "ix_stylebook_review_run_organization_id", "stylebook_review_run", ["organization_id"]
    )
    op.create_index(
        "ix_stylebook_review_run_model_config_id", "stylebook_review_run", ["model_config_id"]
    )
    op.create_index(
        "ix_stylebook_review_run_created_by_user_id", "stylebook_review_run", ["created_by_user_id"]
    )
    op.create_index(
        "ix_stylebook_review_run_stylebook_created",
        "stylebook_review_run",
        ["stylebook_id", "created_at"],
    )
    op.create_index(
        "uq_stylebook_review_run_in_flight",
        "stylebook_review_run",
        ["stylebook_id"],
        unique=True,
        postgresql_where=sa.text(_IN_FLIGHT),
    )

    op.create_table(
        "stylebook_review_verdict",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("stylebook_id", sa.Integer(), sa.ForeignKey("stylebook.id"), nullable=False),
        sa.Column("entity_type", sa.Text(), nullable=False),
        sa.Column("question_kind", sa.Text(), nullable=False),
        sa.Column("fingerprint", sa.Text(), nullable=False),
        sa.Column("algorithm_version", sa.Text(), nullable=False),
        sa.Column("verdict_json", sa.JSON(), nullable=False),
        sa.Column("provider_model_id", sa.Text(), nullable=True),
        sa.Column(
            "review_run_id",
            sa.Text(),
            sa.ForeignKey("stylebook_review_run.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.UniqueConstraint(
            "stylebook_id",
            "entity_type",
            "question_kind",
            "fingerprint",
            "algorithm_version",
            name="uq_stylebook_review_verdict_key",
        ),
    )
    op.create_index(
        "ix_stylebook_review_verdict_stylebook_id", "stylebook_review_verdict", ["stylebook_id"]
    )

    op.add_column(
        "stylebook_cleanup_check_run",
        sa.Column(
            "review_run_id",
            sa.Text(),
            sa.ForeignKey("stylebook_review_run.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.create_index(
        "ix_stylebook_cleanup_check_run_review_run_id",
        "stylebook_cleanup_check_run",
        ["review_run_id"],
    )
    op.add_column(
        "stylebook_cleanup_check_result",
        sa.Column("recommendation_json", sa.JSON(), nullable=True),
    )

    op.alter_column("backfield_ai_call_record", "project_id", existing_type=sa.Integer(), nullable=True)
    op.add_column(
        "backfield_ai_call_record",
        sa.Column(
            "organization_id",
            sa.Integer(),
            sa.ForeignKey("backfield_organization.id"),
            nullable=True,
        ),
    )
    op.add_column(
        "backfield_ai_call_record",
        sa.Column(
            "stylebook_review_run_id",
            sa.Text(),
            sa.ForeignKey("stylebook_review_run.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.add_column("backfield_ai_call_record", sa.Column("call_purpose", sa.Text(), nullable=True))
    op.create_index(
        "ix_backfield_ai_call_record_organization_id",
        "backfield_ai_call_record",
        ["organization_id"],
    )
    op.create_index(
        "ix_backfield_ai_call_record_review_run",
        "backfield_ai_call_record",
        ["stylebook_review_run_id", "created_at"],
        postgresql_where=sa.text("stylebook_review_run_id IS NOT NULL"),
    )
    # NOT VALID skips scanning existing rows (all have a project); new rows are still checked.
    op.execute(
        "ALTER TABLE backfield_ai_call_record ADD CONSTRAINT ck_backfield_ai_call_record_owner "
        "CHECK (project_id IS NOT NULL OR stylebook_review_run_id IS NOT NULL) NOT VALID"
    )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE backfield_ai_call_record DROP CONSTRAINT IF EXISTS "
        "ck_backfield_ai_call_record_owner"
    )
    op.drop_index("ix_backfield_ai_call_record_review_run", table_name="backfield_ai_call_record")
    op.drop_index(
        "ix_backfield_ai_call_record_organization_id", table_name="backfield_ai_call_record"
    )
    op.drop_column("backfield_ai_call_record", "call_purpose")
    op.drop_column("backfield_ai_call_record", "stylebook_review_run_id")
    op.drop_column("backfield_ai_call_record", "organization_id")
    # Review-run calls have no project and cannot satisfy the restored NOT NULL.
    op.execute("DELETE FROM backfield_ai_call_record WHERE project_id IS NULL")
    op.alter_column(
        "backfield_ai_call_record", "project_id", existing_type=sa.Integer(), nullable=False
    )

    op.drop_column("stylebook_cleanup_check_result", "recommendation_json")
    op.drop_index(
        "ix_stylebook_cleanup_check_run_review_run_id", table_name="stylebook_cleanup_check_run"
    )
    op.drop_column("stylebook_cleanup_check_run", "review_run_id")
    op.drop_table("stylebook_review_verdict")
    op.drop_table("stylebook_review_run")
    # The dropped AI review tables are not recreated; their data is superseded, and the
    # models that used them no longer exist.
