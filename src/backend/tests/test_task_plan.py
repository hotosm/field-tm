"""Tests for the task plan API, planner serving, app catalogue and Type B flow."""

import json
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from litestar import status_codes as status
from psycopg.errors import InternalError_, QueryCanceled

from app.config import settings
from app.db.models import DbProject
from app.errors import ValidationError
from app.main import api as litestar_api
from app.projects import project_services, task_plan
from app.projects.mapping_apps import FieldMappingApp, recommend_apps
from app.projects.task_plan_routes import SPLIT_RATE_LIMIT_STORE
from app.projects.task_sync import (
    tasks_geometry_changed,
    tasks_geometry_hash,
)

# Inside the test project's outline.
SQUARE = [
    [
        [85.300, 27.713],
        [85.300, 27.712],
        [85.301, 27.712],
        [85.301, 27.713],
        [85.300, 27.713],
    ]
]


def _plan(*properties: dict) -> dict:
    return {
        "type": "FeatureCollection",
        "task_plan_version": 1,
        "algorithm": "DIVIDE_BY_SQUARE",
        "params": {"cell_size": 100},
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "Polygon", "coordinates": SQUARE},
                "properties": props,
            }
            for props in properties
        ],
    }


async def _set_project(db, project_id: int, **columns) -> None:
    assignments = ", ".join(f"{key} = %({key})s" for key in columns)
    async with db.cursor() as cur:
        await cur.execute(
            f"UPDATE projects SET {assignments} WHERE id = %(id)s",  # noqa: S608
            {**columns, "id": project_id},
        )
    await db.commit()


# --- clean_task_plan -------------------------------------------------------


def test_clean_task_plan_keeps_known_properties_and_stamps_ids():
    """Known properties are cleaned, unknown ones dropped, ids stamped."""
    cleaned = task_plan.clean_task_plan(
        _plan(
            {
                "task_id": 2,
                "assigned_group": "team-a",
                "comment": " Start Monday​ ",
                "colour": "#ABC",
                "building_count": 12,
                "slope_deg": 12.5,
                "hilly": True,
            },
            {"comment": "", "slope_deg": "steep", "hilly": "yes"},
        )
    )

    first, second = (f["properties"] for f in cleaned["features"])
    assert first == {
        "task_id": 2,
        "assigned_group": "team-a",
        "comment": "Start Monday",
        "colour": "#aabbcc",
        "slope_deg": 12.5,
        "hilly": True,
    }
    assert second == {"task_id": 1}
    assert cleaned["task_plan_version"] == 1
    assert cleaned["algorithm"] == "DIVIDE_BY_SQUARE"


@pytest.mark.parametrize(
    ("plan", "message"),
    [
        ([], "FeatureCollection"),
        ({"type": "FeatureCollection", "features": []}, "no tasks"),
        (_plan({"assigned_group": "team a"}), "Team names"),
        (_plan({"assigned_group": "x" * 101}), "100 characters"),
        (_plan({"comment": "x" * 501}), "500 characters"),
        (_plan({"colour": "red"}), "hex"),
    ],
)
def test_clean_task_plan_rejects_invalid_plans(plan, message):
    """Invalid plans raise a user-facing validation error."""
    with pytest.raises(ValidationError, match=message):
        task_plan.clean_task_plan(plan)


@pytest.mark.parametrize(
    "geometry",
    [
        {"type": "Point", "coordinates": [85.3, 27.7]},
        {"type": "Polygon", "coordinates": [[[500, 27.7], [85.3, 27.7]]]},
        {"type": "MultiLineString", "coordinates": [[[85.3, 27.7]]]},
        None,
    ],
)
def test_clean_task_plan_rejects_non_polygons(geometry):
    """Each task must be a WGS84 polygon."""
    plan = _plan({})
    plan["features"][0]["geometry"] = geometry
    with pytest.raises(ValidationError, match="Task 1 must be a Polygon"):
        task_plan.clean_task_plan(plan)


@pytest.mark.parametrize(
    "geometry",
    [
        {"type": "LineString", "coordinates": [[85.30, 27.70], [85.31, 27.70]]},
        {"type": "MultiLineString", "coordinates": [[[85.30, 27.70], [85.31, 27.70]]]},
    ],
)
def test_clean_task_plan_accepts_route_tasks(geometry):
    """Lines are route tasks, e.g. for street-level imagery."""
    plan = _plan({"task_id": 1})
    plan["features"][0]["geometry"] = geometry
    assert task_plan.clean_task_plan(plan)["features"][0]["geometry"] == geometry


def test_clean_task_plan_limits_task_count(monkeypatch):
    """Very large plans are rejected."""
    monkeypatch.setattr(task_plan, "MAX_TASKS", 1)
    with pytest.raises(ValidationError, match="at most 1 tasks"):
        task_plan.clean_task_plan(_plan({}, {}))


