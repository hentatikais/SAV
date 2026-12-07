# -*- coding: utf-8 -*-
"""
tests/test_stt_service.py — Tests Phase 2 du service STT 100 % local (Option B : faster-whisper).
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from stt_service import (
    AudioValidationError,
    LocalSTTService,
    MAX_AUDIO_BYTES,
    validate_audio_upload,
)


def test_validate_audio_upload_limits_and_formats() -> None:
    assert validate_audio_upload("memo.webm", "audio/webm", 150_000) == ".webm"
    assert validate_audio_upload("note.mp4", "audio/mp4; codecs=mp4a.40.2", 50_000) == ".mp4"

    with pytest.raises(AudioValidationError, match="Format audio"):
        validate_audio_upload("script.exe", "application/octet-stream", 1024)

    with pytest.raises(AudioValidationError, match="vide"):
        validate_audio_upload("memo.webm", "audio/webm", 0)

    with pytest.raises(AudioValidationError, match="trop volumineux"):
        validate_audio_upload("memo.webm", "audio/webm", MAX_AUDIO_BYTES + 1)


def test_local_stt_service_async_mock_faster_whisper(tmp_media_dir: Path) -> None:
    audio_file = tmp_media_dir / "cr_visite.webm"
    audio_file.write_bytes(b"\x1a\x45\xdf\xa3" + b"0" * 512)

    def _mock_whisper(path: str, lang_hint):
        assert Path(path).exists()
        return ("le mecanisme relax est bloque retour usine necessaire", "fr", 14.5)

    svc = LocalSTTService(model_size="medium", compute_type="int8", transcribe_backend=_mock_whisper)
    try:
        res = asyncio.run(svc.transcribe_file(str(audio_file)))
        assert res["transcription_brute"] == "le mecanisme relax est bloque retour usine necessaire"
        assert res["compte_rendu_propose"] == "Le mecanisme relax est bloque retour usine necessaire."
        assert res["langue_detectee"] == "fr"
        assert res["duration_sec"] == 14.5
        assert res["chemin_audio"] == str(audio_file)
    finally:
        svc.shutdown()


def test_local_stt_rejects_overlong_audio(tmp_media_dir: Path) -> None:
    audio_file = tmp_media_dir / "long.webm"
    audio_file.write_bytes(b"FAKEAUDIO" * 20)

    svc = LocalSTTService(transcribe_backend=lambda p, l: ("trop long", "fr", 180.0))
    try:
        with pytest.raises(AudioValidationError, match="Durée audio"):
            asyncio.run(svc.transcribe_file(str(audio_file)))
    finally:
        svc.shutdown()


def test_audit_zero_cloud_stt_calls() -> None:
    """Vérifie qu'aucun appel cloud STT externe (Google, OpenAI, Azure, Deepgram) n'existe dans stt_service.py."""
    src = Path("stt_service.py").read_text(encoding="utf-8").lower()
    for forbidden in ("openai", "googleapis", "speech.googleapis", "deepgram", "assemblyai", "requests.post", "httpx"):
        assert forbidden not in src, f"Référence cloud interdite dans stt_service.py : {forbidden}"
