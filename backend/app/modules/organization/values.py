"""Normalize once for review, then verify the exact approved value at publication."""

from typing import Any

from ...models import AudioItem
from ...schemas import MAX_TRANSCRIPT_SEGMENT_CHARACTERS
from ...services.errors import ServiceError
from ..transcript.chapters import validate_chapter_bounds


def _text(value: Any, limit: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ServiceError(
            400,
            "Proposal text is empty or too long",
            "organization.invalid_text",
            {"limit": limit},
        )
    return value.strip()


def proposal_value(kind: str, raw: Any, audio: AudioItem) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ServiceError(
            400, "Expected a proposal object", "organization.proposal_invalid"
        )
    if kind in {"correction", "description"}:
        limit = 4000 if kind == "description" else MAX_TRANSCRIPT_SEGMENT_CHARACTERS
        return {"text": _text(raw.get("text"), limit)}
    if kind == "tag":
        name = " ".join(_text(raw.get("name"), 80).split())
        return {"name": name, "matches_existing": raw.get("matches_existing") is True}
    if kind == "chapter":
        start, end = raw.get("start_seconds"), raw.get("end_seconds")
        if (
            not isinstance(start, (int, float))
            or isinstance(start, bool)
            or not isinstance(end, (int, float))
            or isinstance(end, bool)
        ):
            raise ServiceError(
                400,
                "Expected numeric timestamps",
                "organization.chapter_bounds_invalid",
            )
        try:
            start, end = float(start), float(end)
        except OverflowError as exc:
            raise ServiceError(
                400, "Invalid chapter range", "organization.chapter_bounds_invalid"
            ) from exc
        validate_chapter_bounds(audio, start, end)
        return {
            "title": _text(raw.get("title"), 200),
            "start_seconds": start,
            "end_seconds": end,
        }
    raise ServiceError(400, "Unsupported proposal", "organization.proposal_invalid")