# --- API -------------------------------------------------------------------


async def test_planner_urls_for_manager(client, db, project):
    """Managers get the area, data extract and current plan."""
    await _set_project(
        db,
        project.id,
        data_extract_geojson=json.dumps(_plan({})),
        task_areas_geojson=json.dumps(_plan({"task_id": 1})),
    )
    base = f"/api/v1/projects/{project.id}"

    aoi = await client.get(f"{base}/aoi")
    extract = await client.get(f"{base}/data-extract")
    plan = await client.get(f"{base}/task-plan")

    assert aoi.json()["type"] == "Polygon"
    assert len(extract.json()["features"]) == 1
    assert plan.json()["features"][0]["properties"]["task_id"] == 1


async def test_planner_urls_for_guest(client, db, project, login_as):
    """Anyone may view a public project's tasks, but not its data extract."""
    await _set_project(db, project.id, data_extract_geojson=json.dumps(_plan({})))
    await login_as(None)
    base = f"/api/v1/projects/{project.id}"

    assert (await client.get(f"{base}/aoi")).status_code == status.HTTP_200_OK
    plan = await client.get(f"{base}/task-plan")
    assert plan.json() == {"type": "FeatureCollection", "features": []}
    extract = await client.get(f"{base}/data-extract")
    assert extract.status_code == status.HTTP_401_UNAUTHORIZED


async def test_planner_urls_private_project_needs_role(client, db, project, login_as):
    """Private projects need login (401) and a project role (403)."""
    await _set_project(db, project.id, visibility="PRIVATE")
    url = f"/api/v1/projects/{project.id}/task-plan"

    await login_as(None)
    assert (await client.get(url)).status_code == status.HTTP_401_UNAUTHORIZED
    await login_as("stranger")
    assert (await client.get(url)).status_code == status.HTTP_403_FORBIDDEN


async def test_planner_api_missing_project_is_404(client):
    """Unknown projects are 404 (admin user)."""
    assert (
        await client.get("/api/v1/projects/999999/task-plan")
    ).status_code == status.HTTP_404_NOT_FOUND
    response = await client.put("/api/v1/projects/999999/task-plan", json=_plan({}))
    assert response.status_code == status.HTTP_404_NOT_FOUND


@pytest.mark.parametrize("project_status", ["DRAFT", "PUBLISHED"])
async def test_put_task_plan_saves_and_stamps_ids(client, db, project, project_status):
    """A valid plan is saved for draft and published projects."""
    await _set_project(db, project.id, status=project_status)

    response = await client.put(
        f"/api/v1/projects/{project.id}/task-plan",
        json=_plan({"assigned_group": "team-a"}, {"task_id": 7}),
    )

    assert response.status_code == status.HTTP_200_OK
    assert response.json() == {"task_count": 2}
    saved = await DbProject.one(db, project.id)
    assert [
        f["properties"]["task_id"] for f in saved.task_areas_geojson["features"]
    ] == [
        1,
        7,
    ]
    assert saved.task_areas_geojson["features"][0]["properties"]["assigned_group"] == (
        "team-a"
    )


async def test_put_task_plan_rejects_invalid_plan(client, db, project):
    """Validation errors are 422 with a readable detail, and nothing is saved."""
    response = await client.put(
        f"/api/v1/projects/{project.id}/task-plan",
        json=_plan({"colour": "red"}),
    )

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY
    assert "hex" in response.json()["detail"]
    assert (await DbProject.one(db, project.id)).task_areas_geojson is None


async def test_put_task_plan_rejects_tasks_outside_project_area(client, db, project):
    """Tasks must stay inside the project outline."""
    # Above PostgreSQL's 32-bit int range, so ids must not be cast to int.
    plan = _plan({"task_id": 1}, {"task_id": 2_147_483_648})
    plan["features"][1]["geometry"]["coordinates"] = [
        [[lon + 0.01, lat] for lon, lat in SQUARE[0]]
    ]

    response = await client.put(f"/api/v1/projects/{project.id}/task-plan", json=plan)

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY
    assert "Outside: 2147483648." in response.json()["detail"]
    assert (await DbProject.one(db, project.id)).task_areas_geojson is None


def _route_plan() -> dict:
    plan = _plan({})
    plan["features"][0]["geometry"] = {
        "type": "MultiLineString",
        "coordinates": [[[85.3002, 27.7125], [85.3008, 27.7125]]],
    }
    return plan


async def test_put_task_plan_rejects_routes_outside_street_imagery(client, db, project):
    """ODK and QField need area tasks, so route tasks are refused."""
    response = await client.put(
        f"/api/v1/projects/{project.id}/task-plan", json=_route_plan()
    )

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY
    assert "Panoramax" in response.json()["detail"]
    assert (await DbProject.one(db, project.id)).task_areas_geojson is None


