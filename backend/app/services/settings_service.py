import math
from urllib.parse import urlsplit

import httpx
from sqlmodel import Session, select

from ..asr_config import (
    ASR_PROVIDER_EXTERNAL,
    normalize_asr_task_config,
)
from ..db import reserve_writer
from ..local_security import _asr_privacy_warning, _llm_privacy_warning
from ..models import Setting, now_iso
from ..settings_reader import ProviderSettings
from .errors import ServiceError

ASR_SETTING_KEYS = frozenset(
    {
        "asr.provider",
        "asr.external.endpoint",
        "asr.external.model_name",
        "asr.external.api_key",
        "asr.external.language",
        "asr.external.timestamp_policy",
        "asr.external.timeout",
        "asr.external.allow_remote_endpoint",
        "asr.external.chunking_enabled",
        "asr.external.chunk_seconds",
        "asr.external.chunk_overlap_seconds",
        "asr.external.chunk_concurrency",
        "asr.external.prefer_silence",
        "asr.external.vad_threshold",
        "asr.external.minimum_silence_ms",
        "asr.external.formatting_enabled",
        "asr.external.case_glossary",
    }
)

LLM_SETTING_KEYS = frozenset(
    {
        "llm.endpoint",
        "llm.model_name",
        "llm.api_key",
        "llm.timeout",
        "llm.max_tokens",
        "llm.temperature",
        "llm.allow_remote_endpoint",
        "ai.output_language",
    }
)


def _setting_truthy(value: str) -> bool:
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _invalid_value(reason: str) -> ServiceError:
    return ServiceError(
        400,
        f"Invalid settings value: {reason}",
        "settings.invalid_value",
        {"reason": reason},
    )


def _require_exact_keys(
    section: str,
    values: dict[str, str],
    expected: frozenset[str],
) -> None:
    actual = set(values)
    if actual == expected:
        return

    missing = sorted(expected - actual)
    unexpected = sorted(actual - expected)
    reasons = []
    if missing:
        reasons.append(f"missing keys: {', '.join(missing)}")
    if unexpected:
        reasons.append(f"unexpected keys: {', '.join(unexpected)}")
    raise ServiceError(
        400,
        f"Invalid {section} settings payload: {'; '.join(reasons)}",
        "settings.invalid_payload",
        {"section": section},
    )


def _validate_asr_values(values: dict[str, str]) -> dict[str, str]:
    _require_exact_keys("ASR", values, ASR_SETTING_KEYS)
    disabled = values["asr.provider"] == "disabled"
    if disabled:
        values["asr.external.allow_remote_endpoint"] = "false"
        if not values["asr.external.endpoint"].strip():
            values["asr.external.api_key"] = ""
            return values
    config = {"provider": ASR_PROVIDER_EXTERNAL if disabled else values["asr.provider"], **{
        key.removeprefix("asr.external."): value for key, value in values.items()
        if key.startswith("asr.external.") and key != "asr.external.api_key"
    }}
    try:
        normalized = normalize_asr_task_config(config)
    except ValueError as error:
        raise _invalid_value(str(error)) from error

    if (
        not disabled and _asr_privacy_warning(normalized["endpoint"])
        and not _setting_truthy(values["asr.external.allow_remote_endpoint"])
    ):
        raise ServiceError(
            400,
            "The non-local ASR endpoint has not been explicitly allowed.",
            "security.remote_asr_not_allowed",
        )

    result = dict(values)
    result["asr.provider"] = "disabled" if disabled else normalized["provider"]
    for key in ("endpoint", "model_name", "language", "timestamp_policy", "timeout"):
        result[f"asr.external.{key}"] = str(normalized[key])
    return result


def validate_llm_endpoint(endpoint: str) -> str:
    value = endpoint.strip()
    if not value:
        return ""

    # Use the same URL parser as the outbound client, including for probes.
    if any(c.isspace() or ord(c) < 32 or c in "\\?#" for c in value):
        raise _invalid_value("llm.endpoint must be a plain http/https URL")
    try:
        parts = urlsplit(value)
        parts.port  # Reject invalid port numbers before normalizing the URL.
        parsed = httpx.URL(value)
    except (ValueError, httpx.InvalidURL) as error:
        raise _invalid_value("llm.endpoint must be a valid http/https URL") from error
    if parsed.scheme not in {"http", "https"} or not parsed.host or parsed.port == 0:
        raise _invalid_value("llm.endpoint must be a valid http/https URL")
    if parsed.userinfo or parts.username is not None:
        raise _invalid_value("llm.endpoint must not contain credentials")
    return str(parsed)


