"""Resolve occupied-path renames before treating displaced files as replacements."""

import json
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import func
from sqlmodel import Session, select

from .db import reserve_writer
from .media_probe import SUPPORTED_EXTS
from .models import AudioItem, now_iso
from .modules.library.media import bind_location, scan_stamp, verified_digest
from .modules.retrieval.indexes import stage_index_refresh
from .services.errors import ServiceError
from .services.media_paths import configured_media_roots


def file_identity(stamp: str | None) -> tuple[int, int] | None:
    try:
        values = json.loads(stamp or "null")
    except ValueError:
        return None
    if (
        isinstance(values, list)
        and len(values) >= 2
        and all(type(n) is int for n in values[:2])
        and values[1]
    ):
        return values[0], values[1]
    return None


@dataclass(frozen=True)
class ObservedFile:
    stamp: str | None
    digest: str | None
    previous_stamp: str | None = None
    previous_digest: str | None = None
    audio_id: int | None = None
    multiple_links: bool = False

    @property
    def old_key(self):
        identity = file_identity(self.previous_stamp)
        return (
            (identity, self.previous_digest)
            if identity and self.previous_digest
            else None
        )

    @property
    def new_key(self):
        identity = file_identity(self.stamp)
        return (identity, self.digest) if identity and self.digest else None


def _observe(path: Path, row: AudioItem | None) -> ObservedFile:
    try:
        stat = path.stat()
    except FileNotFoundError:
        stamp = digest = None
        multiple_links = False
    else:
        if path.resolve(strict=True) != path or not path.is_file():
            raise ServiceError(
                409, "Recording changed during scan", "audio.media_changed"
            )
        multiple_links = stat.st_nlink > 1
        stamp = scan_stamp(stat)
        digest = verified_digest(path)
    if row is None:
        return ObservedFile(stamp, digest, multiple_links=multiple_links)
    return ObservedFile(stamp, digest, row.scan_stamp, row.content_sha256, row.id, multiple_links)


def _expand_moves(session, changes, roots, scanned, canceled):
    """Look for displaced originals outside the enumeration, before taking the writer."""
    incoming = {entry.new_key for entry in changes.values() if entry.new_key}
    visited = set()
    while incoming:
        if canceled():
            return
        visited.update(incoming)
        following = set()
        digests = {digest for _, digest in incoming}
        lookup = func.json_each(json.dumps(sorted(digests))).table_valued("value")
        rows = session.exec(
            select(AudioItem).where(
                AudioItem.content_sha256.in_(select(lookup.c.value))
            )
        )
        for row in rows:
            key = file_identity(row.scan_stamp), row.content_sha256
            path = Path(row.file_path)
            if key not in incoming or path in changes:
                continue
            if not any(path.is_relative_to(base) and base.is_dir() for base in roots):
                continue
            # A missing source can have overwritten an occupied destination.
            observation = _observe(path, row)
            if observation.new_key != key:
                changes[path] = observation
                if observation.new_key and observation.new_key not in visited:
                    following.add(observation.new_key)
        # Follow the incoming file back through any other occupied roots.
        incoming = following

    # Only unmatched old identities need a search for unindexed destinations.
    # Compare inode numbers first. Never read unrelated media in the other roots.
    searched = set()
    while not canceled():
        unmatched = {e.old_key for e in changes.values() if e.old_key} - searched
        unmatched.difference_update(e.new_key for e in changes.values())
        if not unmatched:
            return
        searched.update(unmatched)
        # An occupied destination can displace another original. Complete this
        # pass first so that hard links remain ambiguous in every root order.
        _find_destinations(session, changes, roots, scanned, canceled, unmatched)


def competing_originals(session, root_id, unmatched, canceled):
    """Check all digest-only moves together, without adopting a different root's files."""
    if not unmatched:
        return set()
    owners, roots = _move_roots(session, root_id)
    scanned = next(base for base, rid in owners.items() if rid == root_id)
    if any(not base.is_relative_to(scanned) and base not in roots for base in owners):
        # A disabled folder may contain the original. Do not enumerate it.
        return unmatched
    found = {}
    try:
        _find_destinations(session, found, roots, scanned, canceled, unmatched, strict=True)
    except (OSError, RuntimeError):
        return unmatched
    return {entry.new_key for entry in found.values()}