async def test_put_task_plan_accepts_routes_for_panoramax(client, db, project):
    """Street imagery projects can save route tasks."""
    await _set_project(db, project.id, field_mapping_app="Panoramax")

    response = await client.put(
        f"/api/v1/projects/{project.id}/task-plan", json=_route_plan()
    )

    assert response.status_code == status.HTTP_200_OK


# --- HTMX task routes ------------------------------------------------------


async def test_upload_task_plan_saves_file(client, db, project):
    """The upload fallback uses the same validation and redirects back."""
    response = await client.post(
        f"/projects/{project.id}/task-plan/upload",
        files={"data": ("plan.geojson", json.dumps(_plan({})), "application/json")},
    )

    assert response.headers["HX-Redirect"] == f"/projects/{project.id}"
    saved = await DbProject.one(db, project.id)
    assert len(saved.task_areas_geojson["features"]) == 1


async def test_upload_task_plan_rejects_bad_file(client, project):
    """Non-JSON uploads show an error."""
    response = await client.post(
        f"/projects/{project.id}/task-plan/upload",
        files={"data": ("plan.geojson", b"not json", "application/json")},
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert "not valid GeoJSON" in response.text


async def test_use_whole_area_clears_plan(client, db, project):
    """'Use whole area' stores the single-task sentinel."""
    await _set_project(db, project.id, task_areas_geojson=json.dumps(_plan({})))

    response = await client.post(f"/projects/{project.id}/task-plan/whole-area")

    assert response.headers["HX-Redirect"] == f"/projects/{project.id}"
    assert (await DbProject.one(db, project.id)).task_areas_geojson == {}


async def _published_with_synced_plan(db, project, app="ODK"):
    """Publish the project with a plan whose geometry hash is the synced one."""
    plan = _plan({"task_id": 1})
    await _set_project(
        db,
        project.id,
        status="PUBLISHED",
        field_mapping_app=app,
        task_areas_geojson=json.dumps(plan),
        tasks_synced_hash=tasks_geometry_hash(DbProject(task_areas_geojson=plan)),
    )
    return plan


def test_tasks_geometry_change_detection():
    """Property edits keep the hash; geometry or task changes alter it."""
    plan = _plan({"task_id": 1}, {"task_id": 2})
    synced = tasks_geometry_hash(DbProject(task_areas_geojson=plan))

    plan["features"][0]["properties"]["comment"] = "Bo"
    project = DbProject(task_areas_geojson=plan, tasks_synced_hash=synced)
    assert not tasks_geometry_changed(project)

    plan["features"][0]["geometry"]["coordinates"][0][0] = [85.29, 27.71]
    plan["features"][0]["geometry"]["coordinates"][0][-1] = [85.29, 27.71]
    assert tasks_geometry_changed(project)

    removed = DbProject(task_areas_geojson=_plan({"task_id": 1}))
    removed.tasks_synced_hash = synced
    assert tasks_geometry_changed(removed)
    assert tasks_geometry_changed(DbProject(task_areas_geojson=plan))


async def test_sync_confirm_requires_published_sync_app(client, db, project):
    """Only published ODK and QField projects offer a re-sync."""
    url = f"/projects/{project.id}/task-plan/sync"
    assert (await client.get(url)).status_code == status.HTTP_400_BAD_REQUEST
    assert (await client.post(url)).status_code == status.HTTP_400_BAD_REQUEST

    await _set_project(db, project.id, status="PUBLISHED", field_mapping_app="Other")
    assert (await client.get(url)).status_code == status.HTTP_400_BAD_REQUEST


@pytest.mark.parametrize("app", ["ODK", "QField"])
async def test_sync_confirm_warns_about_assignment_overwrite(client, db, project, app):
    """Property-only changes get the lighter warning."""
    await _published_with_synced_plan(db, project, app)

    response = await client.get(f"/projects/{project.id}/task-plan/sync")

    assert response.status_code == status.HTTP_200_OK
    assert "overwrite any assignment updates" in response.text
    assert 'name="reset"' not in response.text


@pytest.mark.parametrize(
    ("app", "detail"),
    [("ODK", "Submissions are kept"), ("QField", "re-uploaded to QFieldCloud")],
)
async def test_sync_confirm_warns_strongly_on_geometry_change(
    client, db, project, app, detail
):
    """Changed task areas need an explicit 'I understand'."""
    await _published_with_synced_plan(db, project, app)
    await _set_project(db, project.id, tasks_synced_hash="old")

    response = await client.get(f"/projects/{project.id}/task-plan/sync")

    assert "Task areas have changed" in response.text
    assert detail in response.text
    assert 'name="reset"' in response.text


async def test_sync_task_plan_updates_odk_properties(client, db, project):
    """Property-only re-sync keeps ODK task status and stores the hash."""
    await _published_with_synced_plan(db, project)
    with patch(
        "app.projects.task_sync.sync_odk_tasks", new_callable=AsyncMock
    ) as mock_sync:
        response = await client.post(f"/projects/{project.id}/task-plan/sync")

    assert response.status_code == status.HTTP_200_OK
    assert "Tasks updated in ODK Central" in response.text
    assert mock_sync.await_args.args[2] == project.external_project_id
    assert mock_sync.await_args.kwargs["reset"] is False


async def test_sync_task_plan_geometry_change_needs_confirmation(client, db, project):
    """Changed areas are refused unless confirmed, then reset ODK tasks."""
    await _published_with_synced_plan(db, project)
    await _set_project(db, project.id, tasks_synced_hash="old")
    url = f"/projects/{project.id}/task-plan/sync"

    with patch(
        "app.projects.task_sync.sync_odk_tasks", new_callable=AsyncMock
    ) as mock_sync:
        refused = await client.post(url)
        assert refused.status_code == status.HTTP_400_BAD_REQUEST
        mock_sync.assert_not_awaited()

        response = await client.post(url, data={"reset": "1"})

    assert response.status_code == status.HTTP_200_OK
    assert mock_sync.await_args.kwargs["reset"] is True
    synced = await DbProject.one(db, project.id)
    assert not tasks_geometry_changed(synced)


async def test_sync_task_plan_regenerates_qfield_project(client, db, project):
    """QField re-sync goes through the project regeneration path."""
    await _published_with_synced_plan(db, project, "QField")
    with patch(
        "app.projects.task_sync.resync_qfield_tasks", new_callable=AsyncMock
    ) as mock_resync:
        response = await client.post(f"/projects/{project.id}/task-plan/sync")

    assert response.status_code == status.HTTP_200_OK
    assert "Tasks updated in QFieldCloud" in response.text
    assert mock_resync.await_args.args[1].id == project.id


async def test_sync_task_plan_reports_app_failure(client, db, project):
    """A downstream failure is a 502, and the synced hash is unchanged."""
    await _published_with_synced_plan(db, project)
    await _set_project(db, project.id, tasks_synced_hash="old")
    with patch(
        "app.projects.task_sync.sync_odk_tasks",
        new_callable=AsyncMock,
        side_effect=RuntimeError("down"),
    ):
        response = await client.post(
            f"/projects/{project.id}/task-plan/sync", data={"reset": "1"}
        )

    assert response.status_code == status.HTTP_502_BAD_GATEWAY
    assert (await DbProject.one(db, project.id)).tasks_synced_hash == "old"


# --- Planner static files --------------------------------------------------


@pytest.fixture
def planner_dir(tmp_path, monkeypatch):
    """A fake planner build."""
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<!doctype html><title>Planner</title>")
    (tmp_path / "assets" / "pglite.wasm").write_bytes(b"\0asm")
    (tmp_path / "assets" / "postgis.tar.gz").write_bytes(b"\x1f\x8b")
    (tmp_path.parent / "secret.txt").write_text("secret")
    monkeypatch.setattr(settings, "PLANNER_DIR", str(tmp_path))
    return tmp_path


async def test_planner_redirects_to_trailing_slash(client, planner_dir):
    """/planner needs the slash for relative asset paths; the query is kept."""
    response = await client.get("/planner?fieldtm=3", follow_redirects=False)

    assert response.status_code == status.HTTP_301_MOVED_PERMANENTLY
    assert response.headers["location"] == "/planner/?fieldtm=3"


async def test_planner_serves_index_and_assets(client, planner_dir):
    """Index, wasm and gz files get the right headers."""
    index = await client.get("/planner/?fieldtm=3")
    assert index.status_code == status.HTTP_200_OK
    assert index.headers["content-type"].startswith("text/html")
    assert index.headers["x-frame-options"] == "SAMEORIGIN"
    assert "Planner" in index.text

    wasm = await client.get("/planner/assets/pglite.wasm")
    assert wasm.headers["content-type"] == "application/wasm"

    gz = await client.get("/planner/assets/postgis.tar.gz")
    assert "content-encoding" not in gz.headers
    assert gz.content == b"\x1f\x8b"


async def test_planner_blocks_path_traversal(client, planner_dir):
    """Files outside the planner directory are never served."""
    response = await client.get("/planner/..%2Fsecret.txt")
    assert response.status_code == status.HTTP_404_NOT_FOUND
    assert "secret" not in response.text


async def test_planner_missing_build_explains(client, monkeypatch, tmp_path):
    """Without a build, a helpful 404 page is shown."""
    monkeypatch.setattr(settings, "PLANNER_DIR", str(tmp_path / "missing"))
    response = await client.get("/planner/")
    assert response.status_code == status.HTTP_404_NOT_FOUND
    assert "just build planner" in response.text


# --- App catalogue and recommendation --------------------------------------


@pytest.mark.parametrize(
    ("mapping_type", "for_osm", "well_mapped", "expected"),
    [
        ("buildings", False, None, ["QField", "ODK"]),
        ("buildings", True, True, ["EveryDoor", "StreetComplete"]),
        ("pois", True, True, ["EveryDoor", "StreetComplete"]),
        ("roads", True, True, ["StreetComplete", "Panoramax"]),
        ("rivers", True, True, ["QField"]),
        ("other", True, None, ["QField"]),
        ("buildings", True, False, ["QField", "ODK"]),
        ("roads", True, False, ["QField", "ODK"]),
    ],
)
def test_recommend_apps(mapping_type, for_osm, well_mapped, expected):
    """The guided questions map to the documented recommendations."""
    apps, reason = recommend_apps(mapping_type, for_osm, well_mapped)
    assert [app.value for app in apps] == expected
    assert reason


async def test_app_picker_fragment_marks_recommended_first(client):
    """The picker lists recommended apps first, keeping the selection."""
    response = await client.get(
        "/new/app-picker",
        params={
            "mapping_type": "roads",
            "for_osm": "yes",
            "well_mapped": "yes",
            "field_mapping_app": "ODK",
        },
    )

    assert response.status_code == status.HTTP_200_OK
    text = response.text
    assert text.index('value="StreetComplete"') < text.index('value="QField"')
    assert text.count("Recommended") == 2
    odk_input = text[text.index('value="ODK"') :].split("/>")[0]
    assert "checked" in odk_input


async def test_new_custom_page_lists_all_apps(client):
    """The custom create page shows every app with a logo or initial."""
    response = await client.get("/new/custom")
    for app in FieldMappingApp:
        assert f'value="{app.value}"' in response.text
    assert "/static/images/apps/everydoor.png" in response.text


async def test_app_logo_served_from_subfolder(client):
    """App logos live in static/images/apps/."""
    response = await client.get("/static/images/apps/streetcomplete.svg")
    assert response.status_code == status.HTTP_200_OK
    assert response.headers["content-type"].startswith("image/svg+xml")
    traversal = await client.get("/static/images/..%2F..%2Fmain.py")
    assert traversal.status_code == status.HTTP_403_FORBIDDEN


# --- Type B ("files only") projects ----------------------------------------


async def test_type_b_project_skips_form_and_data_steps(client, db, project):
    """Files-only apps go straight to Tasks, then Publish (no sync)."""
    await _set_project(
        db, project.id, field_mapping_app="EveryDoor", xlsform_content=None
    )

    response = await client.get(f"/projects/{project.id}")
    assert "Survey Form" not in response.text
    assert 'id="step-2-container"' not in response.text
    assert "Split &amp; assign tasks" in response.text
    assert 'id="step-5-container"' not in response.text

    await _set_project(db, project.id, task_areas_geojson=json.dumps(_plan({})))
    response = await client.get(f"/projects/{project.id}")
    assert "Publish Project" in response.text

    response = await client.post(f"/create-project-htmx?project_id={project.id}")
    assert response.headers["HX-Redirect"] == f"/projects/{project.id}"
    published = await DbProject.one(db, project.id)
    assert published.status == "PUBLISHED"

    response = await client.get(f"/projects/{project.id}")
    assert "Open tasks for download and sharing" in response.text
    assert "https://every-door.app" in response.text
    assert "qrcode-container" not in response.text


# --- Server-side split fallback --------------------------------------------

SPLIT_URL = "/api/v1/planner/split"
CAPABILITIES_URL = "/api/v1/planner/capabilities"
Limits = project_services.PlannerSplitLimits
BUILDING = {
    "type": "Feature",
    "geometry": {"type": "Polygon", "coordinates": SQUARE},
    "properties": {"osm_id": 1, "tags": {"building": "yes"}},
}
ROAD = {
    "type": "Feature",
    "geometry": {"type": "LineString", "coordinates": SQUARE[0][:2]},
    "properties": {"osm_id": 2, "tags": {"highway": "residential"}},
}


@pytest_asyncio.fixture(autouse=True)
async def _fresh_split_state(monkeypatch):
    """Rate limit counters and split slots are shared by the whole test run."""
    await litestar_api.stores.get(SPLIT_RATE_LIMIT_STORE).delete_all()
    monkeypatch.setattr(project_services.planner_split_slots, "active", 0)


def _many_buildings(n: int) -> dict:
    return {"type": "FeatureCollection", "features": [BUILDING] * n}


def _split_body(**overrides) -> dict:
    body = {
        "aoi": {"type": "Polygon", "coordinates": SQUARE},
        "algorithm": "AVG_BUILDING_SKELETON",
        "params": {"num_buildings": 50},
        "features": {"type": "FeatureCollection", "features": [BUILDING]},
        "roads": {"type": "FeatureCollection", "features": [ROAD]},
    }
    return body | overrides


def _fake_split(monkeypatch, result=None, error=None) -> dict:
    """Replace area_splitter's split_by_sql, recording how it was called."""
    calls: dict = {}

    def fake(aoi, db_url, **kwargs):
        calls.update(aoi=aoi, db_url=db_url, **kwargs)
        if error:
            raise error
        return result

    monkeypatch.setattr(project_services, "split_by_sql", fake)
    return calls


TASKS = {"type": "FeatureCollection", "features": [BUILDING]}


async def test_split_area_runs_sql_split_with_features_and_roads(client, monkeypatch):
    """The endpoint passes the AOI, merged extract and mapped params to the splitter."""
    calls = _fake_split(monkeypatch, result=TASKS)

    response = await client.post(
        SPLIT_URL,
        json=_split_body(params={"num_buildings": 50, "include_rivers": False}),
    )

    assert response.status_code == status.HTTP_200_OK
    assert len(response.json()["features"]) == 1
    assert str(calls["algorithm"]) == "AVG_BUILDING_SKELETON"
    assert calls["algorithm_params"] == {
        "include_rivers": False,
        "num_buildings": 50,
        "num_enumerators": 0,
    }
    assert [f["properties"]["osm_id"] for f in calls["osm_extract"]["features"]] == [
        1,
        2,
    ]
    assert calls["aoi"]["features"][0]["geometry"]["type"] == "Polygon"


async def test_split_area_returns_tasks_in_the_planner_shape(client, monkeypatch):
    """Tasks come back numbered, with feature_count instead of building_count."""
    _fake_split(
        monkeypatch,
        result={
            "type": "FeatureCollection",
            "features": [{**BUILDING, "properties": {"building_count": 7}}],
        },
    )

    response = await client.post(SPLIT_URL, json=_split_body())

    assert response.status_code == status.HTTP_200_OK
    (task,) = response.json()["features"]
    assert task["properties"] == {"task_id": 1, "feature_count": 1}


async def test_split_area_fixed_task_count_replaces_features_per_task(
    client, monkeypatch
):
    """A task count is passed as num_enumerators, like the browser engine does."""
    calls = _fake_split(monkeypatch, result=TASKS)

    response = await client.post(
        SPLIT_URL,
        json=_split_body(
            algorithm="AVG_BUILDING_VORONOI",
            params={"num_enumerators": 12},
            features=_many_buildings(20),
        ),
    )

    assert response.status_code == status.HTTP_200_OK
    assert calls["algorithm_params"] == {"num_buildings": 0, "num_enumerators": 12}


@pytest.mark.parametrize(
    "overrides",
    [
        {"algorithm": "DIVIDE_BY_SQUARE"},
        {"algorithm": "SPLIT_BY_ROADS"},
        {"params": {}},
        {"params": {"num_buildings": 0}},
        {"aoi": {"type": "Point", "coordinates": [85.3, 27.7]}},
    ],
)
async def test_split_area_rejects_invalid_input(client, monkeypatch, overrides):
    """Unsupported algorithms, missing task size and non-area AOIs are rejected."""
    calls = _fake_split(monkeypatch, result={})

    response = await client.post(SPLIT_URL, json=_split_body(**overrides))

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY
    assert "algorithm" not in calls


async def test_split_area_needs_features_or_roads(client, monkeypatch):
    """Nothing to split by is a 422, and never triggers a data extract download."""
    calls = _fake_split(monkeypatch, result={})

    response = await client.post(SPLIT_URL, json=_split_body(features=None, roads=None))

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY
    assert "algorithm" not in calls


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (QueryCanceled("statement timeout"), "took too long"),
        (ValueError("bad input"), "could not be split"),
        (
            InternalError_("raw database message"),
            "could not be split",
        ),
    ],
)
async def test_split_area_reports_splitter_failures(
    client, monkeypatch, error, message
):
    """Timeouts and splitter errors are 422s with a user-facing message."""
    _fake_split(monkeypatch, error=error)

    response = await client.post(SPLIT_URL, json=_split_body())

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY
    assert message in response.json()["detail"]


