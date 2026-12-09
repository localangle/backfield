"""Identity and tenancy tables (``backfield_*``).

Organizations, workspaces, users, projects, memberships, credentials, and secrets.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    func,
)
from sqlmodel import Field, SQLModel


class BackfieldOrganization(SQLModel, table=True):
    __tablename__ = "backfield_organization"

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(sa_column=Column(Text, nullable=False))
    slug: str = Field(sa_column=Column(Text, unique=True, nullable=False, index=True))
    #: Soft org preferences (JSON text), e.g. map_default_viewport.
    settings_json: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )
    updated_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )


class BackfieldWorkspace(SQLModel, table=True):
    """Optional grouping under an organization (domain-neutral)."""

    __tablename__ = "backfield_workspace"
    __table_args__ = (
        UniqueConstraint("organization_id", "slug", name="uq_backfield_workspace_org_slug"),
        UniqueConstraint("organization_id", "id", name="uq_backfield_workspace_org_id"),
        ForeignKeyConstraint(
            ["organization_id", "stylebook_id"],
            ["stylebook.organization_id", "stylebook.id"],
            ondelete="RESTRICT",
            name="fk_backfield_workspace_org_stylebook",
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    organization_id: int = Field(
        foreign_key="backfield_organization.id", ondelete="CASCADE", index=True
    )
    stylebook_id: int = Field(foreign_key="stylebook.id", ondelete="RESTRICT", index=True)
    name: str = Field(sa_column=Column(Text, nullable=False))
    slug: str = Field(sa_column=Column(Text, nullable=False, index=True))
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )
    updated_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )


class BackfieldUser(SQLModel, table=True):
    __tablename__ = "backfield_user"

    id: int | None = Field(default=None, primary_key=True)
    email: str = Field(sa_column=Column(Text, unique=True, nullable=False, index=True))
    password_hash: str = Field(sa_column=Column(Text, nullable=False))
    must_change_password: bool = Field(
        default=False,
        sa_column=Column(Boolean, nullable=False, server_default="false"),
    )
    display_name: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    disabled_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True)))
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )
    updated_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )


class BackfieldOrganizationMembership(SQLModel, table=True):
    __tablename__ = "backfield_organization_membership"
    __table_args__ = (
        UniqueConstraint("user_id", "organization_id", name="uq_backfield_org_member_user_org"),
    )

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="backfield_user.id", ondelete="CASCADE", index=True)
    organization_id: int = Field(
        foreign_key="backfield_organization.id", ondelete="CASCADE", index=True
    )
    role: str = Field(
        sa_column=Column(Text, nullable=False),
        description="e.g. org_admin, member",
    )
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )


class BackfieldProject(SQLModel, table=True):
    """Canonical project for Agate, Stylebook vault, and future Core import APIs."""

    __tablename__ = "backfield_project"
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "slug",
            name="uq_backfield_project_org_slug",
        ),
        ForeignKeyConstraint(
            ["organization_id", "workspace_id"],
            ["backfield_workspace.organization_id", "backfield_workspace.id"],
            ondelete="RESTRICT",
            name="fk_backfield_project_org_workspace",
        ),
        ForeignKeyConstraint(
            ["organization_id", "stylebook_id"],
            ["stylebook.organization_id", "stylebook.id"],
            ondelete="RESTRICT",
            name="fk_backfield_project_org_stylebook",
        ),
        Index("ix_backfield_project_org_stylebook", "organization_id", "stylebook_id"),
        Index("ix_backfield_project_org_workspace", "organization_id", "workspace_id"),
    )

    id: int | None = Field(default=None, primary_key=True)
    organization_id: int = Field(
        foreign_key="backfield_organization.id", ondelete="RESTRICT", index=True
    )
    workspace_id: int = Field(
        foreign_key="backfield_workspace.id",
        ondelete="RESTRICT",
        index=True,
    )
    stylebook_id: int = Field(
        foreign_key="stylebook.id",
        ondelete="RESTRICT",
        index=True,
    )
    name: str = Field(sa_column=Column(Text, nullable=False))
    slug: str = Field(sa_column=Column(Text, nullable=False, index=True))
    settings_json: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )
    updated_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )


class BackfieldPublicIdempotencyRecord(SQLModel, table=True):
    """Short-lived public API request identity without retaining request payloads."""

    __tablename__ = "backfield_public_idempotency_record"
    __table_args__ = (
        UniqueConstraint(
            "project_id",
            "operation",
            "idempotency_key",
            name="uq_backfield_public_idempotency_scope",
        ),
        Index("ix_backfield_public_idempotency_expires", "expires_at"),
        Index("ix_backfield_public_idempotency_run", "run_id"),
        Index(
            "ix_backfield_public_idempotency_enqueue_state",
            "enqueue_state",
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    project_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("backfield_project.id", ondelete="CASCADE"),
            nullable=False,
        )
    )
    operation: str = Field(sa_column=Column(Text, nullable=False))
    idempotency_key: str = Field(sa_column=Column(Text, nullable=False))
    request_hash: str = Field(sa_column=Column(Text, nullable=False))
    run_id: str | None = Field(
        default=None,
        sa_column=Column(
            Text,
            ForeignKey("agate_run.id", ondelete="CASCADE"),
            nullable=True,
        ),
    )
    enqueue_task_name: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    enqueue_args_json: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    enqueue_state: str = Field(
        default="pending",
        sa_column=Column(Text, nullable=False, server_default="pending"),
    )
    enqueue_claimed_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=True),
    )
    enqueued_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=True),
    )
    enqueue_attempt_count: int = Field(
        default=0,
        sa_column=Column(Integer, nullable=False, server_default="0"),
    )
    enqueue_last_error: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )
    expires_at: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False))


class BackfieldProjectMembership(SQLModel, table=True):
    __tablename__ = "backfield_project_membership"
    __table_args__ = (
        UniqueConstraint("user_id", "project_id", name="uq_backfield_project_member_user_proj"),
    )

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="backfield_user.id", ondelete="CASCADE", index=True)
    project_id: int = Field(foreign_key="backfield_project.id", ondelete="CASCADE", index=True)
    role: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )


class BackfieldWorkspaceMembership(SQLModel, table=True):
    """User access to a workspace (implies all projects in that workspace for members)."""

    __tablename__ = "backfield_workspace_membership"
    __table_args__ = (
        UniqueConstraint("user_id", "workspace_id", name="uq_backfield_ws_member_user_ws"),
    )

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="backfield_user.id", ondelete="CASCADE", index=True)
    workspace_id: int = Field(foreign_key="backfield_workspace.id", ondelete="CASCADE", index=True)
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )


class BackfieldApiCredential(SQLModel, table=True):
    __tablename__ = "backfield_api_credential"
    __table_args__ = (
        UniqueConstraint("key_prefix", name="uq_backfield_api_cred_prefix"),
        UniqueConstraint("key_prefix", name="uq_backfield_api_cred_prefix"),
    )

    id: int | None = Field(default=None, primary_key=True)
    project_id: int = Field(foreign_key="backfield_project.id", ondelete="CASCADE", index=True)
    user_id: int | None = Field(
        default=None, foreign_key="backfield_user.id", ondelete="SET NULL", index=True
    )
    credential_type: str = Field(
        sa_column=Column(Text, nullable=False),
        description="user or service",
    )
    key_prefix: str = Field(sa_column=Column(Text, nullable=False))
    key_hash: str = Field(sa_column=Column(Text, nullable=False))
    label: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    scopes: str = Field(
        sa_column=Column(Text, nullable=False, server_default="read"),
        description="Space-separated scopes, e.g. 'read runs:trigger'",
    )
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )
    revoked_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True)))
    last_used_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True)))


class BackfieldProjectSecret(SQLModel, table=True):
    __tablename__ = "backfield_project_secret"
    __table_args__ = (
        UniqueConstraint("project_id", "key", name="uq_backfield_secret_project_key"),
    )

    id: int | None = Field(default=None, primary_key=True)
    project_id: int = Field(foreign_key="backfield_project.id", ondelete="CASCADE", index=True)
    key: str = Field(sa_column=Column(Text, nullable=False))
    value_encrypted: str = Field(sa_column=Column(Text, nullable=False))
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )
    updated_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )


class BackfieldOrganizationIntegrationSecret(SQLModel, table=True):
    """Organization-scoped encrypted integration secret (AI provider keys first)."""

    __tablename__ = "backfield_organization_integration_secret"
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "integration_key",
            name="uq_backfield_org_integration_secret_org_key",
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    organization_id: int = Field(foreign_key="backfield_organization.id", index=True)
    integration_key: str = Field(sa_column=Column(Text, nullable=False))
    credential_display_name: str | None = Field(
        default=None,
        sa_column=Column(Text, nullable=True),
    )
    api_base: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    value_encrypted: str = Field(sa_column=Column(Text, nullable=False))
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )
    updated_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    )
