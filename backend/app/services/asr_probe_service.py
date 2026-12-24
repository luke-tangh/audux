"""User-triggered ASR compatibility check. Never open a library file."""

import math
import struct
import tempfile
import wave
from pathlib import Path

import httpx
from sqlmodel import Session

from ..asr_client import transcribe_external_audio
from ..settings_reader import ProviderSettings
from ..asr_config import get_external_asr_api_key
from ..modules.transcript.admission import validated_payload
from .errors import ServiceError


async def probe_asr(session: Session) -> dict:
    settings = ProviderSettings.read(session, "asr")
    config = validated_payload(settings)["asr"]
    key = get_external_asr_api_key(settings)
    with tempfile.TemporaryDirectory() as folder:
        sample = Path(folder) / "audux-tone.wav"
        with wave.open(str(sample), "wb") as wav:
            wav.setparams((1, 2, 16000, 0, "NONE", ""))
            wav.writeframes(
                b"".join(
                    struct.pack("<h", int(2000 * math.sin(2 * math.pi * 440 * n / 16000)))
                    for n in range(16000)
                )
            )
        try:
            result = await transcribe_external_audio(
                str(sample),
                config["endpoint"],
                config["model_name"],
                api_key=key or None,
                language=config["language"],
                timestamp_policy="preferred",
                timeout=min(config["timeout"], 30),
            )
        except httpx.HTTPStatusError as error:
            status = error.response.status_code
            raise ServiceError(
                502,
                f"ASR HTTP {status}. Check the URL, model and credentials.",
                "asr.probe_http",
                {"status": status},
            ) from error
        except (httpx.HTTPError, ValueError) as error:
            raise ServiceError(
                502, "Check connectivity and verbose_json compatibility.", "asr.probe_failed"
            ) from error
        return {
            "has_segments": any(
                row["text"] and row["end_seconds"] > row["start_seconds"] for row in result["segments"]
            )
        }
