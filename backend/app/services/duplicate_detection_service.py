"""Low-cost duplicate grouping and cancelable full-hash confirmation."""

import hashlib
import os
from collections import defaultdict
from collections.abc import Callable
from itertools import batched
from pathlib import Path

from sqlmodel import Session, select

from ..db import id_values, reserve_writer
from ..media_probe import HASH_CHUNK_SIZE
from ..task_runtime import retry_task_write
from ..modules.library.media import scan_stamp
from ..models import AudioItem, LibraryHealthTask, LibraryRoot, now_iso, audio_title
from .errors import ServiceError
from .task_state import parse_task_json
from .health_task_service import (
    task_cancel_requested,
    update_task_progress,
)


DUPLICATE_PAGE_SIZE = 100


def _duplicate_group_key(item: AudioItem):
    if not item.file_size or item.file_size <= 0 or item.duration_seconds is None:
        return None
    title = " ".join(audio_title(item).casefold().split())
    author = " ".join(
        (item.author_user or item.author_original or "").casefold().split()
    )
    return (int(item.file_size), round(float(item.duration_seconds), 1), title, author)


def low_cost_duplicate_groups(items: list[AudioItem]) -> list[dict]:
    groups: dict[tuple, list[AudioItem]] = defaultdict(list)
    for item in items:
        if item.is_missing or not Path(item.file_path).is_file():
            continue
        key = _duplicate_group_key(item)
        if key is not None:
            groups[key].append(item)
    result = []
    for key, rows in groups.items():
        if len(rows) < 2:
            continue
        result.append(
            {
                "candidate_key": f"{key[0]}:{key[1]}:{key[2]}:{key[3]}",
                "reason": "same_size_duration_metadata",
                "file_size": key[0],
                "duration_seconds": key[1],
                "title": audio_title(rows[0]),
                "audio_items": [
                    {
                        "id": row.id,
                        "title": audio_title(row),
                        "file_path": row.file_path,
                        "library_root_id": row.library_root_id,
                    }
                    for row in rows
                ],
            }
        )
    result.sort(key=lambda group: (-len(group["audio_items"]), group["candidate_key"]))
    return result


def _full_hash_with_cancel(
    session: Session, task_id: int, path: Path
) -> tuple[str, str] | None:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        stamp = scan_stamp(os.fstat(handle.fileno()))
        chunks = 0
        while chunk := handle.read(HASH_CHUNK_SIZE):
            digest.update(chunk)
            chunks += 1
            if chunks % 8 == 0 and task_cancel_requested(session, task_id):
                return None
        if (
            scan_stamp(os.fstat(handle.fileno())) != stamp
            or scan_stamp(path.stat()) != stamp
        ):
            raise ServiceError(409, "Recording changed", "audio.media_changed")
    return digest.hexdigest(), stamp


def run_duplicate_hash(
    session: Session,
    task: LibraryHealthTask,
    validate_path: Callable[[Session, str], tuple[Path, LibraryRoot]],
) -> dict | None:
    payload = parse_task_json(task.input_json, {})
    audio_ids = list(dict.fromkeys(payload.get("audio_ids") or []))
    task_id = int(task.id)
    checked = {}
    errors = []
    index = 0
    # Bound each fetch while retaining the digest map for the entire group.
    for page in batched(audio_ids, 50):
        items = {row.id: row for row in session.exec(select(AudioItem).where(AudioItem.id.in_(page)))}
        for audio_id in page:
            index += 1
            if task_cancel_requested(session, task_id):
                return None
            item = items.get(audio_id)
            try:
                if not item:
                    raise ServiceError(404, "Recording removed", "audio.not_found")
                path, _ = validate_path(session, item.file_path)
                result = _full_hash_with_cancel(session, task_id, path)
                if result is None:
                    return None
                digest, stamp = result
                checked[audio_id] = (
                    item.public_id,
                    item.media_version,
                    item.file_path,
                    stamp,
                    digest,
                )
            except (OSError, ServiceError) as error:
                code = (
                    error.code if isinstance(error, ServiceError) else "health.hash_failed"
                )
                errors.append({"audio_id": audio_id, "code": code})
            if index == 1 or index % 25 == 0 or index == len(audio_ids):
                update_task_progress(session, task, processed=index, total=len(audio_ids))

    # Check changes made during hashing without blocking cancellation or other
    # writes. Recheck database identities under the final publication lock.
    verified = {}
    for page in batched(checked, 25):
        if task_cancel_requested(session, task_id):
            return None
        for aid in page:
            _, _, location, stamp, _ = checked[aid]
            try:
                if scan_stamp(Path(location).stat()) == stamp:
                    verified[aid] = checked[aid]
                    continue
            except OSError:
                pass
            errors.append({"audio_id": aid, "code": "audio.media_changed"})

    retry_task_write(session, lambda: reserve_writer(session))
    if session.exec(select(LibraryHealthTask.status).where(LibraryHealthTask.id == task_id)).one_or_none() != "running":
        return None
    hashes: dict[str, list[dict]] = defaultdict(list)
    for page in batched(verified, 50):
        rows = {
            row.id: row for row in session.exec(
                select(AudioItem.id, AudioItem.public_id, AudioItem.media_version,
                       AudioItem.file_path, AudioItem.scan_stamp, AudioItem.content_sha256,
                       AudioItem.title_user, AudioItem.title_original, AudioItem.file_name)
                .where(AudioItem.id.in_(id_values(page)))
            )
        }
        for aid in page:
            public_id, version, location, stamp, digest = verified[aid]
            row = rows.get(aid)
            if (
                row
                and (row.public_id, row.media_version, row.file_path) == (public_id, version, location)
                and row.scan_stamp in (None, stamp)
                and row.content_sha256 in (None, digest)
            ):
                hashes[digest].append({
                    "id": aid, "title": audio_title(row), "file_path": location,
                })
            else:
                errors.append({
                    "audio_id": aid,
                    "code": "audio.media_changed" if row else "audio.not_found",
                })
    confirmed = [
        {"hash_prefix": digest[:12], "audio_items": rows}
        for digest, rows in hashes.items() if len(rows) >= 2
    ]
    return {"generated_at": now_iso(), "confirmed_groups": confirmed, "errors": errors}
