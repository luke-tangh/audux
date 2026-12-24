"""Timeline checks shared by manual editing and proposal publication."""

import math

from ...models import AudioItem
from ...services.errors import ServiceError


def validate_chapter_bounds(
    audio: AudioItem, start_seconds: float, end_seconds: float
) -> None:
    if not (
        math.isfinite(start_seconds)
        and math.isfinite(end_seconds)
        and 0 <= start_seconds < end_seconds
    ):
        raise ServiceError(
            400, "Invalid chapter time range", "organization.chapter_bounds_invalid"
        )
    if (
        audio.duration_seconds is not None
        and end_seconds > audio.duration_seconds + 0.05
    ):
        raise ServiceError(
            400, "Chapter exceeds audio duration", "organization.chapter_bounds_invalid"
        )
