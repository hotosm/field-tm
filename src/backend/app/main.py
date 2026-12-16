"""Litestar application entrypoint (renamed from litestar_app.py)."""

import html
import json
import logging
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from hotosm_auth_litestar import setup_auth
from litestar import Litestar, Request, Response, Router, get
from litestar import status_codes as status
from litestar.config.cors import CORSConfig
from litestar.contrib.jinja import JinjaTemplateEngine
from litestar.di import Provide
from litestar.exceptions import HTTPException, ValidationException
from litestar.logging import LoggingConfig
from litestar.openapi import OpenAPIConfig
from litestar.plugins.htmx import HTMXPlugin
from litestar.plugins.pydantic import PydanticPlugin
from litestar.status_codes import (
    HTTP_422_UNPROCESSABLE_ENTITY,
    HTTP_500_INTERNAL_SERVER_ERROR,
)
from litestar.template.config import TemplateConfig
from osm_fieldwork.xlsforms import xlsforms_path
from pg_nearest_city import AsyncNearestCity
from psycopg import AsyncConnection
from psycopg.rows import tuple_row

from app.__version__ import __version__
from app.auth.auth_deps import get_local_admin_auth_user
from app.auth.auth_routes import auth_router
from app.central.central_routes import central_router
from app.config import AuthProvider, MonitoringTypes, settings
from app.db.database import close_db_connection_pool, db_conn, get_db_connection_pool
from app.db.models import DbUser
from app.errors import ServiceError
from app.helpers.helper_routes import helper_router
from app.htmx.htmx_routes import htmx_router
from app.i18n import (
    LOCALE_LABELS,
    SUPPORTED_LOCALES,
    _,
    create_locale_cookie_middleware,
    get_current_dir,
    get_current_locale,
    gettext_func,
    ngettext_func,
    set_locale_before_request,
)
from app.monitoring import (
    add_endpoint_profiler,
    get_otel_plugin,
    set_otel_logger,
    set_otel_tracer,
    set_sentry_otel_tracer,
)
from app.projects.mapping_apps import get_mapping_app
from app.projects.project_crud import fail_stale_jobs, read_and_insert_xlsforms
from app.projects.project_routes import project_router
from app.projects.task_plan_routes import planner_router, task_plan_router
from app.qfield.qfield_routes import qfield_router

log = logging.getLogger(__name__)


def build_login_app_url(hanko_url: str) -> str:
    """Resolve the centralized login app URL from the public Hanko base URL."""
    parts = urlsplit(hanko_url)
    path = parts.path.rstrip("/")
    login_path = path if path.endswith("/app") else f"{path}/app"
    return urlunsplit(
        (parts.scheme, parts.netloc, login_path, parts.query, parts.fragment)
    )


async def server_init(server: Litestar) -> None:
    """Actions on server startup.

    This sets up:
    - XLSForm templates in the db.
    - Failing jobs left running by a restart.
    - Database entries for reverse geocoding.
    """
    log.debug("Starting up Litestar server")
    if settings.AUTH_PROVIDER == AuthProvider.DISABLED:
        log.warning(
            "AUTH_PROVIDER=disabled: every request is treated as the local "
            "admin. Never use this setting on a public server!"
        )

    async with server.state.db_pool.connection() as conn:
        log.debug("Reading XLSForms from DB")
        await read_and_insert_xlsforms(conn, xlsforms_path)
        await fail_stale_jobs(conn)
        log.debug("Initialising reverse geocoding database")
        async with AsyncNearestCity(conn):
            pass


async def create_local_admin_user(server: Litestar) -> None:
    """Init the local admin user when auth is disabled."""
    if settings.AUTH_PROVIDER != AuthProvider.DISABLED:
        return
    local_admin = get_local_admin_auth_user()
    admin_user = DbUser(
        sub=local_admin.sub,
        username=local_admin.username,
        is_admin=True,
        name="Admin",
        email_address="admin@field-tm.dev",
    )
    async with server.state.db_pool.connection() as conn:
        log.debug(f"Creating admin user {admin_user.username}")
        await DbUser.create(conn, admin_user, ignore_conflict=True)


