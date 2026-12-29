"""SQL shared by the searches by point and radius, and by box.

A place is near when its shape is near. A linked place has its shape in the boundary store, and
any other place has it on its own row, so ``near_place_ctes`` searches the two tables apart. One
search over ``COALESCE`` of the two shapes could not use a spatial index. It would also measure an
outline again for each place that is linked to it, and the outline of a state has tens of thousands
of points.

A radius search asks what is near a point. The distance from a point to a state that contains it
is zero, so a distance test would return every story about Maryland for a small circle anywhere
in Maryland. A location that is linked to a unit of government (a state, a county, or a city)
therefore matches only when the whole unit is inside the circle. Every other location matches by
distance.

The stored unit type decides, and never the size of the shape: a town of half a square mile
follows the same rule as a state. ``backfield_unit_type.is_administrative`` holds the answer. A
Census designated place and a neighborhood are not units of government, so they match by
distance. So does a location with no link, such as a box from before places were linked, because
nothing says what the box stands for.
"""

from __future__ import annotations

#: The circle as a polygon, for ``ST_CoveredBy``, which can never be true against a point.
#:
#: ``ST_Buffer`` on a geography returns an inscribed polygon, so its edges sit slightly inside
#: the radius asked for. Measured on PostGIS 3.6 at a 2-mile radius: 15.00 m inside at the middle
#: of each edge at the default 32 sides, and 0.47 m at quad_segs=32 (128 sides). At 64 the edge
#: lands 0.26 m OUTSIDE the true circle, because the round trip of the geography buffer sets the
#: floor and not the number of segments. An overshoot would make containment too generous, so 32
#: is the best choice.
#:
#: The result is a geometry, so containment compares straight lines in degrees. On the 2026
#: Maryland files that gives the same answer as geography for every unit and is about 200 times
#: faster. At a 200-mile radius the two edges differ by about 4 m, and the polygon is already
#: 97 m inside the circle there, so containment stays strict. A circle that crosses the 180th
#: meridian is not a valid shape in degrees, so containment is not reliable there.
#:
#: Above 4,800 km (about 3,000 miles) the area is the whole world, so distance alone decides.
#: ``ST_Buffer`` loses shape at that size: it leaves out Maryland at 6,000 miles from Baltimore,
#: and raises an error at 12,000 miles.
SEARCH_CIRCLE_SQL = """CASE
                WHEN CAST(:radius_meters AS double precision) > 4800000
                    THEN ST_MakeEnvelope(-180, -90, 180, 90, 4326)
                ELSE ST_Buffer(
                    ST_SetSRID(ST_MakePoint(:center_lng, :center_lat), 4326)::geography,
                    :radius_meters,
                    32
                )::geometry
            END"""


def near_place_ctes(
    table: str,
    alias: str,
    *,
    where: str,
    distance_sql: str,
    units_must_fit: bool,
    measure: bool = False,
    contain: bool = True,
    where_first: bool = False,
) -> str:
    """Two CTEs that find the rows of ``table`` near ``search_area``. Read ``near_place``.

    ``near_place`` has one row for each place within ``distance_sql`` meters of the area:

    - ``id``
    - ``by_distance``: false for a unit of government when ``units_must_fit`` is true. It then
      matches only when it is contained.
    - ``is_contained``: the area covers the whole shape. Always false without ``contain``, for a
      search that does not use it.
    - ``meters`` from the area, only with ``measure``.

    The query must define ``search_area`` first, with one row: ``geom`` (geography) for the
    distance, and ``area`` (geometry) for containment. ``where`` filters the places by columns
    of ``alias``. No argument may hold input from a request; bind that input.
    With ``where_first``, the places that ``where`` keeps are read before the area is compared. Use
    it when ``where`` can keep a few places of a project, because the area can hold all of them.

    The link decides which shape is read. A copy of the outline on a linked row is ignored.
    """

    def columns(shape: str) -> str:
        meters = f", ST_Distance({shape}::geography, sa.geom) AS meters" if measure else ""
        is_contained = f"ST_CoveredBy({shape}, sa.area)" if contain else "false"
        return f"{is_contained} AS is_contained{meters}"

    by_distance = "NOT ut.is_administrative" if units_must_fit else "true"
    # The distance to a large outline costs more than the containment test, and a unit that is not
    # contained cannot match. The article search does not measure, and reads ``is_contained``.
    fits = "AND (NOT ut.is_administrative OR ST_CoveredBy(bd.geometry, sa.area))"
    only_matches = fits if units_must_fit and measure else ""
    own_shapes = f"{table} {alias}"
    own_filter = f"{where} AND {alias}.boundary_id IS NULL AND {alias}.geometry IS NOT NULL"
    if where_first:
        # ``OFFSET 0`` keeps this a query of its own. PostgreSQL expects a few places in any area,
        # so it would otherwise start with the area.
        own_shapes = (
            f"(SELECT {alias}.id, {alias}.geometry FROM {own_shapes} "
            f"WHERE {own_filter} OFFSET 0) {alias}"
        )
        own_filter = "true"
    # ``IS TRUE`` keeps the list of wanted boundaries a filter, which PostgreSQL applies before the
    # distance, because it costs less. As a join, it came after the distance to each outline in
    # the area, also when ``where`` keeps no linked place.
    return f"""
        near_boundary AS MATERIALIZED (
            SELECT bd.id, {by_distance} AS by_distance, {columns("bd.geometry")}
            FROM backfield_boundary bd
            INNER JOIN backfield_unit_type ut ON ut.key = bd.unit_type
            CROSS JOIN search_area sa
            WHERE (bd.id IN (
                    SELECT {alias}.boundary_id FROM {table} {alias}
                    WHERE {where} AND {alias}.boundary_id IS NOT NULL
                  )) IS TRUE
              AND ST_DWithin(bd.geometry::geography, sa.geom, {distance_sql})
              {only_matches}
        ),
        near_place AS MATERIALIZED (
            SELECT {alias}.id, true AS by_distance, {columns(f"{alias}.geometry")}
            FROM {own_shapes}
            CROSS JOIN search_area sa
            WHERE {own_filter}
              AND ST_DWithin({alias}.geometry::geography, sa.geom, {distance_sql})
            UNION ALL
            SELECT {alias}.id, nb.by_distance, nb.is_contained{", nb.meters" if measure else ""}
            FROM near_boundary nb
            INNER JOIN {table} {alias} ON {alias}.boundary_id = nb.id
            WHERE {where}
        )
    """
