-- Tidy split results into the planner's shape (see normalise_split_tasks).
-- Params: tasks and features (JSON arrays), min_area (m²). No percent signs in
-- comments: the driver would fill them in too.
WITH feats AS (
    SELECT ST_PointOnSurface(
        ST_SetSRID(ST_GeomFromGeoJSON(f ->> 'geometry'), 4326)
    ) AS pt
    FROM jsonb_array_elements(%(features)s::jsonb) AS f
    WHERE jsonb_typeof(f -> 'geometry') = 'object'
),
pieces AS (
    SELECT e.n, d.path, d.geom
    FROM jsonb_array_elements(%(tasks)s::jsonb) WITH ORDINALITY AS e(t, n),
    LATERAL ST_Dump(ST_CollectionExtract(
        ST_MakeValid(ST_SetSRID(ST_GeomFromGeoJSON(e.t ->> 'geometry'), 4326)), 3
    )) AS d
    WHERE ST_Area(d.geom::geography) > %(min_area)s
)
SELECT
    ST_AsGeoJSON(p.geom, 7)::jsonb,
    (SELECT count(*) FROM feats WHERE ST_Contains(p.geom, feats.pt))::int
FROM pieces AS p
ORDER BY p.n, p.path
