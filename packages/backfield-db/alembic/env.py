"""Alembic environment."""

from __future__ import annotations

import os
from logging.config import fileConfig

from alembic import context
from backfield_db.agate_models import (  # noqa: F401
    AgateGraph,
    AgateRun,
    AgateTemplate,
)
from backfield_db.ai_models import (  # noqa: F401
    BackfieldAiCallRecord,
    BackfieldAiDefaultModelRole,
    BackfieldAiModelConfig,
    BackfieldAiProjectModelOverride,
)
from backfield_db.article_embedding_models import SubstrateArticleEmbedding  # noqa: F401
from backfield_db.article_meta_models import SubstrateArticleMeta  # noqa: F401
from backfield_db.custom_record_models import SubstrateCustomRecord  # noqa: F401
from backfield_db.image_embedding_models import SubstrateImageEmbedding  # noqa: F401
from backfield_db.semantic_document_models import (  # noqa: F401
    SubstrateLocationSemanticDocument,
    SubstratePersonSemanticDocument,
)
from backfield_db.stylebook_models import (  # noqa: F401
    Stylebook,
    StylebookBundleJob,
    StylebookCleanupCheckResult,
    StylebookCleanupCheckRun,
    StylebookCleanupDismissal,
    StylebookConnection,
    StylebookLocationAlias,
    StylebookLocationCanonical,
    StylebookLocationMeta,
    StylebookMembership,
    StylebookPersonAlias,
    StylebookPersonCanonical,
    StylebookPersonMeta,
    StylebookReviewRun,
    StylebookReviewVerdict,
)
from backfield_db.substrate_models import (  # noqa: F401
    SubstrateArticle,
    SubstrateImage,
    SubstrateLocation,
    SubstrateLocationCache,
    SubstrateLocationMention,
    SubstrateLocationMentionOccurrence,
    SubstratePerson,
    SubstratePersonMention,
    SubstratePersonMentionOccurrence,
)
from backfield_db.tenancy_models import (  # noqa: F401
    BackfieldApiCredential,
    BackfieldOrganization,
    BackfieldOrganizationIntegrationSecret,
    BackfieldOrganizationMembership,
    BackfieldProject,
    BackfieldProjectMembership,
    BackfieldProjectSecret,
    BackfieldUser,
    BackfieldWorkspace,
    BackfieldWorkspaceMembership,
)
from sqlalchemy import Column, Index, String, engine_from_config, pool
from sqlmodel import SQLModel

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = SQLModel.metadata

# Tables owned by the PostGIS extension, not by Backfield migrations.
POSTGIS_TABLES = frozenset({"spatial_ref_sys"})


def _is_migration_owned_index(index: Index) -> bool:
    """Partial, non-btree, and expression indexes are defined only in migrations."""
    options = index.dialect_options["postgresql"]
    if options.get("where") is not None:
        return True
    if (options.get("using") or "btree") != "btree":
        return True
    return any(not isinstance(expression, Column) for expression in index.expressions)


def include_object(object_, name, type_, reflected, compare_to) -> bool:
    """Skip database objects the models intentionally do not describe."""
    if not reflected or compare_to is not None:
        return True
    if type_ == "table":
        return name not in POSTGIS_TABLES
    if type_ == "index":
        return not _is_migration_owned_index(object_)
    return True


def compare_type(context, inspected_column, metadata_column, inspected_type, metadata_type):
    """Treat unbounded TEXT and VARCHAR as the same type; otherwise use Alembic's comparison."""
    # SQLModel's AutoString wraps String rather than subclassing it.
    metadata_impl = getattr(metadata_type, "impl", metadata_type)
    if (
        isinstance(inspected_type, String)
        and isinstance(metadata_impl, String)
        and inspected_type.length is None
        and metadata_impl.length is None
    ):
        return False
    return None


COMPARE_OPTIONS = {"include_object": include_object, "compare_type": compare_type}


def get_url() -> str:
    return os.environ.get(
        "BACKFIELD_DATABASE_URL_DIRECT",
        os.environ.get(
            "BACKFIELD_DATABASE_URL",
            "postgresql+psycopg://postgres:postgres@localhost:5433/backfield",
        ),
    )


def run_migrations_offline() -> None:
    context.configure(
        url=get_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        **COMPARE_OPTIONS,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    configuration = config.get_section(config.config_ini_section) or {}
    configuration["sqlalchemy.url"] = get_url()
    connectable = engine_from_config(
        configuration,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(
            connection=connection, target_metadata=target_metadata, **COMPARE_OPTIONS
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
