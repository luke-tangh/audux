"""Worker adapters. Resolve settings locally and keep credentials out of task snapshots."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TypeVar

from fastapi import HTTPException
from sqlmodel import Session

from . import db
from .ai_client import call_openai_compatible_chat, probe_openai_compatible_capabilities
from .asr_client import transcribe_external_audio
from .asr_config import (
    ASR_PROVIDER_EXTERNAL,
    check_asr_destination,
    get_external_asr_api_key,
)
from .local_security import ensure_asr_endpoint_allowed, ensure_llm_endpoint_allowed
from .providers import ASRProvider, LLMCapabilities
from .services.errors import ServiceError
from .services.external_asr_service import (
    ExternalAsrCanceled,
    transcribe_external_audio_chunked,
)
from .services.transcript_format_service import format_transcription_result
from .settings_reader import (
    ProviderSettings,
    get_setting,
    get_setting_float,
    get_setting_int,
)
from .task_runtime import TaskCanceled, run_blocking

T = TypeVar("T")


def _authorize(
    session: ProviderSettings,
    endpoint: str,
    validator: Callable[[ProviderSettings, str], str | None],
) -> None:
    try:
        validator(session, endpoint)
    except HTTPException as exc:
        detail: object = exc.detail
        if not isinstance(detail, dict):
            raise ServiceError(exc.status_code, str(detail)) from exc
        raise ServiceError(
            exc.status_code, detail["fallback"], detail["code"], detail.get("params")
        ) from exc


async def _cancelable(request: Awaitable[T], canceled: Callable[[], bool]) -> T:
    pending = asyncio.ensure_future(request)
    try:
        while not pending.done():
            done, _ = await asyncio.wait([pending], timeout=0.5)
            if not done and await run_blocking(canceled):
                raise TaskCanceled()
        return pending.result()
    finally:
        if not pending.done():
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)


@dataclass
class ChatProvider:
    endpoint: str
    model_name: str
    api_key: str | None = field(repr=False)
    timeout: int
    max_tokens: int
    temperature: float
    canceled: Callable[[], bool]
    revision: str = ""
    capabilities: LLMCapabilities = LLMCapabilities()
    name: str = "openai-compatible"

    @classmethod
    def load(
        cls,
        session: Session,
        canceled: Callable[[], bool],
        *,
        domain: str = "ai",
        budget: int | None = None,
        default_tokens: int = 800,
        expected_revision: str | None = None,
    ) -> "ChatProvider":
        settings = ProviderSettings.read(session, "llm")
        if expected_revision is not None:
            settings.require(expected_revision)
        endpoint = get_setting(settings, "llm.endpoint")
        model = get_setting(settings, "llm.model_name")
        if not endpoint or not model:
            code = (
                "ai.not_configured"
                if domain == "ai"
                else f"{domain}.llm_not_configured"
            )
            raise ServiceError(
                400, "LLM endpoint or model_name is not configured", code
            )
        _authorize(settings, endpoint, ensure_llm_endpoint_allowed)
        tokens = get_setting_int(settings, "llm.max_tokens", default_tokens)
        return cls(
            endpoint,
            model,
            get_setting(settings, "llm.api_key") or None,
            get_setting_int(settings, "llm.timeout", 60),
            min(tokens, budget) if budget is not None else tokens,
            get_setting_float(settings, "llm.temperature", 0.2),
            canceled,
            revision=settings.revision,
        )

    def _check(self, validate_input: Callable[[Session], None] | None = None) -> None:
        if self.canceled():
            raise TaskCanceled()
        with Session(db.engine) as session:
            settings = ProviderSettings.read(session, "llm")
            _authorize(settings, self.endpoint, ensure_llm_endpoint_allowed)
            if self.revision:
                settings.require(self.revision)
            if (
                get_setting(settings, "llm.endpoint") != self.endpoint
                or get_setting(settings, "llm.model_name") != self.model_name
            ):
                raise ServiceError(
                    409, "Provider changed during execution", "ai.provider_changed"
                )
            if validate_input:
                with session.connection().begin_nested():
                    validate_input(session)

    async def probe(self) -> LLMCapabilities:
        await run_blocking(self._check)
        self.capabilities = await _cancelable(
            probe_openai_compatible_capabilities(
                self.endpoint, self.model_name, self.api_key, min(self.timeout, 30)
            ),
            self.canceled,
        )
        return self.capabilities

    async def complete(
        self, messages: list[dict], *, tools: list[dict] | None = None,
        validate_input: Callable[[Session], None] | None = None,
    ) -> dict:
        if tools and not self.capabilities.agent_execution:
            raise ServiceError(
                409,
                "The configured model does not support tool calling",
                "agent.tool_calling_unsupported",
            )
        await run_blocking(self._check, validate_input)
        return await _cancelable(
            call_openai_compatible_chat(
                endpoint=self.endpoint,
                model_name=self.model_name,
                api_key=self.api_key,
                timeout=self.timeout,
                max_tokens=self.max_tokens,
                temperature=self.temperature,
                messages=messages,
                tools=tools or None,
                tool_choice="auto" if tools else None,
            ),
            self.canceled,
        )


def _external_key(endpoint: str, revision: str | None = None) -> str:
    with Session(db.engine) as session:
        settings = ProviderSettings.read(session, "asr")
        check_asr_destination(settings, endpoint)
        _authorize(settings, endpoint, ensure_asr_endpoint_allowed)
        if revision:
            settings.require(revision)
        return get_external_asr_api_key(settings)


@dataclass
class TranscriptionProvider:
    name: str
    canceled: Callable[[], bool]

    async def transcribe(self, audio_path: str, *, config: dict) -> dict:
        if await run_blocking(self.canceled):
            raise TaskCanceled()
        try:
            if self.name != ASR_PROVIDER_EXTERNAL:
                raise ServiceError(
                    409,
                    "Create a new task using an external ASR service",
                    "asr.retired",
                )
            key = await run_blocking(
                _external_key, config["endpoint"], config.get("provider_revision")
            )
            params = dict(
                file_path=audio_path,
                endpoint=config["endpoint"],
                model_name=config["model_name"],
                api_key=key or None,
                language=config["language"],
                timestamp_policy=config["timestamp_policy"],
                timeout=config["timeout"],
            )
            if config["chunking_enabled"]:
                return await transcribe_external_audio_chunked(
                    **params,
                    maximum_seconds=config["chunk_seconds"],
                    overlap_seconds=config["chunk_overlap_seconds"],
                    chunk_concurrency=config["chunk_concurrency"],
                    prefer_silence=config["prefer_silence"],
                    vad_threshold=config["vad_threshold"],
                    minimum_silence_ms=config["minimum_silence_ms"],
                    formatting_enabled=config["formatting_enabled"],
                    case_glossary=config["case_glossary"],
                    is_canceled=self.canceled,
                    authorize_upload=lambda: run_blocking(
                        _external_key,
                        config["endpoint"],
                        config.get("provider_revision"),
                    ),
                )
            result = await _cancelable(
                transcribe_external_audio(**params), self.canceled
            )
            if config["formatting_enabled"]:
                return format_transcription_result(
                    result, custom_glossary=config["case_glossary"]
                )
            return result
        except ExternalAsrCanceled as error:
            raise TaskCanceled() from error


def transcription_provider(config: dict, canceled: Callable[[], bool]) -> ASRProvider:
    return TranscriptionProvider(config["provider"], canceled)