async def test_split_area_needs_no_login_but_has_tighter_limits(
    client, login_as, monkeypatch
):
    """Anonymous users may split, within the smaller anonymous limits."""
    calls = _fake_split(monkeypatch, result=TASKS)
    monkeypatch.setattr(project_services, "ANONYMOUS_SPLIT_LIMITS", Limits(1, 1_000, 1))
    monkeypatch.setattr(project_services, "USER_SPLIT_LIMITS", Limits(5, 2_000, 5))

    await login_as(None)
    anonymous = await client.post(SPLIT_URL, json=_split_body())  # 2 extract features
    assert anonymous.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY
    assert "Too many features" in anonymous.json()["detail"]
    assert "algorithm" not in calls

    await login_as("mapper")
    logged_in = await client.post(SPLIT_URL, json=_split_body())
    assert logged_in.status_code == status.HTTP_200_OK
    assert calls["statement_timeout_ms"] == 2_000


async def test_split_area_caps_following_streets_below_the_quick_method(
    client, login_as, monkeypatch
):
    """The straight skeleton is slower, so it stops at fewer features."""
    calls = _fake_split(monkeypatch, result=TASKS)
    await login_as(None)
    monkeypatch.setattr(
        project_services, "ANONYMOUS_SPLIT_LIMITS", Limits(10, 1_000, 1)
    )

    skeleton = await client.post(SPLIT_URL, json=_split_body())  # 2 extract features
    assert skeleton.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY
    assert "following streets" in skeleton.json()["detail"]
    assert "algorithm" not in calls

    quick = await client.post(
        SPLIT_URL, json=_split_body(algorithm="AVG_BUILDING_VORONOI")
    )
    assert quick.status_code == status.HTTP_200_OK


