"""Tests for tidying server split results into the planner's task shape."""

from app.helpers.geometry_utils import normalise_split_tasks

X0, Y0 = 85.300, 27.700


def _box(x: float, y: float, size: float) -> dict:
    """A square polygon geometry, with its corner at (x, y), in degrees."""
    ring = [[x, y], [x + size, y], [x + size, y + size], [x, y + size], [x, y]]
    return {"type": "Polygon", "coordinates": [ring]}


def _task(geometry: dict, **properties) -> dict:
    return {"type": "Feature", "geometry": geometry, "properties": properties}


def _building(x: float, y: float, size: float = 0.00005) -> dict:
    return {"type": "Feature", "geometry": _box(x, y, size), "properties": {}}


def _featcol(*tasks: dict) -> dict:
    return {"type": "FeatureCollection", "features": list(tasks)}


# Two neighbouring tasks, each about 100 m x 100 m, side by side.
LEFT = _box(X0, Y0, 0.001)
RIGHT = _box(X0 + 0.001, Y0, 0.001)


async def test_tasks_get_ids_and_feature_counts_only(db):
    """Each task has task_id and feature_count, and nothing from the splitter."""
    tasks = _featcol(_task(LEFT, building_count=99), _task(RIGHT, building_count=99))
    features = [
        _building(X0 + 0.0001, Y0 + 0.0001),
        _building(X0 + 0.0003, Y0 + 0.0003),
        _building(X0 + 0.0012, Y0 + 0.0001),
    ]

    result = await normalise_split_tasks(db, tasks, features)

    assert [t["properties"] for t in result] == [
        {"task_id": 1, "feature_count": 2},
        {"task_id": 2, "feature_count": 1},
    ]
    assert all(t["geometry"]["type"] == "Polygon" for t in result)


async def test_multipolygon_is_split_into_single_polygons(db):
    """A MultiPolygon task becomes one task per polygon, numbered in order."""
    # A gap keeps them apart: touching polygons would merge into one.
    apart = _box(X0 + 0.003, Y0, 0.001)
    multi = {
        "type": "MultiPolygon",
        "coordinates": [LEFT["coordinates"], apart["coordinates"]],
    }

    result = await normalise_split_tasks(db, _featcol(_task(multi)), [])

    assert [t["geometry"]["type"] for t in result] == ["Polygon", "Polygon"]
    assert [t["properties"]["task_id"] for t in result] == [1, 2]


async def test_slivers_under_one_square_metre_are_dropped(db):
    """Tiny leftover pieces are not tasks, and the numbering has no gaps."""
    sliver = _box(X0 + 0.01, Y0, 0.000001)
    tasks = _featcol(_task(LEFT), _task(sliver), _task(RIGHT))

    result = await normalise_split_tasks(db, tasks, [])

    assert [t["properties"]["task_id"] for t in result] == [1, 2]
    assert result[1]["geometry"]["coordinates"] == RIGHT["coordinates"]


async def test_building_on_a_border_is_counted_once(db):
    """A building across two tasks counts for the one holding its middle point."""
    border = X0 + 0.001
    straddling = _building(border - 0.00002, Y0 + 0.0003, size=0.00005)
    tasks = _featcol(_task(LEFT), _task(RIGHT))

    result = await normalise_split_tasks(db, tasks, [straddling])

    counts = [t["properties"]["feature_count"] for t in result]
    assert sorted(counts) == [0, 1]


async def test_drop_empty_removes_tasks_without_features_and_renumbers(db):
    """With drop_empty, tasks with no features go and the ids close the gap."""
    tasks = _featcol(_task(LEFT), _task(RIGHT))
    features = [_building(X0 + 0.0012, Y0 + 0.0001)]

    result = await normalise_split_tasks(db, tasks, features, drop_empty=True)

    assert [t["properties"] for t in result] == [{"task_id": 1, "feature_count": 1}]
    assert result[0]["geometry"]["coordinates"] == RIGHT["coordinates"]


async def test_features_without_geometry_are_ignored(db):
    """A feature with no geometry cannot be counted but must not break the split."""
    features = [
        {"type": "Feature", "geometry": None, "properties": {}},
        _building(X0 + 0.0001, Y0 + 0.0001),
    ]

    result = await normalise_split_tasks(db, _featcol(_task(LEFT)), features)

    assert result[0]["properties"]["feature_count"] == 1
