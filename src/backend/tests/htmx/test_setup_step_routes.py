"""Tests for HTMX routes."""

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from litestar import Router
from litestar import status_codes as status

from app.db.models import DbProject
from app.errors import ValidationError as SvcValidationError
from app.htmx.setup_steps import (
    setup_step_extract_handlers,
    setup_step_extract_routes,
    setup_step_finalize_routes,
    setup_step_validate_routes,
)
from app.htmx.setup_steps.setup_step_extract_routes import (
    accept_data_extract_htmx,
    download_osm_data_htmx,
    upload_geojson_htmx,
)
from app.htmx.setup_steps.setup_step_finalize_routes import (
    create_project_htmx,
)
from app.htmx.setup_steps.setup_step_responses import (
    build_finalize_error_html,
    build_odk_finalize_success_html,
    build_qfield_finalize_success_html,
)
from app.projects.odk_services import (
    ODKFinalizeResult,
)

# We patch where project_crud is used/defined.
# htmx_routes imports `from app.projects import project_crud`
# so we patch `app.projects.project_crud.get_project_qr_data`


def test_step5_dispatch_route_is_registered():
    """The template-facing finalization endpoint must be exported to the router."""
    assert create_project_htmx in setup_step_finalize_routes.ROUTE_HANDLERS


def test_step5_finalize_routes_register_with_litestar():
    """Finalize route exports must be decorated route handlers."""
    Router(path="/", route_handlers=setup_step_finalize_routes.ROUTE_HANDLERS)


async def test_project_setup_shows_step1_advanced_config_toggle(client, stub_project):
    """Draft setup should show a basic-first Step 1 with advanced config."""
    response = await client.get(
        f"/projects/{stub_project.id}",
        headers={"HX-Request": "true"},
    )

    assert response.status_code == status.HTTP_200_OK
    assert "Choose Your Survey Form" in response.text
    assert "Continue" in response.text
    assert "More options" in response.text
    assert response.text.index("Form language") < response.text.index("Form questions")


async def test_project_setup_shows_step2_advanced_config_options(client, db, project):
    """Step 2 should expose custom data paths only under advanced config."""
    await DbProject.update(
        db,
        project.id,
        DbProject(xlsform_content=b"test xlsform"),
    )
    await db.commit()

    response = await client.get(
        f"/projects/{project.id}",
        headers={"HX-Request": "true"},
    )

    assert response.status_code == status.HTTP_200_OK
    assert "Use OSM data" in response.text
    assert "Start with empty map" in response.text
    assert "upload your own map file (GeoJSON)" in response.text
    assert (
        'hx-include="#osm-category-select, #osm-geom-type-select, '
        '#osm-centroid-checkbox"' in response.text
    )
    assert 'id="osm-category-select" name="osm_category"' in response.text
    assert 'id="osm-geom-type-select" name="geom_type"' in response.text
    assert 'id="osm-centroid-checkbox" name="centroid" value="true"' in response.text
    assert response.text.index("data-advanced-config-panel") < response.text.index(
        'id="osm-data-status"'
    )


async def test_project_setup_hides_step2_actions_when_data_extract_is_complete(
    client, db, project
):
    """Completed Step 2 should collapse actions and focus user on Step 3."""
    await DbProject.update(
        db,
        project.id,
        DbProject(
            xlsform_content=b"test xlsform",
            data_extract_geojson={"type": "FeatureCollection", "features": []},
        ),
    )
    await db.commit()

    response = await client.get(
        f"/projects/{project.id}",
        headers={"HX-Request": "true"},
    )

    assert response.status_code == status.HTTP_200_OK
    assert "Data extract ready" in response.text
    assert 'id="download-osm-data-btn"' not in response.text
    assert 'id="collect-new-data-btn"' not in response.text
    assert 'id="upload-geojson-btn"' not in response.text
    assert 'id="preview-data-extract-btn"' not in response.text


def _point_feature_collection(count: int) -> dict:
    return {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [85.3, 27.71]},
                "properties": {"osm_id": i},
            }
            for i in range(count)
        ],
    }


