"""Read the outline of a linked place from the boundary store: cache link and search index.

``substrate_location_cache.boundary_id`` is the same nullable reference as on
``substrate_location`` and ``stylebook_location_canonical``. A row that has it holds no copy of the
outline. Existing rows get ``NULL`` and keep their shape: this revision removes no copy. The
operator removes the copies with ``backfield boundaries remove-copies`` after this migration and
before any service of the new version starts, with all services stopped and boundary loads paused.
``docs/operations/migrations.md`` has the full order.

Deleting a boundary clears the link and keeps the row.

The radius and box searches now look for the near outlines in ``backfield_boundary``. The new index
on ``geometry::geography`` serves them, like the ones on the two place tables. Without it each
search measures the distance to every linked outline.

The downgrade drops the index and the column. A row that had only the link then has no shape, and the next
lookup of the same place writes it again.

Banner fork revision. Fork revisions are namespaced ``banner_NNN_`` so they can never
collide with an upstream ``0NN_`` id; an upstream merge that forks the chain is
resolved with an ``alembic merge`` revision, never by re-pointing a ``down_revision``.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "banner_010_cache_boundary"
down_revision: str | None = "banner_009_location_boundary"
branch_labels: Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "substrate_location_cache"
_INDEX = "ix_backfield_boundary_geometry_geography_gist"


def upgrade() -> None:
    op.add_column(
        _TABLE,
        sa.Column(
            "boundary_id",
            sa.Integer(),
            sa.ForeignKey(
                "backfield_boundary.id",
                ondelete="SET NULL",
                name=f"{_TABLE}_boundary_id_fkey",
            ),
            nullable=True,
        ),
    )
    op.create_index(f"ix_{_TABLE}_boundary_id", _TABLE, ["boundary_id"])
    op.execute(f"CREATE INDEX {_INDEX} ON backfield_boundary USING gist ((geometry::geography))")


def downgrade() -> None:
    op.execute(f"DROP INDEX {_INDEX}")
    op.drop_index(f"ix_{_TABLE}_boundary_id", table_name=_TABLE)
    op.drop_column(_TABLE, "boundary_id")
