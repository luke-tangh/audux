"""The exact subset of search hits included in a model request or proposal."""

from dataclasses import dataclass

from sqlmodel import Session, col, select

from ...db import id_values
from ...models import Transcript
from ...services.errors import ServiceError
from ..retrieval.indexes import metadata_digest, metadata_rows


@dataclass(frozen=True)
class Evidence:
    revisions: list
    metadata: list[dict]

    @classmethod
    def from_sources(cls, sources: list[dict]) -> "Evidence":
        return cls(
            sorted(
                {
                    (row["audio_id"], row["revision_id"])
                    for row in sources
                    if row.get("revision_id")
                }
            ),
            [
                {
                    "audio_id": row["audio_id"],
                    "fields": row["evidence_fields"],
                    "digest": row["metadata_digest"],
                }
                for row in sources
                if row.get("metadata_digest")
            ],
        )

    def require_current(
        self, session: Session, allowed: set[int], *, sending: bool = False
    ) -> None:
        if self.revisions:
            current = set(
                session.exec(
                    select(Transcript.audio_id, Transcript.id).where(
                        col(Transcript.id).in_(
                            id_values(rid for _, rid in self.revisions)
                        ),
                        col(Transcript.is_current).is_(True),
                    )
                )
            )
            if any(
                aid not in allowed or (aid, rid) not in current
                for aid, rid in self.revisions
            ):
                self._changed(sending)
        if self.metadata:
            rows = metadata_rows(session, {item["audio_id"] for item in self.metadata})
            for item in self.metadata:
                aid = item["audio_id"]
                if (
                    aid not in allowed
                    or aid not in rows
                    or metadata_digest(rows[aid], item["fields"]) != item["digest"]
                ):
                    self._changed(sending)

    @staticmethod
    def _changed(sending: bool) -> None:
        if sending:
            raise ServiceError(
                409,
                "Evidence changed before sending. Ask again.",
                "agent.evidence_changed",
            )
        raise ServiceError(
            409,
            "Source changed. Request a new preview.",
            "agent.operation_target_stale",
        )