@pytest.mark.parametrize(
    ("body", "message"),
    [
        (
            _split_body(features={"type": "FeatureCollection", "features": []}),
            "Add features to map",
        ),
        (
            _split_body(params={"num_enumerators": 5}),
            "at most the number of features (1)",
        ),
        (
            _split_body(params={"num_buildings": 1}, features=_many_buildings(300)),
            "limited to about 250 tasks",
        ),
    ],
)
async def test_split_area_refuses_settings_that_cannot_work(
    client, monkeypatch, body, message
):
    """The server gives the same plain messages as the browser engine."""
    calls = _fake_split(monkeypatch, result=TASKS)

    response = await client.post(SPLIT_URL, json=body)

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY
    assert message in response.json()["detail"]
    assert "algorithm" not in calls


async def test_split_area_allows_many_tasks_with_the_quick_method(client, monkeypatch):
    """Only following streets is limited to 250 tasks."""
    _fake_split(monkeypatch, result=TASKS)

    response = await client.post(
        SPLIT_URL,
        json=_split_body(
            algorithm="AVG_BUILDING_VORONOI",
            params={"num_buildings": 1},
            features=_many_buildings(300),
        ),
    )

    assert response.status_code == status.HTTP_200_OK


async def test_split_area_anonymous_gets_shorter_timeout(client, login_as, monkeypatch):
    """Anonymous splits use the shorter statement timeout."""
    calls = _fake_split(monkeypatch, result=TASKS)

    await login_as(None)
    response = await client.post(SPLIT_URL, json=_split_body())

    assert response.status_code == status.HTTP_200_OK
    assert calls["statement_timeout_ms"] == (
        project_services.ANONYMOUS_SPLIT_LIMITS.statement_timeout_ms
    )