def _validate_llm_values(values: dict[str, str]) -> dict[str, str]:
    _require_exact_keys("LLM", values, LLM_SETTING_KEYS)
    endpoint = validate_llm_endpoint(values["llm.endpoint"])

    try:
        timeout = int(values["llm.timeout"])
    except ValueError as error:
        raise _invalid_value("llm.timeout must be an integer") from error
    if timeout < 1 or timeout > 3600:
        raise _invalid_value("llm.timeout must be between 1 and 3600")

    try:
        max_tokens = int(values["llm.max_tokens"])
    except ValueError as error:
        raise _invalid_value("llm.max_tokens must be an integer") from error
    if max_tokens <= 0:
        raise _invalid_value("llm.max_tokens must be greater than 0")

    try:
        temperature = float(values["llm.temperature"])
    except ValueError as error:
        raise _invalid_value("llm.temperature must be a number") from error
    if not math.isfinite(temperature) or temperature < 0 or temperature > 2:
        raise _invalid_value("llm.temperature must be between 0 and 2")

    output_language = values["ai.output_language"]
    if output_language not in {"auto", "zh-CN", "en"}:
        raise _invalid_value("ai.output_language is not supported")
    result = dict(values)
    result["llm.endpoint"] = endpoint
    result["llm.model_name"] = values["llm.model_name"].strip()
    result["llm.timeout"] = values["llm.timeout"].strip()
    result["llm.max_tokens"] = values["llm.max_tokens"].strip()
    result["llm.temperature"] = values["llm.temperature"].strip()
    result["llm.allow_remote_endpoint"] = (
        "true"
        if _setting_truthy(values["llm.allow_remote_endpoint"])
        else "false"
    )
    return result


PREFERENCE_KEYS = frozenset({"scanner.hash_strategy", "ui.activity_center.enabled"})


def _public_setting(row: Setting) -> Setting:
    if row.key.endswith(".api_key"):
        return Setting(
            key=row.key.removesuffix(".api_key") + ".has_api_key",
            value=str(bool(row.value)).lower(),
            updated_at=row.updated_at,
        )
    return row


def list_settings(session: Session, section: str | None = None) -> list[Setting]:
    keys = {"asr": ASR_SETTING_KEYS, "llm": LLM_SETTING_KEYS}.get(section, PREFERENCE_KEYS)
    return [_public_setting(row) for row in session.exec(select(Setting).where(Setting.key.in_(keys)))]


def upsert_setting(session: Session, key: str, value: str) -> Setting:
    if key not in PREFERENCE_KEYS:
        raise _invalid_value("Use the provider settings section")
    if value not in ({"sampled", "full"} if key == "scanner.hash_strategy" else {"true", "false"}):
        raise _invalid_value("Invalid preference")
    row = session.get(Setting, key)
    if row:
        row.value = value
        row.updated_at = now_iso()
    else:
        row = Setting(key=key, value=value)

    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def provider_section(session: Session, section: str) -> dict:
    settings = ProviderSettings.read(session, section)
    keys = ASR_SETTING_KEYS if section == "asr" else LLM_SETTING_KEYS
    return {
        "revision": settings.revision,
        "items": [
            _public_setting(Setting(key=key, value=value, updated_at=settings.timestamps[key]))
            for key, value in settings.values.items() if key in keys
        ],
    }


def update_settings_section(
    session: Session,
    section: str,
    values: dict[str, str],
    *,
    expected_revision: str,
    credential: str = "keep",
    approved_endpoint: str | None = None,
) -> dict:
    if section == "asr":
        normalized_values = _validate_asr_values(values)
    elif section == "llm":
        normalized_values = _validate_llm_values(values)
    else:
        raise ServiceError(404, "Unknown settings section")

    prefix = "llm" if section == "llm" else "asr.external"
    address = prefix + ".endpoint"
    key = prefix + ".api_key"
    endpoint = normalized_values[address]
    remote = _llm_privacy_warning if section == "llm" else _asr_privacy_warning
    if credential == "replace" and (not endpoint or not normalized_values[key]):
        raise _invalid_value("A replacement credential requires an endpoint and value")

    try:
        reserve_writer(session)
        previous = ProviderSettings.read(session, section)
        if previous.revision != expected_revision:
            raise ServiceError(409, "Settings changed in another window. Reload and review.",
                               "settings.conflict")
        consent = prefix + ".allow_remote_endpoint"
        already_approved = (
            previous.values.get(address) == endpoint
            and _setting_truthy(previous.values.get(consent, "false"))
        )
        if endpoint and remote(endpoint) and _setting_truthy(normalized_values[consent]) and not already_approved:
            if not approved_endpoint or validate_llm_endpoint(approved_endpoint).rstrip("/") != endpoint.rstrip("/"):
                raise ServiceError(
                    400, "Confirm the exact remote endpoint", f"security.remote_{section}_not_allowed"
                )
        updated_at = now_iso()
        if credential != "replace":
            keep = credential == "keep" and previous.values.get(address) == endpoint
            normalized_values[key] = previous.values.get(key, "") if keep else ""
        for key, value in normalized_values.items():
            row = session.get(Setting, key)
            if row and row.value == value:
                continue
            if row:
                row.value = value
                row.updated_at = updated_at
            else:
                row = Setting(key=key, value=value, updated_at=updated_at)
            session.add(row)
        session.flush()
        result = provider_section(session, section)
        session.commit()
    except Exception:
        session.rollback()
        raise

    return result