def _find_destinations(session, changes, roots, scanned, canceled, unmatched, *, strict=False):
    def on_error(error):
        if strict:
            raise error

    identities = {identity for identity, _ in unmatched}
    for base in roots:
        if base.is_relative_to(scanned):
            continue
        if not base.is_dir() or base.resolve() != base:
            if strict:
                raise OSError("Library folder unavailable")
            continue
        for directory, subdirs, names in base.walk(on_error=on_error):
            subdirs[:] = [d for d in subdirs if directory / d != scanned]
            if canceled():
                return
            for index, name in enumerate(names, start=1):
                if index % 128 == 0 and canceled():
                    return
                path = directory / name
                if (
                    path in changes
                    or path.suffix.lower() not in SUPPORTED_EXTS
                    or path.is_symlink()
                ):
                    continue
                try:
                    stat = path.stat()
                except OSError as error:
                    on_error(error)
                    continue
                if (stat.st_dev, stat.st_ino) not in identities:
                    continue
                row = session.exec(
                    select(AudioItem).where(AudioItem.file_path == str(path))
                ).first()
                observation = _observe(path, row)
                if observation.new_key in unmatched:
                    changes[path] = observation


def _assignments(changes: dict[Path, ObservedFile]):
    old = defaultdict(list)
    new = defaultdict(list)
    for path, entry in changes.items():
        if entry.old_key:
            old[entry.old_key].append(path)
        if entry.new_key:
            new[entry.new_key].append(path)
    moves = {}
    displaced = set()
    for key in old.keys() & new.keys():
        # A single observed destination can still have aliases outside this scan.
        if len(old[key]) == len(new[key]) == 1 and not changes[new[key][0]].multiple_links:
            source, target = old[key][0], new[key][0]
            if source != target:
                moves[source] = target
        else:
            # Ambiguous hard links must be resolved by a person.
            displaced.update(path for path in old[key] if changes[path].new_key != key)
    # A moved file may overwrite another recording with no surviving path.
    displaced.update(
        p for p in moves.values() if changes[p].audio_id and p not in moves
    )
    return moves, displaced


def scan_roots(session: Session) -> dict[Path, int]:
    """Deepest configured root owns a path even when that root is disabled."""
    return {Path(r.path): r.id for r in configured_media_roots(session)}


def owner_of(path: Path, roots: dict[Path, int]) -> int:
    return next(rid for base, rid in roots.items() if path.is_relative_to(base))


def _move_roots(session: Session, root_id: int):
    folders = configured_media_roots(session)
    owners = {Path(r.path): r.id for r in folders}
    searchable = {Path(r.path): r.id for r in folders if r.is_enabled or r.id == root_id}
    return owners, searchable


def relocate_displaced(
    session: Session,
    root_id: int,
    observed: dict[Path, ObservedFile],
    canceled: Callable[[], bool],
) -> tuple[set[Path], int]:
    changes = dict(observed)
    owners, roots = _move_roots(session, root_id)
    scanned = next(base for base, rid in roots.items() if rid == root_id)
    _expand_moves(session, changes, roots, scanned, canceled)
    moves, displaced = _assignments(changes)
    paths = set(moves) | set(moves.values()) | displaced
    if not paths or canceled():
        return set(), 0
    reserve_writer(session)
    try:
        if (owners, roots) != _move_roots(session, root_id):
            raise ServiceError(
                409, "Library folders changed during scan", "audio.media_changed"
            )
        requested = func.json_each(
            json.dumps([str(path) for path in paths])
        ).table_valued("value")
        rows = {
            Path(row.file_path): row
            for row in session.exec(
                select(AudioItem)
                .where(AudioItem.file_path.in_(select(requested.c.value)))
                .execution_options(populate_existing=True)
            )
        }
        stats = {}
        for path in paths:
            previous = changes[path]
            row = rows.get(path)
            try:
                stat = path.stat()
            except FileNotFoundError:
                stat = None
            if (
                (scan_stamp(stat) if stat else None) != previous.stamp
                or path.resolve() != path
                or (row.id if row else None) != previous.audio_id
                or row
                and (
                    row.scan_stamp != previous.previous_stamp
                    or row.content_sha256 != previous.previous_digest
                )
            ):
                raise ServiceError(
                    409, "Recording changed during scan", "audio.media_changed"
                )
            stats[path] = stat

        missing = 0
        for source in moves:
            rows[source].file_path = f"audux-move://{rows[source].id}"
        for path in displaced:
            row = rows[path]
            missing += int(not row.is_missing)
            row.file_path = f"audux-missing://{row.public_id}/{row.file_name}"
            row.is_missing = True
            row.missing_on_scan = False
            row.updated_at = now_iso()
        session.flush()
        for source, target in moves.items():
            owner = owner_of(target, owners)
            bind_location(rows[source], target, owner, stats[target])
        stage_index_refresh(session, (rows[source].id for source in moves))
        session.commit()
    except Exception:
        session.rollback()
        raise
    return set(moves.values()), missing