async def test_split_area_rejects_oversized_body(client, monkeypatch):
    """Bodies over the size cap are refused before any parsing or splitting."""
    calls = _fake_split(monkeypatch, result=TASKS)
    padding = "x" * (project_services.MAX_PLANNER_SPLIT_BODY_BYTES + 1)

    response = await client.post(SPLIT_URL, json=_split_body(padding=padding))

    assert response.status_code == status.HTTP_413_REQUEST_ENTITY_TOO_LARGE
    assert "algorithm" not in calls


async def test_split_area_is_busy_when_all_slots_are_taken(client, monkeypatch):
    """Extra requests get a 429 instead of queueing behind running splits."""
    calls = _fake_split(monkeypatch, result=TASKS)
    slots = project_services.planner_split_slots
    monkeypatch.setattr(slots, "active", slots.limit)

    response = await client.post(SPLIT_URL, json=_split_body())

    assert response.status_code == status.HTTP_429_TOO_MANY_REQUESTS
    assert response.headers["retry-after"] == "30"
    assert "algorithm" not in calls


async def test_split_area_frees_its_slot_after_a_failure(client, monkeypatch):
    """A failed split must not leak a slot."""
    _fake_split(monkeypatch, error=ValueError("bad input"))

    await client.post(SPLIT_URL, json=_split_body())

    assert project_services.planner_split_slots.active == 0