def _custom_validation_exception_handler(
    request: Request, exc: ValidationException
) -> Response:
    """Return 422 with FastAPI-compatible validation errors.

    NOTE this is a temporary FastAPI compatibility handler.
    NOTE if we use HTMX, this is no longer required
    """
    # Transform Litestar's validation errors to FastAPI format
    detail = []

    if exc.extra:
        for error in exc.extra:
            # Litestar uses 'message' and 'key', we need to transform to FastAPI format
            field_key = error.get("key", "unknown")
            message = error.get("message", "")

            # Extract the expected values from the message if it's an enum error
            # Message format: "Input should be 'VALUE1', 'VALUE2' or 'VALUE3'"
            ctx = {}
            if "Input should be" in message:
                # Extract everything after "Input should be "
                expected = message.replace("Input should be ", "")
                ctx["expected"] = expected

            detail.append(
                {
                    "type": error.get("type", "value_error"),
                    "loc": [field_key],  # Use the field key as location
                    "msg": message,
                    "input": error.get("input"),
                    "ctx": ctx,
                }
            )

    # If no errors in exc.extra, create a generic error
    if not detail:
        detail.append(
            {
                "type": "validation_error",
                "loc": ["body"],
                "msg": str(exc.detail) if exc.detail else _("Validation failed"),
                "input": None,
                "ctx": {},
            }
        )

    return Response(
        content={
            "detail": detail,
        },
        status_code=HTTP_422_UNPROCESSABLE_ENTITY,
    )


def _htmx_exception_handler(request: Request, exc: Exception) -> Response:
    """Handle exceptions for HTMX requests with a swappable error fragment.

    HTMX is configured in layout.html to swap 4xx/5xx responses, so keep the
    true status code for clients, tests, and monitoring.
    """
    # Check if this is an HTMX request
    is_htmx = request.headers.get("HX-Request") == "true"

    # Determine error message
    user_msg = _("An unexpected error occurred. Please contact an admin.")
    if isinstance(exc, HTTPException | ServiceError):
        detail = exc.detail if isinstance(exc, HTTPException) else exc.message
        if exc.status_code < HTTP_500_INTERNAL_SERVER_ERROR:
            # Show specific details for client errors (4xx)
            user_msg = str(detail) if detail else user_msg
        status_code = exc.status_code
    else:
        status_code = status.HTTP_500_INTERNAL_SERVER_ERROR

    # Keep headers set on the exception, such as Retry-After on a 429.
    headers = {
        **(exc.headers or {} if isinstance(exc, HTTPException) else {}),
        "Vary": "HX-Request",
    }

    # Log the full exception for server errors
    if status_code >= HTTP_500_INTERNAL_SERVER_ERROR:
        log.exception(f"Server error intercepted: {str(exc)}")

    # For HTMX requests, return the error component with the real status code.
    if is_htmx:
        # Use wa-callout component to match the pattern used in HTMX routes
        # Escape the message for HTML safety
        escaped_msg = html.escape(user_msg)
        error_html = (
            f'<wa-callout variant="danger"><span>{escaped_msg}</span></wa-callout>'
        )

        return Response(
            content=error_html,
            media_type="text/html",
            status_code=status_code,
            headers=headers,
            # HTMX will swap this into the target element specified in the request
        )

    # For non-HTMX requests, return standard error response
    return Response(
        content={
            "detail": str(exc)
            if not isinstance(exc, HTTPException)
            else str(exc.detail)
        },
        status_code=status_code,
        media_type="application/json",
        headers=headers,
    )


def _build_cors_config() -> CORSConfig:
    """Configure CORS for server."""
    cors_config = CORSConfig(
        allow_origins=settings.EXTRA_CORS_ORIGINS,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["Content-Disposition"],
    )
    return cors_config


