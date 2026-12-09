"""Align the schema with the ORM models.

Creates six lookup indexes the models declare but no migration created, drops the duplicate
unique constraints on organization slug and user email (the ``ix_*`` unique indexes remain),
makes ``backfield_project.workspace_id`` RESTRICT on delete (the column is NOT NULL, so
SET NULL could never apply), and makes ``backfield_ai_call_record.model_config_id`` SET NULL on
delete so call history outlives a deleted model configuration.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "088_model_schema_alignment"
down_revision: str | None = "087_stylebook_review_run"
branch_labels: Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_MISSING_INDEXES: tuple[tuple[str, str, str], ...] = (
    ("ix_backfield_project_slug", "backfield_project", "slug"),
    ("ix_stylebook_bundle_job_organization_id", "stylebook_bundle_job", "organization_id"),
    (
        "ix_stylebook_location_alias_location_canonical_id",
        "stylebook_location_alias",
        "location_canonical_id",
    ),
    (
        "ix_stylebook_location_canonical_geometry_type",
        "stylebook_location_canonical",
        "geometry_type",
    ),
    ("ix_substrate_article_source_run_id", "substrate_article", "source_run_id"),
    (
        "ix_substrate_location_stylebook_location_canonical_id",
        "substrate_location",
        "stylebook_location_canonical_id",
    ),
)

_DUPLICATE_UNIQUE_CONSTRAINTS: tuple[tuple[str, str, str], ...] = (
    ("backfield_organization_slug_key", "backfield_organization", "slug"),
    ("backfield_user_email_key", "backfield_user", "email"),
)


def _recreate_call_record_model_config_fk(ondelete: str | None) -> None:
    op.drop_constraint(
        "backfield_ai_call_record_model_config_id_fkey",
        "backfield_ai_call_record",
        type_="foreignkey",
    )
    op.create_foreign_key(
        "backfield_ai_call_record_model_config_id_fkey",
        "backfield_ai_call_record",
        "backfield_ai_model_config",
        ["model_config_id"],
        ["id"],
        ondelete=ondelete,
    )


def _recreate_project_workspace_fk(ondelete: str) -> None:
    op.drop_constraint("fk_backfield_project_workspace", "backfield_project", type_="foreignkey")
    op.create_foreign_key(
        "fk_backfield_project_workspace",
        "backfield_project",
        "backfield_workspace",
        ["workspace_id"],
        ["id"],
        ondelete=ondelete,
    )


def upgrade() -> None:
    # Concurrent DDL keeps substrate and article writes available during release migration.
    with op.get_context().autocommit_block():
        for name, table, column in _MISSING_INDEXES:
            op.create_index(name, table, [column], postgresql_concurrently=True)
    for name, table, _column in _DUPLICATE_UNIQUE_CONSTRAINTS:
        # Not every older database has the implicit `<table>_<column>_key` constraint.
        op.execute(f'ALTER TABLE "{table}" DROP CONSTRAINT IF EXISTS "{name}"')
    _recreate_project_workspace_fk("RESTRICT")
    _recreate_call_record_model_config_fk("SET NULL")


def downgrade() -> None:
    _recreate_call_record_model_config_fk(None)
    _recreate_project_workspace_fk("SET NULL")
    for name, table, column in _DUPLICATE_UNIQUE_CONSTRAINTS:
        op.create_unique_constraint(name, table, [column])
    for name, table, _column in _MISSING_INDEXES:
        op.drop_index(name, table_name=table)