async def test_project_setup_tasks_step_links_to_planner(client, db, project):
    """Once form and data are ready, the Tasks step opens the planner."""
    await DbProject.update(
        db,
        project.id,
        DbProject(
            xlsform_content=b"test xlsform",
            data_extract_geojson=_point_feature_collection(3),
        ),
    )
    await db.commit()

    response = await client.get(f"/projects/{project.id}")

    assert response.status_code == status.HTTP_200_OK
    api = f"%2Fapi%2Fv1%2Fprojects%2F{project.id}%2F"
    view = f'src="/planner/?aoi={api}aoi&amp;tasks={api}task-plan&amp;name='
    assert view in response.text
    assert "edit=none" in response.text
    assert f"edit=tasks&amp;features={api}data-extract" in response.text
    assert f"save_to={api}task-plan" in response.text
    assert "Use whole area as one task" in response.text
    # Finalise waits until tasks are decided.
    assert 'id="step-5-container"' not in response.text


async def test_collect_new_data_only_htmx_sets_empty_feature_collection(
    client, db, project
):
    """Collect-new-data option should persist an empty FeatureCollection."""
    response = await client.post(
        f"/collect-new-data-only-htmx?project_id={project.id}",
        headers={"HX-Request": "true"},
    )

    assert response.status_code == status.HTTP_200_OK
    hx_trigger = json.loads(response.headers.get("HX-Trigger", "{}"))
    trigger_payload = hx_trigger.get("project-setup:step3-complete")
    assert trigger_payload is not None
    assert trigger_payload["projectId"] == project.id
    assert trigger_payload["step"] == 3
    assert trigger_payload["nextStep"] == 4
    assert trigger_payload["code"] == "collect_new_data_enabled"
    assert "Collect-new-data mode selected" in response.text

    updated_project = await DbProject.one(db, project.id)
    assert updated_project.data_extract_geojson == {
        "type": "FeatureCollection",
        "features": [],
    }


async def test_download_osm_data_htmx_returns_requested_no_data_message(monkeypatch):
    """No-feature validation errors should surface the requested OSM no-data copy."""
    project = Mock(id=42)

    async def fake_download_osm_data(**_kwargs):
        raise SvcValidationError(
            "No data found in OSM. Please continue with the Collect New "
            "Data Only option."
        )

    monkeypatch.setattr(
        setup_step_extract_handlers,
        "download_osm_data",
        fake_download_osm_data,
    )

    response = await download_osm_data_htmx.fn(
        request=Mock(),
        db=Mock(),
        current_user={"project": project},
        auth_user=Mock(),
        project_id=project.id,
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert (
        "No data found in OSM. Please continue with the Collect New Data Only option."
        in str(response.content)
    )


async def test_download_osm_data_htmx_form_values_override_stale_query(monkeypatch):
    """Included HTMX form controls should win over the default polygon URL."""
    project = Mock(id=42)
    captured: dict = {}

    async def fake_handle_download_osm_data(
        db, project_id, osm_category, geom_type, centroid
    ):
        captured["db"] = db
        captured["project_id"] = project_id
        captured["osm_category"] = osm_category
        captured["geom_type"] = geom_type
        captured["centroid"] = centroid
        return Mock(status_code=status.HTTP_200_OK)

    monkeypatch.setattr(
        setup_step_extract_routes,
        "handle_download_osm_data",
        fake_handle_download_osm_data,
    )

    response = await download_osm_data_htmx.fn(
        request=Mock(),
        db=Mock(),
        current_user={"project": project},
        auth_user=Mock(),
        project_id=project.id,
        osm_category="buildings",
        geom_type="POLYGON",
        centroid=False,
        data={
            "osm_category": "buildings",
            "geom_type": "POINT",
            "centroid": "true",
        },
    )

    assert response.status_code == status.HTTP_200_OK
    assert captured["project_id"] == project.id
    assert captured["osm_category"] == "buildings"
    assert captured["geom_type"] == "POINT"
    assert captured["centroid"] is True


async def test_upload_geojson_htmx_accepts_multipolygon_with_utf8_tags(monkeypatch):
    """Upload should accept OSM-style GeoJSON properties including UTF-8 tags."""
    uploaded_geojson = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {
                    "type": "MultiPolygon",
                    "coordinates": [
                        [
                            [
                                [85.3000, 27.7140],
                                [85.3000, 27.7130],
                                [85.3010, 27.7130],
                                [85.3010, 27.7140],
                                [85.3000, 27.7140],
                            ]
                        ]
                    ],
                },
                "properties": {
                    "osm_id": 24691221,
                    "tags": {
                        "name": "पुष्पलाल पथ ;स्वयम्भु मार्ग",
                        "name:en": "Pushpalal Path;Swoyambhu Marg",
                    },
                },
            }
        ],
    }
    uploaded_bytes = json.dumps(uploaded_geojson, ensure_ascii=False).encode("utf-8")
    captured: dict = {}
    saved: dict = {}
    project = Mock(id=42)

    def fake_parse_aoi(_db_url, input_geojson, merge=True):
        captured["payload"] = input_geojson
        captured["merge"] = merge
        return uploaded_geojson

    async def fake_check_crs(_featcol):
        return None

    async def fake_save_data_extract(*, db, project_id, geojson_data):
        saved["db"] = db
        saved["project_id"] = project_id
        saved["geojson_data"] = geojson_data
        return len(geojson_data["features"])

    class FakeUploadFile:
        filename = "osm-export.geojson"

        async def read(self):
            return uploaded_bytes

    async def fake_db_project_one(_db, _project_id):
        return SimpleNamespace(task_areas_geojson=None)

    monkeypatch.setattr(setup_step_extract_handlers, "parse_aoi", fake_parse_aoi)
    monkeypatch.setattr(setup_step_extract_handlers, "check_crs", fake_check_crs)
    monkeypatch.setattr(
        setup_step_extract_handlers, "save_data_extract", fake_save_data_extract
    )
    monkeypatch.setattr(
        setup_step_extract_handlers.DbProject, "one", fake_db_project_one
    )

    response = await upload_geojson_htmx.fn(
        request=Mock(),
        db=Mock(),
        current_user={"project": project},
        auth_user=Mock(),
        data=FakeUploadFile(),
        project_id=project.id,
    )

    assert response.status_code == status.HTTP_200_OK
    assert response.template_name.endswith("data_extract_preview.html")
    assert response.context["status_variant"] == "success"
    assert (
        "GeoJSON uploaded successfully! Found 1 features."
        in response.context["status_message"]
    )
    assert "Accept Data Extract" in response.context["preview_message"]
    assert response.context["warning_message"] is None
    assert captured["payload"] == uploaded_bytes
    assert captured["merge"] is False
    assert saved["project_id"] == project.id
    assert saved["geojson_data"] == uploaded_geojson