async def test_split_area_is_rate_limited_per_client(client, monkeypatch):
    """One client gets 10 splits an hour; other clients are not affected."""
    _fake_split(monkeypatch, result=TASKS)
    body = _split_body()
    one = {"x-forwarded-for": "203.0.113.1"}

    for _attempt in range(10):
        ok = await client.post(SPLIT_URL, json=body, headers=one)
        assert ok.status_code == status.HTTP_200_OK
    limited = await client.post(SPLIT_URL, json=body, headers=one)
    other = await client.post(
        SPLIT_URL, json=body, headers={"x-forwarded-for": "203.0.113.2"}
    )

    assert limited.status_code == status.HTTP_429_TOO_MANY_REQUESTS
    assert other.status_code == status.HTTP_200_OK


async def test_split_capabilities_show_limits_per_tier(client, login_as):
    """The planner can ask what the server offers; it depends on the tier."""
    await login_as(None)
    anonymous = (await client.get(CAPABILITIES_URL)).json()
    await login_as("mapper")
    logged_in = (await client.get(CAPABILITIES_URL)).json()

    assert anonymous["enabled"] is True
    assert anonymous["tier"] == "anonymous"
    assert anonymous["max_features"] == (
        project_services.ANONYMOUS_SPLIT_LIMITS.max_features
    )
    assert anonymous["skeleton_max_features"] <= anonymous["max_features"]
    assert logged_in["tier"] == "user"
    assert logged_in["max_features"] > anonymous["max_features"]
    assert logged_in["max_body_bytes"] == project_services.MAX_PLANNER_SPLIT_BODY_BYTES


