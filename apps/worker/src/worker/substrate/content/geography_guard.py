"""Refuse to let a destructive re-persist replace an article's geography with nothing.

``replace_article_geography_on_persist`` deletes first and writes second:
``replace_machine_geography_for_article`` soft-deletes every mention for the
article and disposes the orphaned ``substrate_location`` rows BEFORE the fresh
persist runs. When the fresh persist has no geometry to write -- because the
geocoder was down -- the article is left with less than it started with, and
the transaction commits that.

That is what happened on 2026-12-04. Articles with geometry fell from 99 to 37
and 733 of 821 mentions ended with no geometry at all. The run reported
success.

This guard is a POST-condition, not a prediction. It counts the article's
geometry before the delete, counts it again after the whole persist, and raises
if it dropped materially. Because the replace and the fresh write share one
session and one commit (``worker.nodes.db_output.run_db_output``), raising here
rolls the delete back with it. Predicting from the incoming payload instead
would mean teaching this module every shape that payload can take, and being
wrong about any of them loses data silently.

Known limit: a persist that asks a model to match a place commits before it
waits for the answer. From then on, raising fails the run and does not bring the
old geography back.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Collection
from dataclasses import dataclass

from backfield_db import SubstrateLocation, SubstrateLocationMention
from backfield_entities.geo.area_disposition import shapeless_by_decision
from backfield_entities.geo.place_shape import has_shape
from sqlalchemy import and_, func, not_, or_
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

#: Fraction of its geometry an article must keep across a destructive replace.
#: 0.5 blocks the catastrophic shape (most or all of it gone) while leaving room
#: for a legitimate re-extraction that finds somewhat fewer places.
DEFAULT_RETAIN_RATIO = 0.5

_RETAIN_RATIO_ENV = "BACKFIELD_GEOGRAPHY_REPLACE_MIN_RETAIN_RATIO"
_FORCE_ENV = "BACKFIELD_ALLOW_GEOGRAPHY_REPLACE_LOSS"


class DestructiveGeographyReplaceBlocked(RuntimeError):
    """Raised to roll back a replace-persist that would have lost geometry."""


@dataclass(frozen=True)
class GeographyRetention:
    article_id: int
    before: int
    after: int
    retain_ratio: float

    @property
    def lost(self) -> int:
        return max(0, self.before - self.after)


def retain_ratio() -> float:
    raw = os.environ.get(_RETAIN_RATIO_ENV)
    if raw is None or not raw.strip():
        return DEFAULT_RETAIN_RATIO
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return DEFAULT_RETAIN_RATIO
    # Outside [0, 1] the number cannot mean "a fraction kept".
    if value < 0 or value > 1:
        return DEFAULT_RETAIN_RATIO
    return value


def loss_is_forced() -> bool:
    """True when an operator has explicitly allowed a replace to lose geometry."""
    raw = (os.environ.get(_FORCE_ENV) or "").strip().lower()
    return raw in ("1", "true", "yes", "on")


def count_article_mentions(session: Session, *, article_id: int) -> int:
    """Live location mentions for this article, with or without geometry."""
    if article_id <= 0:
        return 0
    return int(
        session.scalar(
            select(func.count())
            .select_from(SubstrateLocationMention)
            .where(
                SubstrateLocationMention.article_id == int(article_id),
                SubstrateLocationMention.deleted == False,  # noqa: E712
            )
        )
        or 0
    )


def count_article_geometry(session: Session, *, article_id: int) -> int:
    """Live mentions of this article whose location has a shape, its own or a linked outline.

    Mentions are counted, not locations: an article that loses one of two
    mentions of the same place has lost half its geography even though the
    ``substrate_location`` row survives for the other article that cites it.
    """
    if article_id <= 0:
        return 0
    return int(
        session.scalar(
            select(func.count())
            .select_from(SubstrateLocationMention)
            .join(
                SubstrateLocation,
                SubstrateLocation.id == SubstrateLocationMention.location_id,
            )
            .where(
                SubstrateLocationMention.article_id == int(article_id),
                SubstrateLocationMention.deleted == False,  # noqa: E712
                has_shape(SubstrateLocation),
            )
        )
        or 0
    )


def count_article_shapeless_by_decision(
    session: Session, *, article_id: int, saved_with_shape: frozenset[int] = frozenset()
) -> int:
    """Live mentions of areas that have no geometry because no stored boundary exists.

    The geocode agent stores no box for an area. When an older article is processed again, its
    boxes go away on purpose, and that is not a failed geocoder. The places in
    ``saved_with_shape`` that have no shape now are counted too.
    """
    if article_id <= 0:
        return 0
    return int(
        session.scalar(
            select(func.count())
            .select_from(SubstrateLocationMention)
            .join(
                SubstrateLocation,
                SubstrateLocation.id == SubstrateLocationMention.location_id,
            )
            .where(
                SubstrateLocationMention.article_id == int(article_id),
                SubstrateLocationMention.deleted == False,  # noqa: E712
                or_(
                    shapeless_by_decision(),
                    and_(
                        col(SubstrateLocation.id).in_(saved_with_shape),
                        not_(has_shape(SubstrateLocation)),
                    ),
                ),
            )
        )
        or 0
    )


def locations_with_shape(session: Session, location_ids: Collection[int]) -> frozenset[int]:
    """The places among these that have a shape now, their own or a linked outline."""
    if not location_ids:
        return frozenset()
    rows = session.exec(
        select(SubstrateLocation.id).where(
            col(SubstrateLocation.id).in_(location_ids), has_shape(SubstrateLocation)
        )
    )
    return frozenset(int(row) for row in rows if row is not None)


def assert_geography_retained(
    session: Session,
    *,
    article_id: int,
    before: int,
    saved_with_shape: frozenset[int] = frozenset(),
) -> GeographyRetention:
    """Re-count after the persist and raise if too much geometry went missing.

    ``before`` must have been taken before the destructive delete ran. ``saved_with_shape`` are the
    places that this persist saved with a shape. One of them can have none now, because the persist
    committed while it waited for a model, and a load of boundaries then removed the outline. The
    geocoder did not fail, so it is not a loss.
    """
    ratio = retain_ratio()
    after = count_article_geometry(session, article_id=article_id)
    retention = GeographyRetention(
        article_id=int(article_id), before=int(before), after=after, retain_ratio=ratio
    )
    if before <= 0:
        # Nothing to lose. An article with no geometry is the normal first-ingest
        # case and must not be blocked.
        return retention
    if after >= before * ratio:
        return retention
    decided = count_article_shapeless_by_decision(
        session, article_id=article_id, saved_with_shape=saved_with_shape
    )
    if after + decided >= before * ratio:
        return retention
    if count_article_mentions(session, article_id=article_id) == 0:
        # The replacement carried no places at all, so this is a deliberate
        # clear -- an editor emptying an article's geography, which the
        # ``replace`` policy exists to allow.
        #
        # The 2026-12-04 shape is the opposite and is still blocked above:
        # places WERE produced (821 mentions across the run) and 733 of them
        # had no geometry behind them. Places present with geometry missing is
        # a failed dependency; no places at all is a decision.
        #
        # Known limit: if the place extractor also produced nothing, this
        # allows the clear. That is an extraction failure rather than a
        # geocoder one, and the run-status gate covers the geocoder side.
        return retention
    if loss_is_forced():
        logger.warning(
            "Destructive geography replace lost geometry for article_id=%s "
            "(%s -> %s) and was allowed by %s",
            article_id,
            before,
            after,
            _FORCE_ENV,
        )
        return retention
    raise DestructiveGeographyReplaceBlocked(
        f"Refusing to commit a replace-persist that drops article {article_id} "
        f"from {before} geometry-bearing mention(s) to {after} "
        f"(keeps {after / before:.0%}, floor is {ratio:.0%}). "
        f"This usually means the geocoder failed for this run. "
        f"Set {_FORCE_ENV}=1 to persist the loss deliberately."
    )


__all__ = [
    "DEFAULT_RETAIN_RATIO",
    "DestructiveGeographyReplaceBlocked",
    "GeographyRetention",
    "assert_geography_retained",
    "count_article_geometry",
    "count_article_mentions",
    "count_article_shapeless_by_decision",
    "locations_with_shape",
    "loss_is_forced",
    "retain_ratio",
]
