from fastapi import APIRouter, BackgroundTasks, Depends, Request
from sqlmodel import Session

from ..db import get_session
from ..local_security import _origin_matches_request
from ..response_schemas import LiteUpdateResponse, OkResponse
from ..services import lite_picker, lite_preferences, lite_updates
from ..services.backup_service import active_task_counts
from ..services.errors import ServiceError
from ..services.whisper_component_service import whisper_install_active


async def require_lite(request: Request) -> None:
    if not hasattr(request.state, "lite_shutdown"):
        raise ServiceError(404, "Lite service unavailable")
    # Development CORS overrides must not grant a remote page control of Lite.
    origin = request.headers.get("origin")
    if origin and not _origin_matches_request(origin, request):
        raise ServiceError(403, "Forbidden origin", "security.forbidden_origin")


router = APIRouter(prefix="/lite", dependencies=[Depends(require_lite)])


@router.get("/picker", response_model=dict[str, bool])
def picker_status():
    return {"available": lite_picker.picker_available()}


@router.post("/picker/{kind}", response_model=dict[str, str | None])
async def pick_path(kind: lite_picker.PickerKind, request: Request):
    async def wait_for_disconnect() -> None:
        # This endpoint has no body. A zero-timeout is_disconnected() probe can
        # be cancelled inside the HTTP middleware before it reaches Uvicorn.
        while (await request.receive())["type"] != "http.disconnect":
            continue

    return {"path": await lite_picker.pick_path(kind, wait_for_disconnect)}


@router.post("/updates/check", response_model=LiteUpdateResponse)
def check_for_update():
    return lite_updates.check_for_update()


@router.get("/preferences", response_model=dict[str, str])
def read_preferences(session: Session = Depends(get_session)):
    return lite_preferences.read_preferences(session)


@router.patch("/preferences", response_model=OkResponse)
def write_preferences(changes: dict[str, str | None], session: Session = Depends(get_session)):
    lite_preferences.update_preferences(session, changes)
    return {"ok": True}


@router.post("/shutdown", response_model=OkResponse)
def shutdown(
    request: Request,
    background: BackgroundTasks,
    check_only: bool = False,
    session: Session = Depends(get_session),
):
    stop = request.state.lite_shutdown
    if stop is None:
        raise ServiceError(404, "Lite service unavailable")
    if lite_picker.picker_busy():
        raise ServiceError(409, "Close the file dialog first", "lite.picker_busy")
    if whisper_install_active() or any(active_task_counts(session, include_review=False)):
        raise ServiceError(409, "Finish or cancel active tasks first", "lite.active_tasks")
    if not check_only:
        background.add_task(stop)
    return {"ok": True}
