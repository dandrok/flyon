"""Wiring: configuration and flags turned into the adapters the CLI actually gets."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from flyon.app import wiring
from flyon.app.config import load_settings
from flyon.app.wiring import open_capturer, open_notes_provider, open_transcriber
from flyon.ports.transcriber import TranscriberError


@pytest.fixture()
def settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> object:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    return load_settings(data_dir=tmp_path / "data", cache_dir=tmp_path / "cache")


@pytest.fixture(autouse=True)
def _no_real_import(monkeypatch: pytest.MonkeyPatch) -> None:
    """The engine's eager import is the point of `open_transcriber`, not the thing under test here.

    CI installs the package without the `stt` extra, so importing `faster_whisper` for real would
    make these tests pass locally (extra installed) and fail on the PR — which is what happened.
    """
    monkeypatch.setattr(wiring, "_import_faster_whisper", lambda: None)


def test_the_language_flag_reaches_the_engine(settings: object) -> None:
    # AC-52: --language pl overrides the config for one meeting
    transcriber = open_transcriber(settings, "faster-whisper", "pl")  # type: ignore[arg-type]

    assert transcriber.language == "pl"


def test_without_a_flag_the_configured_language_is_used(settings: object) -> None:
    # AC-52
    transcriber = open_transcriber(settings)  # type: ignore[arg-type]

    assert transcriber.language is None  # empty config = detect once, then pin


def test_a_wav_source_needs_a_file(settings: object) -> None:
    # AC-51: a bare `wav:` is a typo, and says so before anything opens
    with pytest.raises(ValueError, match="needs a file"):
        open_capturer("wav:")


def test_an_unknown_source_lists_the_choices() -> None:
    with pytest.raises(ValueError, match="wav:<file>"):
        open_capturer("microphone")


def test_no_notes_provider_means_no_network_call(settings: object) -> None:
    # AC-48
    with pytest.raises(ValueError, match="no notes provider configured"):
        open_notes_provider(settings)  # type: ignore[arg-type]


def test_a_missing_gemini_extra_is_one_error_before_the_meeting_not_one_per_segment(
    settings: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The extra check runs before the key check, so an install problem names the install."""
    monkeypatch.setitem(sys.modules, "google.genai", None)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    with pytest.raises(TranscriberError, match=r"flyon\[gemini\]"):
        open_transcriber(settings, "gemini")  # type: ignore[arg-type]


def test_the_gemini_engine_without_a_key_says_which_variable_to_set(
    settings: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(wiring, "_import_genai", lambda: None)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    with pytest.raises(TranscriberError, match="GOOGLE_API_KEY"):
        open_transcriber(settings, "gemini")  # type: ignore[arg-type]


def test_the_gemini_engine_never_reuses_a_local_model_name(
    settings: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`model = "small"` is a Whisper name; sending it to the API would be a 404 with no cause."""
    monkeypatch.setattr(wiring, "_import_genai", lambda: None)
    monkeypatch.setenv("GOOGLE_API_KEY", "stub-key")

    transcriber = open_transcriber(settings, "gemini")  # type: ignore[arg-type]

    assert transcriber.model.startswith("gemini-")
