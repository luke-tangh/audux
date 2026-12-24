import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from .api_routes import router as api_router
from .logger import setup_logging, get_logger
from .db import engine, initialize_runtime_directories
from .task_runtime import background_shutdown
from .scanner import recover_interrupted_scan_tasks
from .tasks import start_worker_once, stop_worker
from .agent_tasks import start_agent_worker_once, stop_agent_worker
from .organization_tasks import (
    start_worker_once as start_organization_worker_once,
    stop_worker as stop_organization_worker,
)
from .version import APP_VERSION
from .services.audio_media_service import recover_pending_covers
from .services.backup_service import initialize_database_with_pending_restore
from .services.health_task_service import recover_interrupted_health_tasks
from .services.agent_service import recover_interrupted_agent_runs
from .services.organization_run_service import recover_interrupted_runs
from .services.errors import ServiceError
from .response_schemas import AuthTokenResponse, HealthResponse
from .request_limits import RequestBodyLimitMiddleware
from .local_security import (
    ALLOW_ALL_CORS,
    ALLOWED_CROSS_ORIGINS,
    AUDUX_CLIENT_HEADER_NAME,
    AUDUX_CLIENT_HEADER_VALUE,
    AUDUX_TOKEN_HEADER_NAME,
    AUDUX_TOKEN_QUERY_NAME,
    UNSAFE_METHODS,
    _get_or_create_local_api_token,
    _is_allowed_request_origin,
    _is_token_exempt_path,
    _request_has_valid_local_token,
)


logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(_: FastAPI):
    background_shutdown.clear()
    initialize_runtime_directories()
    setup_logging()
    initialize_database_with_pending_restore()
    _get_or_create_local_api_token()

    for name, recover in (
        ("covers", lambda: recover_pending_covers(engine)),
        ("scan", recover_interrupted_scan_tasks),
        ("health", lambda: recover_interrupted_health_tasks(engine)),
        ("agent", lambda: recover_interrupted_agent_runs(engine)),
    ):
        try:
            recover()
        except Exception:
            logger.exception("Failed to recover interrupted tasks name=%s", name)

    # Unclaimed uploads must be reconciled before the ASR worker may start.
    recover_interrupted_runs(engine)
    workers = (
        (start_worker_once, stop_worker),
        (start_agent_worker_once, stop_agent_worker),
        (start_organization_worker_once, stop_organization_worker),
    )
    started = []
    try:
        for start, stop in workers:
            start()
            started.append(stop)
        logger.info("Audux backend started")
        yield
    finally:
        background_shutdown.set()
        results = await asyncio.gather(
            *(stop() for stop in reversed(started)), return_exceptions=True,
        )
        for result in results:
            if isinstance(result, BaseException):
                logger.error(
                    "Failed to stop backend worker cleanly",
                    exc_info=(type(result), result, result.__traceback__),
                )
        logger.info("Audux backend stopped")


app = FastAPI(
    title="Audux API",
    version=APP_VERSION,
    lifespan=lifespan,
)


@app.exception_handler(ServiceError)
async def service_error_handler(_: Request, error: ServiceError):
    return JSONResponse(
        status_code=error.status_code,
        content={"detail": error.structured_detail()},
    )

app.add_middleware(RequestBodyLimitMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=None,
    allow_origins=["*"] if ALLOW_ALL_CORS else sorted(ALLOWED_CROSS_ORIGINS),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

if ALLOW_ALL_CORS:
    logger.warning(
        "AUDUX_ALLOW_ALL_CORS is enabled. "
        "This is intended for development only."
    )


@app.middleware("http")
async def local_request_guard(request: Request, call_next):
    """
    本地 API 防护。

    - Origin 必须与本机 API 同源，或由配置显式允许。
    - unsafe method 必须携带固定本地客户端 header，防普通 CSRF form。
    - 除 health/auth/docs 外，所有 API 需要本地 token。
    - 媒体、封面、导出等 GET 可用 query token，方便 <audio>/<img>/window.open。
    """
    if request.method.upper() != "OPTIONS":
        path = request.url.path

        origin = request.headers.get("origin")
        if origin and not _is_allowed_request_origin(origin, request):
            return JSONResponse(
                status_code=403,
                content={"detail": {"code": "security.forbidden_origin", "params": {}, "fallback": "Forbidden origin"}},
            )

        if path == "/auth/token":
            client_header = request.headers.get(AUDUX_CLIENT_HEADER_NAME)
            if client_header != AUDUX_CLIENT_HEADER_VALUE:
                return JSONResponse(
                    status_code=403,
                    content={"detail": {"code": "security.missing_client", "params": {}, "fallback": "Missing local client header"}},
                )

        if request.method.upper() in UNSAFE_METHODS:
            client_header = request.headers.get(AUDUX_CLIENT_HEADER_NAME)
            if client_header != AUDUX_CLIENT_HEADER_VALUE:
                return JSONResponse(
                    status_code=403,
                    content={"detail": {"code": "security.missing_client", "params": {}, "fallback": "Missing local client header"}},
                )

        if not _is_token_exempt_path(path):
            if not _request_has_valid_local_token(request):
                return JSONResponse(
                    status_code=401,
                    content={"detail": {"code": "security.invalid_token", "params": {}, "fallback": "Missing or invalid local API token"}},
                )

    return await call_next(request)


@app.get("/health", response_model=HealthResponse)
def health():
    return {"status": "ok"}


@app.get("/auth/token", response_model=AuthTokenResponse)
def get_auth_token():
    return {
        "token": _get_or_create_local_api_token(),
        "header": AUDUX_TOKEN_HEADER_NAME,
        "query": AUDUX_TOKEN_QUERY_NAME,
    }


app.include_router(api_router)