def _get_logging_config() -> LoggingConfig:
    """Configure server logging config."""
    # Sentry's transport spams urllib3 DEBUG lines per envelope POST and
    # drowns out real logs; cap at WARNING.
    quiet_loggers = ("urllib3", "urllib3.connectionpool", "sentry_sdk")
    logging_config = LoggingConfig(
        root={"level": settings.LOG_LEVEL, "handlers": ["queue_listener"]},
        formatters={
            "standard": {
                "format": "%(asctime)s.%(msecs)03d | %(levelname)-8s | "
                "%(name)s:%(funcName)s:%(lineno)d | %(message)s",
                "datefmt": "%Y-%m-%d %H:%M:%S",
            }
        },
        loggers={
            name: {
                "level": "WARNING",
                "handlers": ["queue_listener"],
                "propagate": False,
            }
            for name in quiet_loggers
        },
        log_exceptions="always",
        # Skip the noisy "Uncaught exception" traceback for 404/405s - the bulk
        # of these are scanner probes (/RDWeb/Pages/, /.git, /wp-login.php,
        # HEAD /robots.txt, POST /).
        disable_stack_trace={
            status.HTTP_404_NOT_FOUND,
            status.HTTP_405_METHOD_NOT_ALLOWED,
        },
    )
    return logging_config


def configure_root_router() -> Router:
    """The top level root router."""

    @get("/__version__")
    async def deployment_details() -> dict[str, str]:
        """Provide deployment metadata."""
        details: dict[str, str] = {}
        version_path = Path("/opt/version.json")
        if version_path.exists():
            with open(version_path) as version_file:
                details = json.load(version_file)
        commit = details.get("commit", "commit key was not found in file!")
        build = details.get("build", "build key was not found in file!")

        return {
            "source": "https://github.com/hotosm/field-tm",
            "version": __version__,
            "commit": commit or "/app/version.json not found",
            "build": build or "/app/version.json not found",
        }

    @get(
        "/__lbheartbeat__",
        status_code=status.HTTP_200_OK,
    )
    async def simple_heartbeat() -> None:
        """Simple load balancer heartbeat."""
        return None

    @get(
        "/robots.txt",
        status_code=status.HTTP_200_OK,
        media_type="text/plain",
        sync_to_thread=False,
    )
    def robots_txt() -> str:
        return "User-agent: *\nDisallow: /\n"

    @get(
        "/__heartbeat__",
        dependencies={
            "db": Provide(db_conn),
        },
        status_code=status.HTTP_200_OK,
    )
    async def heartbeat_plus_db(db: AsyncConnection) -> None:
        """Heartbeat that checks that API and DB are both up and running."""
        try:
            async with db.cursor(row_factory=tuple_row) as cur:
                await cur.execute("SELECT 1")
            return None
        except Exception as exc:
            log.warning(exc)
            log.warning("Server failed __heartbeat__ database connection check")
            return HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=_("Could not connect to database"),
            )

    return Router(
        path="/",
        tags=["root"],
        route_handlers=[
            deployment_details,
            simple_heartbeat,
            robots_txt,
            heartbeat_plus_db,
        ],
    )


