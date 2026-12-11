"""Task planner API: GeoJSON URLs the planner loads, and the PUT it saves to."""

from typing import Any

from litestar import Router, get, put
from litestar import status_codes as status
from litestar.di import Provide
from litestar.exceptions import HTTPException
from psycopg import AsyncConnection

from app.auth.auth_deps import get_optional_auth_user, login_required
from app.auth.auth_schemas import ProjectUserDict
from app.auth.roles import project_manager, viewable_project
from app.db.database import db_conn
from app.db.models import DbProject
from app.errors import ServiceError
from app.projects.task_plan import save_task_plan

EMPTY_FEATCOL = {"type": "FeatureCollection", "features": []}
_VIEWER = {
    "db": Provide(db_conn),
    "auth_user": Provide(get_optional_auth_user),
    "project": Provide(viewable_project),
}


def _featcol(value: object) -> dict:
    """The FeatureCollection, or an empty one."""
    if isinstance(value, dict) and value.get("features"):
        return value
    return EMPTY_FEATCOL


@get("/{project_id:int}/aoi", dependencies=_VIEWER)
async def get_aoi(project: DbProject) -> dict:
    """Project area."""
    return project.outline


@get(
    "/{project_id:int}/data-extract",
    dependencies={
        "db": Provide(db_conn),
        "auth_user": Provide(login_required),
        "current_user": Provide(project_manager),
    },
)
async def get_data_extract(current_user: ProjectUserDict) -> dict:
    """Features to map (managers only)."""
    return _featcol(current_user["project"].data_extract_geojson)


@get("/{project_id:int}/task-plan", dependencies=_VIEWER)
async def get_task_plan(project: DbProject) -> dict:
    """Current task plan."""
    return _featcol(project.task_areas_geojson)


@put(
    "/{project_id:int}/task-plan",
    dependencies={
        "db": Provide(db_conn),
        "auth_user": Provide(login_required),
        "current_user": Provide(project_manager),
    },
    request_max_body_size=50 * 1024 * 1024,
)
async def put_task_plan(
    db: AsyncConnection,
    project_id: int,
    current_user: ProjectUserDict,
    data: Any,  # noqa: ANN401 (validated by clean_task_plan)
) -> dict:
    """Validate and save the task plan. Published projects need a re-sync."""
    try:
        task_count = await save_task_plan(db, project_id, data)
    except ServiceError as e:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=e.message
        ) from e
    return {"task_count": task_count}


task_plan_router = Router(
    path="/api/v1/projects",
    tags=["api"],
    route_handlers=[get_aoi, get_data_extract, get_task_plan, put_task_plan],
)