async def test_split_capabilities_are_not_rate_limited(client):
    """Checking capabilities does not use up the split allowance."""
    headers = {"x-forwarded-for": "203.0.113.9"}

    for _attempt in range(15):
        response = await client.get(CAPABILITIES_URL, headers=headers)
        assert response.status_code == status.HTTP_200_OK


# Own copy: other tests change the shared SQUARE in place, which would move the
# AOI away from the buildings below.
REAL_WEST, REAL_SOUTH, REAL_SIZE = 85.300, 27.712, 0.001
REAL_AOI = {
    "type": "Polygon",
    "coordinates": [
        [
            [REAL_WEST, REAL_SOUTH],
            [REAL_WEST, REAL_SOUTH + REAL_SIZE],
            [REAL_WEST + REAL_SIZE, REAL_SOUTH + REAL_SIZE],
            [REAL_WEST + REAL_SIZE, REAL_SOUTH],
            [REAL_WEST, REAL_SOUTH],
        ]
    ],
}


def _grid_buildings(rows: int, cols: int) -> list[dict]:
    """Small square buildings on a grid inside REAL_AOI."""
    step_x, step_y, size = 0.0009 / cols, 0.0009 / rows, 0.00002
    features = []
    for row in range(rows):
        for col in range(cols):
            x = REAL_WEST + 0.00005 + col * step_x
            y = REAL_SOUTH + 0.00005 + row * step_y
            ring = [[x, y], [x, y + size], [x + size, y + size], [x + size, y], [x, y]]
            features.append(
                {
                    "type": "Feature",
                    "geometry": {"type": "Polygon", "coordinates": [ring]},
                    "properties": {
                        "osm_id": len(features) + 1,
                        "tags": {"building": "yes"},
                    },
                }
            )
    return features


@pytest.mark.parametrize("algorithm", ["AVG_BUILDING_VORONOI", "AVG_BUILDING_SKELETON"])
async def test_split_area_splits_on_the_real_database(client, algorithm):
    """No fakes: the whole path through native PostGIS gives usable tasks."""
    buildings = _grid_buildings(10, 10)
    response = await client.post(
        SPLIT_URL,
        json=_split_body(
            aoi=REAL_AOI,
            algorithm=algorithm,
            params={"num_enumerators": 4},
            features={"type": "FeatureCollection", "features": buildings},
            roads=None,
        ),
        headers={"x-forwarded-for": f"198.51.100.{len(algorithm)}"},
    )

    assert response.status_code == status.HTTP_200_OK, response.text
    tasks = response.json()["features"]
    assert 1 < len(tasks) <= 4
    assert {t["geometry"]["type"] for t in tasks} == {"Polygon"}
    assert [t["properties"]["task_id"] for t in tasks] == list(range(1, len(tasks) + 1))
    assert sum(t["properties"]["feature_count"] for t in tasks) == len(buildings)


def test_split_limits_allow_dense_urban_areas():
    """Real city areas have 8,000+ buildings in 2 km², so the limits must cover that."""
    anonymous = project_services.ANONYMOUS_SPLIT_LIMITS
    logged_in = project_services.USER_SPLIT_LIMITS

    assert anonymous.max_features >= 10_000
    assert logged_in.max_features >= 2 * anonymous.max_features
    assert logged_in.statement_timeout_ms > anonymous.statement_timeout_ms
