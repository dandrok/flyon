"""Gemini Transcribe 1 over the Gemini API — the optional cloud engine.

`google-genai` lives in the `flyon[gemini]` extra and is imported on first use, so a default install
keeps the promise the README makes: nothing leaves this machine. Everything the adapter sends is one
segment of `s16le` mono audio, wrapped in the `audio/l16` MIME type the API accepts natively — no
container, no resampling, because flyon already captures in exactly that shape.

The batch model (`gemini-transcribe-1`), not `gemini-transcribe-live-1`: the session loop hands the
engine one VAD-cut segment at a time and appends one immutable line per segment, so the live model's
interim partials would have nowhere to go, while paying twice the per-minute rate and dragging in a
session lifecycle this loop does not need. Costs roughly $0.0032/min (~$0.19/hour); see
`docs/VERIFICATION.md` for what was measured and what was not.
"""

from __future__ import annotations

import base64
import os
from collections.abc import Callable, Sequence
from typing import Any

from flyon.domain.pcm import SAMPLE_RATE
from flyon.ports.transcriber import TranscriberError, Transcription

DEFAULT_MODEL = "gemini-transcribe-1"
INSTALL_HINT = "uv tool install 'flyon[gemini]'"

# Either name works with the Gemini API; the first set wins, so a shell that exports both is not
# ambiguous.
KEY_ENV_VARS = ("GOOGLE_API_KEY", "GEMINI_API_KEY")

# A segment is a few seconds of audio: a request that has not answered in this long has failed, and
# the session survives one failed segment but not one that hangs the capture loop.
DEFAULT_TIMEOUT_S = 20.0

ClientFactory = Callable[[str, float], Any]
"""`(api_key, timeout_s) -> client`. Injected so the contract test needs no key and no network."""


def _import_genai() -> Any:
    try:
        # deliberately lazy: the default install does not have the extra, and must not pay for it
        import google.genai as genai
    except ImportError as exc:  # pragma: no cover - exercised on a machine without the extra
        raise TranscriberError(f"google-genai is not installed — {INSTALL_HINT}") from exc
    return genai


def _resolve_key(explicit: str | None) -> str:
    """The key from the argument, else the environment — an empty key is a clear error up front."""
    if explicit:
        return explicit
    for name in KEY_ENV_VARS:
        value = os.environ.get(name, "").strip()
        if value:
            return value
    raise TranscriberError(
        "no Gemini API key — set GOOGLE_API_KEY in the environment "
        "(the free tier works, but its audio is used to improve Google's products)"
    )


def _default_client(api_key: str, timeout_s: float) -> Any:
    genai = _import_genai()
    return genai.Client(
        api_key=api_key,
        http_options={"api_version": "v1beta", "timeout": int(timeout_s * 1000)},
    )


class GeminiTranscriber:
    """Satisfies `Transcriber`. One client, built once, reused across segments.

    A bare two-letter language code is a valid BCP-47 tag, so `language = "pl"` is passed through as
    `["pl"]`; anything longer (`pt-BR`) is passed through unchanged. An empty language keeps the
    model's own detection, which handles code-switching between Polish and English mid-sentence.
    """

    name = "gemini"
    DEFAULT_MODEL = DEFAULT_MODEL

    def __init__(
        self,
        model: str = DEFAULT_MODEL,
        *,
        api_key: str | None = None,
        language: str = "",
        custom_vocabulary: Sequence[str] = (),
        timeout_s: float = DEFAULT_TIMEOUT_S,
        client_factory: ClientFactory | None = None,
    ) -> None:
        self._model_name = model or DEFAULT_MODEL
        self._language = language.strip()
        self._vocabulary = tuple(term for term in custom_vocabulary if term.strip())
        self._timeout_s = timeout_s
        self._factory = client_factory or _default_client
        # resolved here, not on the first segment: a missing key should stop `flyon listen` before
        # the meeting starts rather than after the first sentence has been lost
        self._api_key = _resolve_key(api_key)
        self._client: Any | None = None

    @property
    def model(self) -> str:
        return self._model_name

    def transcribe(self, pcm: bytes, *, sample_rate: int = SAMPLE_RATE) -> Transcription:
        if not pcm:
            return self._empty()
        if max(pcm) == 0:
            # digitally silent: a request here would buy nothing and invite a hallucinated word
            return self._empty()
        try:
            response = self._client_or_build().interactions.create(
                model=self._model_name,
                input=[
                    {
                        "type": "audio",
                        "data": base64.b64encode(pcm).decode("ascii"),
                        "mime_type": f"audio/l16;rate={sample_rate}",
                    }
                ],
                generation_config={"transcription_config": self._transcription_config()},
            )
            text = (getattr(response, "output_text", "") or "").strip()
        except Exception as exc:  # every API failure is one failed segment
            raise TranscriberError(f"{self._model_name} failed: {exc}") from exc
        return Transcription(text=text, engine=self.name, model=self._model_name)

    def _transcription_config(self) -> dict[str, Any]:
        config: dict[str, Any] = {"language_codes": [self._language] if self._language else []}
        if self._vocabulary:
            config["custom_vocabulary"] = list(self._vocabulary)
        return config

    def _client_or_build(self) -> Any:
        if self._client is None:
            self._client = self._factory(self._api_key, self._timeout_s)
        return self._client

    def _empty(self) -> Transcription:
        return Transcription(text="", engine=self.name, model=self._model_name)