async def test_download_osm_data_warns_when_tasks_exist(monkeypatch):
    """A new extract keeps planned tasks but warns that they are stale."""
    featcol = {
        "type": "FeatureCollection",
        "features": [{"type": "Feature", "geometry": None, "properties": {}}],
    }

    async def fake_download_osm_data(**_kwargs):
        return featcol

    async def fake_save_data_extract(**_kwargs):
        return 1

    async def fake_db_project_one(_db, _project_id):
        return SimpleNamespace(task_areas_geojson=featcol)

    monkeypatch.setattr(
        setup_step_extract_handlers, "download_osm_data", fake_download_osm_data
    )
    monkeypatch.setattr(
        setup_step_extract_handlers, "save_data_extract", fake_save_data_extract
    )
    monkeypatch.setattr(
        setup_step_extract_handlers.DbProject, "one", fake_db_project_one
    )

    response = await setup_step_extract_handlers.handle_download_osm_data(
        db=Mock(),
        project_id=42,
        osm_category="buildings",
        geom_type="POLYGON",
        centroid=False,
    )

    assert response.status_code == status.HTTP_200_OK
    assert "reopen the task planner" in response.context["warning_message"]


async def test_accept_data_extract_htmx_confirms_staged_extract(monkeypatch):
    """Accept reads the staged extract from the DB and emits step3-complete."""
    project = Mock(id=42)
    staged_geojson = {
        "type": "FeatureCollection",
        "features": [{"type": "Feature", "geometry": None, "properties": {}}],
    }

    async def fake_db_project_one(_db, _project_id):
        return SimpleNamespace(data_extract_geojson=staged_geojson)

    monkeypatch.setattr(
        setup_step_extract_handlers.DbProject, "one", fake_db_project_one
    )

    response = await accept_data_extract_htmx.fn(
        request=Mock(),
        db=Mock(),
        current_user={"project": project},
        auth_user=Mock(),
        project_id=project.id,
    )

    assert response.status_code == status.HTTP_200_OK
    hx_trigger = json.loads(response.headers.get("HX-Trigger", "{}"))
    trigger_payload = hx_trigger.get("project-setup:step3-complete")
    assert trigger_payload is not None
    assert trigger_payload["projectId"] == project.id
    assert trigger_payload["featureCount"] == 1


