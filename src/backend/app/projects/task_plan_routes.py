"""Task planner API: GeoJSON URLs the planner loads, the PUT it saves to, and the split.

The server-side split is open to everyone, like the planner itself, with tighter
limits when not logged in.
"""

from typing import Any

from litestar import Router, get, post, put
from litestar import status_codes as status
from litestar.connection import Request
from litestar.di import Provide
from litestar.exceptions import HTTPException
from litestar.middleware.rate_limit import RateLimitConfig, get_remote_address
from psycopg import AsyncConnection

from app.auth.auth_deps import get_optional_auth_user, login_required
from app.auth.auth_schemas import ProjectUserDict
from app.auth.roles import project_manager, viewable_project
from app.db.database import db_conn
from app.db.models import DbProject
from app.errors import BusyError, ServiceError
from app.projects.project_schemas import PlannerSplitIn
from app.projects.project_services import (
    MAX_PLANNER_SPLIT_BODY_BYTES,
    planner_split_capabilities,
    split_for_planner,
)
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


def _client_id(request: Request) -> str:
    """Identify the client for rate limiting.

    The last X-Forwarded-For entry is the address the nearest proxy saw. Without
    it every client behind the proxy would share one limit.
    """
    forwarded = request.headers.get("x-forwarded-for")
    return (
        forwarded.split(",")[-1].strip() if forwarded else get_remote_address(request)
    )


SPLIT_RATE_LIMIT_STORE = "planner_split_rate_limit"
split_rate_limit = RateLimitConfig(
    rate_limit=("hour", 10),
    identifier_for_request=_client_id,
    store=SPLIT_RATE_LIMIT_STORE,
)


@post(
    "/split",
    dependencies={
        "db": Provide(db_conn),
        "auth_user": Provide(get_optional_auth_user),
    },
    request_max_body_size=MAX_PLANNER_SPLIT_BODY_BYTES,
    status_code=status.HTTP_200_OK,
    middleware=[split_rate_limit.middleware],
)
async def split_area(
    db: AsyncConnection,
    data: PlannerSplitIn,
    auth_user: object | None = None,
) -> dict:
    """Split an area on the server, for areas too big for the browser engine."""
    try:
        return await split_for_planner(db, data, logged_in=auth_user is not None)
    except BusyError as e:
        raise HTTPException(
            status_code=e.status_code, detail=e.message, headers={"Retry-After": "30"}
        ) from e
    except ServiceError as e:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=e.message
        ) from e


@get(
    "/capabilities",
    dependencies={"auth_user": Provide(get_optional_auth_user)},
)
async def split_capabilities(auth_user: object | None = None) -> dict:
    """Whether the server split is available and the limits for this caller.

    Not rate limited, so a client can check it when it loads.
    """
    return planner_split_capabilities(auth_user is not None)


task_plan_router = Router(
    path="/api/v1/projects",
    tags=["api"],
    route_handlers=[get_aoi, get_data_extract, get_task_plan, put_task_plan],
)

planner_router = Router(
    path="/api/v1/planner",
    tags=["api"],
    route_handlers=[split_area, split_capabilities],
)