def _configure_template_engine(engine: JinjaTemplateEngine) -> None:
    """Inject server-side config values as Jinja2 globals for all templates.

    E.g. auth mode globals are available in all templates.
    """
    # i18n: add gettext support to all templates
    engine.engine.add_extension("jinja2.ext.i18n")
    engine.engine.install_gettext_callables(gettext_func, ngettext_func)
    engine.engine.globals["current_locale"] = get_current_locale
    engine.engine.globals["current_dir"] = get_current_dir
    engine.engine.globals["supported_locales"] = SUPPORTED_LOCALES
    engine.engine.globals["locale_labels"] = LOCALE_LABELS
    engine.engine.globals["mapping_app"] = get_mapping_app

    hanko_public_url = settings.HANKO_PUBLIC_URL or settings.HANKO_API_URL or ""
    engine.engine.globals["hanko_public_url"] = hanko_public_url

    # Frontend origin - used for redirect-after-login / redirect-after-logout.
    if settings.FTM_DEV_PORT:
        frontend_url = f"http://{settings.FTM_DOMAIN}:{settings.FTM_DEV_PORT}"
    else:
        frontend_url = f"https://{settings.FTM_DOMAIN}"
    engine.engine.globals["frontend_url"] = frontend_url

    # Login page URL. Explicit LOGIN_URL override wins; otherwise bundled
    # (self-hosted) Hanko uses Field-TM's own /login page, which embeds the
    # login form, and other providers use the centralized login app.
    if settings.AUTH_PROVIDER == AuthProvider.DISABLED:
        login_url = ""
    elif settings.AUTH_PROVIDER == AuthProvider.BUNDLED:
        login_url = settings.LOGIN_URL or f"{frontend_url}/login"
    else:
        login_url = settings.LOGIN_URL or build_login_app_url(hanko_public_url)
    engine.engine.globals["login_url"] = login_url

    engine.engine.globals["auth_provider"] = settings.AUTH_PROVIDER.value
    engine.engine.globals["auth_enabled"] = (
        settings.AUTH_PROVIDER != AuthProvider.DISABLED
    )


def create_app() -> Litestar:
    """Configure Litestar app main router."""
    auth_lib_router = None
    if settings.AUTH_PROVIDER != AuthProvider.DISABLED:
        deps, auth_route_handlers = setup_auth()
        auth_lib_router = Router(
            path="/",
            route_handlers=auth_route_handlers,
            dependencies=deps,
        )
    root_router = configure_root_router()

    plugins = [PydanticPlugin(), HTMXPlugin()]

    if settings.MONITORING == MonitoringTypes.SENTRY:
        log.info("Adding Sentry OpenTelemetry monitoring config")
        set_sentry_otel_tracer(settings.monitoring_config.SENTRY_DSN)
        plugins.append(get_otel_plugin())
    elif settings.MONITORING == MonitoringTypes.OPENOBSERVE:
        log.info("Adding OpenObserve OpenTelemetry monitoring config")
        plugins.append(get_otel_plugin())

    route_handlers = [
        root_router,
        auth_router,
        qfield_router,
        helper_router,
        central_router,
        project_router,
        task_plan_router,
        planner_router,
        htmx_router,
    ]
    if auth_lib_router is not None:
        route_handlers.insert(0, auth_lib_router)

    app = Litestar(
        route_handlers=route_handlers,
        plugins=plugins,
        on_startup=[
            get_db_connection_pool,
            server_init,
            create_local_admin_user,
        ],
        on_shutdown=[close_db_connection_pool],
        cors_config=_build_cors_config(),
        openapi_config=OpenAPIConfig(title="Field-TM", version=__version__),
        logging_config=_get_logging_config(),
        exception_handlers={
            ValidationException: _custom_validation_exception_handler,
            HTTPException: _htmx_exception_handler,
            Exception: _htmx_exception_handler,
        },
        template_config=TemplateConfig(
            directory=Path(__file__).parent / "templates",
            engine=JinjaTemplateEngine,
            engine_callback=_configure_template_engine,
        ),
        before_request=set_locale_before_request,
        middleware=[create_locale_cookie_middleware],
        debug=settings.DEBUG,
    )

    # Monitoring / tracing configuration
    if settings.DEBUG:
        add_endpoint_profiler(app)

    if settings.MONITORING == MonitoringTypes.OPENOBSERVE:
        otel_endpoint = settings.monitoring_config.otel_exporter_otpl_endpoint
        set_otel_tracer(app, otel_endpoint)
        set_otel_logger(otel_endpoint)

    return app


api = create_app()