async def test_accept_data_extract_htmx_404_without_staged_extract(monkeypatch):
    """Accept must refuse if no extract has been staged on the project."""
    project = Mock(id=42)

    async def fake_db_project_one(_db, _project_id):
        return SimpleNamespace(data_extract_geojson=None)

    monkeypatch.setattr(
        setup_step_extract_handlers.DbProject, "one", fake_db_project_one
    )

    response = await accept_data_extract_htmx.fn(
        request=Mock(),
        db=Mock(),
        current_user={"project": project},
        auth_user=Mock(),
        project_id=project.id,
    )

    assert response.status_code == status.HTTP_404_NOT_FOUND


def test_build_odk_finalize_success_html_includes_manager_credentials():
    """ODK finalize helper should return template context with manager credentials."""
    result = ODKFinalizeResult(
        odk_url="https://central.example.org/#/projects/17",
        manager_username="field-tm-manager@fieldtm.org",
        manager_password="StrongPass123!",
    )

    response_template = build_odk_finalize_success_html(result, project_id=17)

    assert response_template.template_name.endswith("finalize_success_odk.html")
    hx_trigger = json.loads(response_template.headers.get("HX-Trigger", "{}"))
    trigger_payload = hx_trigger.get("project-setup:finalize-complete")
    assert trigger_payload is not None
    assert trigger_payload["projectId"] == 17
    assert response_template.context["result"].manager_username == (
        "field-tm-manager@fieldtm.org"
    )
    assert response_template.context["result"].manager_password == "StrongPass123!"


def test_build_odk_finalize_success_html_does_not_render_qr_markup():
    """ODK finalize helper should use ODK success fragment, not QField QR fragment."""
    result = ODKFinalizeResult(
        odk_url="https://central.example.org/#/projects/17",
        manager_username="field-tm-manager@fieldtm.org",
        manager_password="StrongPass123!",
    )

    response_template = build_odk_finalize_success_html(result)

    assert response_template.template_name.endswith("finalize_success_odk.html")
    assert not response_template.template_name.endswith("finalize_success_qfield.html")
    hx_trigger = json.loads(response_template.headers.get("HX-Trigger", "{}"))
    trigger_payload = hx_trigger.get("project-setup:finalize-complete")
    assert trigger_payload is not None
    assert trigger_payload["provider"] == "ODK"


def test_build_qfield_finalize_success_html_emits_finalize_event():
    """QField finalize helper should emit explicit finalize-complete trigger."""
    result = SimpleNamespace(
        qfield_url="https://app.qfield.cloud/projects/99",
    )

    response_template = build_qfield_finalize_success_html(result, project_id=99)

    assert response_template.template_name.endswith("finalize_success_qfield.html")
    hx_trigger = json.loads(response_template.headers.get("HX-Trigger", "{}"))
    trigger_payload = hx_trigger.get("project-setup:finalize-complete")
    assert trigger_payload is not None
    assert trigger_payload["provider"] == "QField"
    assert trigger_payload["projectId"] == 99


def test_build_finalize_error_html_prefers_friendly_text_for_plain_errors():
    """Plain-text errors should remain user-facing and include raw details."""
    response_template = build_finalize_error_html("Could not connect to ODK Central.")

    assert response_template.template_name.endswith("finalize_error.html")
    assert (
        response_template.context["user_message"] == "Could not connect to ODK Central."
    )
    assert (
        response_template.context["technical_details"]
        == "Could not connect to ODK Central."
    )


def test_build_finalize_error_html_uses_generic_text_for_json_payload():
    """Structured payloads should show a generic user-facing message."""
    response_template = build_finalize_error_html(
        '{"detail":"{"error":"invalid credentials"}"}'
    )

    assert response_template.template_name.endswith("finalize_error.html")
    assert "Project finalisation failed." in response_template.context["user_message"]
    assert '"detail"' in response_template.context["technical_details"]


@pytest.mark.parametrize(
    ("area_km2", "expected"),
    [
        (50, None),
        (500, "may take longer"),
        (5000, "only for very sparse data collection"),
        (60000, "exceeds the 50000 km² limit"),
    ],
)
async def test_area_warning_tiers(monkeypatch, area_km2, expected):
    """Large areas get a strong warning; only areas over the hard limit are refused."""

    async def fake_area(_db, _geometry):
        return area_km2

    monkeypatch.setattr(setup_step_validate_routes, "geojson_area_km2", fake_area)
    polygon = {"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 0]]]}
    feature = {"type": "Feature", "geometry": polygon, "properties": {}}

    body = await setup_step_validate_routes._normalize_geojson_response_body(
        None, feature
    )

    if expected is None:
        assert body["warning"] is None
    else:
        assert expected in body["warning"]
