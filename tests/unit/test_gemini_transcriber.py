"""The Gemini adapter: what it sends, what it refuses to send, and how a failure travels.

The contract test proves it behaves like every other engine. These prove the parts that are Gemini's
own: the wire shape the API requires, the segment it never pays for, and the error the session loop
can survive.
"""

from __future__ import annotations

import base64
import struct
from dataclasses import dataclass, field
from typing import Any

import pytest

from flyon.adapters.stt.gemini import DEFAULT_MODEL, GeminiTranscriber
from flyon.ports.transcriber import TranscriberError


def pcm(samples: int, amplitude: float = 0.5) -> bytes:
    value = int(amplitude * 32767)
    return struct.pack(f"<{samples}h", *([value] * samples))


@dataclass
class RecordingClient:
    """Stands in for `genai.Client`: records the request, answers with `text`."""

    text: str = "  Hello there.  "
    calls: list[dict[str, Any]] = field(default_factory=list)
    error: Exception | None = None

    @property
    def interactions(self) -> RecordingClient:
        return self

    def create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return type("Response", (), {"output_text": self.text})()


def build(client: RecordingClient, **kwargs: Any) -> GeminiTranscriber:
    return GeminiTranscriber(
        api_key="stub-key", client_factory=lambda _key, _timeout: client, **kwargs
    )


def test_one_request_per_segment_with_the_wire_shape_the_api_requires() -> None:
    client = RecordingClient()
    result = build(client).transcribe(pcm(320))

    assert result.text == "Hello there."
    assert result.engine == "gemini"
    assert result.model == DEFAULT_MODEL
    (call,) = client.calls
    assert call["model"] == DEFAULT_MODEL
    (part,) = call["input"]
    assert part["type"] == "audio"
    # flyon captures s16le at 16 kHz, and the API takes exactly that: no container, no resampling
    assert part["mime_type"] == "audio/l16;rate=16000"
    assert base64.b64decode(part["data"]) == pcm(320)


def test_a_digitally_silent_segment_is_never_sent() -> None:
    client = RecordingClient()
    result = build(client).transcribe(pcm(320, amplitude=0.0))

    assert result.is_empty
    assert client.calls == []


def test_the_language_flag_reaches_the_transcription_config() -> None:
    client = RecordingClient()
    build(client, language="pl").transcribe(pcm(320))

    (call,) = client.calls
    assert call["generation_config"]["transcription_config"]["language_codes"] == ["pl"]


def test_no_language_keeps_the_models_own_detection() -> None:
    client = RecordingClient()
    build(client).transcribe(pcm(320))

    (call,) = client.calls
    assert call["generation_config"]["transcription_config"]["language_codes"] == []


def test_custom_vocabulary_is_sent_when_configured_and_omitted_when_not() -> None:
    with_terms = RecordingClient()
    build(with_terms, custom_vocabulary=("Stepstone", " ", "B2B")).transcribe(pcm(320))
    (call,) = with_terms.calls
    assert call["generation_config"]["transcription_config"]["custom_vocabulary"] == [
        "Stepstone",
        "B2B",
    ]

    without = RecordingClient()
    build(without).transcribe(pcm(320))
    (plain,) = without.calls
    assert "custom_vocabulary" not in plain["generation_config"]["transcription_config"]


def test_an_api_failure_becomes_the_error_the_session_loop_survives() -> None:
    client = RecordingClient(error=RuntimeError("429 RESOURCE_EXHAUSTED"))

    with pytest.raises(TranscriberError, match="429 RESOURCE_EXHAUSTED"):
        build(client).transcribe(pcm(320))


def test_a_missing_key_fails_before_the_first_segment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    with pytest.raises(TranscriberError, match="GOOGLE_API_KEY"):
        GeminiTranscriber(client_factory=lambda _key, _timeout: RecordingClient())


def test_the_key_comes_from_the_environment_when_not_passed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GOOGLE_API_KEY", "from-env")
    seen: list[tuple[str, float]] = []

    def factory(key: str, timeout: float) -> RecordingClient:
        seen.append((key, timeout))
        return RecordingClient()

    transcriber = GeminiTranscriber(client_factory=factory)
    transcriber.transcribe(pcm(320))

    assert seen and seen[0][0] == "from-env"


def test_a_non_default_model_is_reported_in_every_line() -> None:
    client = RecordingClient()
    result = build(client, model="gemini-transcribe-experimental").transcribe(pcm(320))

    assert result.model == "gemini-transcribe-experimental"
    assert client.calls[0]["model"] == "gemini-transcribe-experimental"
