import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

from sqlalchemy.sql.elements import ColumnElement
from sqlmodel import Session, col, select

from .models import Setting
from .services.errors import ServiceError


@dataclass(frozen=True)
class ProviderSettings:
    """One SELECT owns consent, address, credential and revision. Never serialize this object."""

    kind: str
    revision: str
    values: Mapping[str, str] = field(repr=False)
    timestamps: Mapping[str, str] = field(repr=False)

    @classmethod
    def read(cls, session: Session, kind: str) -> "ProviderSettings":
        keys: ColumnElement[bool] = col(Setting.key).like(kind + ".%")
        if kind == "llm":
            keys = keys | (col(Setting.key) == "ai.output_language")
        rows = session.exec(
            select(Setting.key, Setting.value, Setting.updated_at)
            .where(keys)
            .order_by(Setting.key)
        ).all()
        public = [(k, None if k.endswith(".api_key") else v, ts) for k, v, ts in rows]
        revision = hashlib.sha256(json.dumps(public).encode()).hexdigest()
        return cls(
            kind, revision,
            MappingProxyType({k: v for k, v, _ in rows}),
            MappingProxyType({k: ts for k, _, ts in rows}),
        )

    def require(self, expected: str) -> None:
        if self.revision != expected:
            raise ServiceError(
                409,
                "Provider changed. Review settings and start a new task.",
                "ai.provider_changed"
                if self.kind == "llm"
                else "asr.destination_changed",
            )


def get_setting(
    session: Session | ProviderSettings,
    key: str,
    default: str | None = None,
) -> str | None:
    if isinstance(session, ProviderSettings):
        return session.values.get(key, default)
    row = session.get(Setting, key)
    return row.value if row else default


def get_setting_int(session: Session | ProviderSettings, key: str, default: int) -> int:
    value = get_setting(session, key)
    if not value:
        return default
    try:
        return int(value)
    except ValueError:
        return default


def get_setting_float(
    session: Session | ProviderSettings, key: str, default: float
) -> float:
    value = get_setting(session, key)
    if not value:
        return default
    try:
        return float(value)
    except ValueError:
        return default
