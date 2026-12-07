# -*- coding: utf-8 -*-
"""
stt_service.py — Service de transcription vocale 100 % LOCAL (Option B : faster-whisper, RG-37).

Contraintes non-négociables (Hard Constraint #10) :
  - Exécution 100 % locale sur le serveur SAV (AUCUN appel à un service cloud externe).
  - Traitement asynchrone dans un `ThreadPoolExecutor` dédié pour ne jamais bloquer
    la boucle d'événements FastAPI / Starlette.
  - Chargement lazy / singleton du modèle `faster-whisper` (`medium` / `large-v3-turbo`, `int8`).
  - Support natif du français technique et de l'arabe tunisien (détection auto ou hint).
  - Validation stricte du fichier audio : taille max 5 Mo, extensions/MIME autorisés, durée max 120 s.
"""

from __future__ import annotations

import asyncio
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Set, Tuple

from models import STTTranscriptionResult, to_decimal


MAX_AUDIO_BYTES = 5 * 1024 * 1024  # 5 Mo (Hard Constraint #10)
MAX_AUDIO_DURATION_SEC = 120.0     # 120 s max
ALLOWED_AUDIO_EXTENSIONS: Set[str] = {".webm", ".mp4", ".m4a", ".ogg", ".wav", ".mp3"}
ALLOWED_AUDIO_MIMES: Set[str] = {
    "audio/webm",
    "audio/mp4",
    "audio/x-m4a",
    "audio/m4a",
    "audio/ogg",
    "audio/wav",
    "audio/x-wav",
    "audio/mpeg",
    "application/octet-stream",
}


class AudioValidationError(ValueError):
    """Levée si le mémo vocal dépasse les limites ou a un format non autorisé."""


class STTUnavailableError(RuntimeError):
    """Levée si `faster-whisper` n'est pas installé sur le serveur."""


STT_PROMPT_FR = (
    "Compte rendu SAV meubles Tunisie : canapé, fauteuil, salon, lit, armoire, table, chaise, "
    "mécanisme relax, tissu, cuir, mousse, bois, charnière, tiroir, réglage sur place, "
    "retour atelier, pièce de rechange, devis."
)
STT_PROMPT_AR_TN = (
    "تقرير خدمة ما بعد البيع أثاث تونسي (دارجة تونسية): صالون، كنابي، فوتاي، بيت نوم، خزانة، "
    "طاولة، كرسي، ميكانيزم، قماش، جلد، موس، لوح، قفل، مجر، تصليح في الدار، رجوع للمعمل، "
    "قطعة غيار، دوفي، ريجلاج، مكسر، مقطع، مبدل."
)
STT_PROMPT_AUTO_TN = (
    "Compte rendu SAV meubles Tunisie (français / دارجة تونسية): canapé, fauteuil, salon, "
    "mécanisme, tissu, mousse, réglage sur place, retour atelier, "
    "صالون، كنابي، فوتاي، تصليح في الدار، رجوع للمعمل، قطعة غيار."
)


def _resolve_language_and_prompt(language_hint: Optional[str]) -> Tuple[Optional[str], str, Optional[str]]:
    """
    Traduit un indice de langue UI (`fr`, `ar-TN`, `ar`, `auto`/None) en :
      - code langue Whisper (`'fr'`, `'ar'`, ou `None` pour détection auto),
      - prompt initial métier SAV meubles (français / dialecte tunisien Derja),
      - étiquette de langue normalisée pour le résultat.
    """
    raw = (language_hint or "").strip()
    low = raw.lower()
    if low in ("ar-tn", "ar_tn", "tn", "derja", "tunisien"):
        return "ar", STT_PROMPT_AR_TN, "ar-TN"
    if low == "ar":
        return "ar", STT_PROMPT_AR_TN, "ar"
    if low in ("fr", "fr-fr", "fr-tn"):
        return "fr", STT_PROMPT_FR, "fr"
    if not low or low == "auto":
        return None, STT_PROMPT_AUTO_TN, None
    return raw, STT_PROMPT_AUTO_TN, raw


def _decode_audio_float32_16k(path: Path, sampling_rate: int = 16000) -> Any:
    """
    Décode tout fichier audio (WAV, WebM, OGG, M4A, MP3, MP4) en tableau NumPy float32 mono 16 kHz.
    Compatible avec PyAV 19+ (qui a supprimé l'argument `metadata_errors` utilisé par faster-whisper 1.2.1).
    """
    import av
    import numpy as np

    chunks = []
    resampler = av.AudioResampler(format="s16", layout="mono", rate=sampling_rate)
    with av.open(str(path), mode="r") as container:
        audio_streams = [s for s in container.streams if s.type == "audio"]
        if not audio_streams:
            raise AudioValidationError(f"Aucune piste audio trouvée dans {path.name}.")
        for frame in container.decode(audio=0):
            for resampled in resampler.resample(frame):
                arr = resampled.to_ndarray()
                if arr.ndim > 1:
                    arr = arr.reshape(-1)
                chunks.append(arr)
        for resampled in resampler.resample(None):
            arr = resampled.to_ndarray()
            if arr.ndim > 1:
                arr = arr.reshape(-1)
            chunks.append(arr)

    if not chunks:
        return np.zeros(0, dtype=np.float32)
    pcm_s16 = np.concatenate(chunks).astype(np.int16, copy=False)
    return pcm_s16.astype(np.float32) / 32768.0


def validate_audio_upload(filename: str, content_type: Optional[str], size_bytes: int) -> str:
    """Valide le nom, le type MIME et la taille d'un mémo vocal avant archivage et transcription."""
    ext = Path(filename or "").suffix.lower()
    if ext not in ALLOWED_AUDIO_EXTENSIONS:
        raise AudioValidationError(
            f"Format audio non supporté ({ext or 'inconnu'}). Autorisés : {', '.join(sorted(ALLOWED_AUDIO_EXTENSIONS))}."
        )
    if content_type:
        base_mime = content_type.split(";")[0].strip().lower()
        if base_mime and base_mime not in ALLOWED_AUDIO_MIMES:
            raise AudioValidationError(f"Type MIME audio non autorisé : {base_mime}")
    if size_bytes <= 0:
        raise AudioValidationError("Le fichier audio est vide.")
    if size_bytes > MAX_AUDIO_BYTES:
        raise AudioValidationError(
            f"Fichier audio trop volumineux ({size_bytes} octets > limite {MAX_AUDIO_BYTES} octets)."
        )
    return ext


def _nettoyer_transcription(texte_brut: str) -> str:
    """Nettoyage léger local (espaces, ponctuation initiale) sans aucun appel externe."""
    cleaned = " ".join((texte_brut or "").split()).strip()
    if cleaned and cleaned[0].islower():
        cleaned = cleaned[0].upper() + cleaned[1:]
    if cleaned and cleaned[-1] not in ".!?":
        cleaned += "."
    return cleaned


class LocalSTTService:
    """
    Moteur Speech-to-Text 100 % local basé sur `faster-whisper` exécuté dans un pool de threads dédié.
    Un `transcribe_backend` injectable permet les tests unitaires déterministes sans charger de poids GPU/CPU.
    """

    def __init__(
        self,
        model_size: Optional[str] = None,
        device: Optional[str] = None,
        compute_type: Optional[str] = None,
        max_workers: int = 2,
        ollama_model: Optional[str] = None,
        transcribe_backend: Optional[Callable[[str, Optional[str]], Tuple[str, str, float]]] = None,
    ) -> None:
        self.model_size = model_size or os.environ.get("SAV_STT_MODEL", "large-v3-turbo").strip() or "large-v3-turbo"
        self.device = device or os.environ.get("SAV_STT_DEVICE", "auto").strip() or "auto"
        self.compute_type = compute_type or os.environ.get("SAV_STT_COMPUTE_TYPE", "int8").strip() or "int8"
        self.ollama_model = ollama_model
        self._executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="sav-stt")
        self._model: Any = None
        self._model_lock = threading.Lock()
        self._custom_backend = transcribe_backend

    def _reformuler_ollama_local(self, texte_brut: str) -> Tuple[str, bool]:
        """Reformulation optionnelle 100 % locale via Ollama (`127.0.0.1:11434`, Phase 3)."""
        if not self.ollama_model or not texte_brut.strip():
            return _nettoyer_transcription(texte_brut), False
        import json
        import urllib.request

        payload = json.dumps(
            {
                "model": self.ollama_model,
                "prompt": (
                    "Reformule brièvement ce compte-rendu technique SAV en français professionnel clair "
                    "(sans inventer d'information) :\n" + texte_brut
                ),
                "stream": False,
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            "http://127.0.0.1:11434/api/generate",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                out = (data.get("response") or "").strip()
                if out:
                    return out, True
        except Exception:
            pass
        return _nettoyer_transcription(texte_brut), False

    def _get_model(self) -> Any:
        if self._model is None:
            with self._model_lock:
                if self._model is None:
                    try:
                        from faster_whisper import WhisperModel  # type: ignore
                    except ImportError as exc:
                        raise STTUnavailableError(
                            "Le package `faster-whisper` n'est pas installé sur ce serveur. "
                            "Exécutez `pip install faster-whisper` et vérifiez que `ffmpeg` est dans le PATH."
                        ) from exc
                    self._model = WhisperModel(
                        self.model_size,
                        device=self.device,
                        compute_type=self.compute_type,
                    )
        return self._model

    def preload_in_background(self, logger: Optional[Any] = None) -> Optional[threading.Thread]:
        """
        Précharge (ou télécharge au 1er lancement) le modèle `faster-whisper` en arrière-plan
        sans bloquer le démarrage du serveur. Désactivable via `SAV_STT_PRELOAD=0`.
        """
        if self._custom_backend is not None:
            return None
        if os.environ.get("SAV_STT_PRELOAD", "1").strip().lower() in ("0", "false", "no", "off"):
            return None

        def _worker() -> None:
            import time

            t0 = time.monotonic()
            if logger is not None:
                logger.info(
                    "Préchargement STT en arrière-plan : faster-whisper (%s, %s, %s)...",
                    self.model_size,
                    self.device,
                    self.compute_type,
                )
            try:
                self._get_model()
                dt = time.monotonic() - t0
                if logger is not None:
                    logger.info(
                        "Modèle STT faster-whisper (%s) prêt en RAM (%.1f s).",
                        self.model_size,
                        dt,
                    )
            except Exception as exc:
                if logger is not None:
                    logger.warning(
                        "Préchargement STT différé (%s) : %s",
                        self.model_size,
                        exc,
                    )

        th = threading.Thread(target=_worker, name="sav-stt-preload", daemon=True)
        th.start()
        return th

    def _transcribe_sync(self, audio_path: str, language_hint: Optional[str] = None) -> STTTranscriptionResult:
        path = Path(audio_path)
        if not path.exists() or not path.is_file():
            raise AudioValidationError(f"Fichier audio introuvable : {audio_path}")

        size = path.stat().st_size
        validate_audio_upload(path.name, None, size)

        if self._custom_backend is not None:
            texte_brut, langue, duration = self._custom_backend(str(path), language_hint)
        else:
            model = self._get_model()
            audio_input = _decode_audio_float32_16k(path)
            whisper_lang, initial_prompt, display_lang = _resolve_language_and_prompt(language_hint)
            segments, info = model.transcribe(
                audio_input,
                language=whisper_lang,
                initial_prompt=initial_prompt,
                beam_size=5,
                vad_filter=True,
            )
            texte_brut = " ".join(seg.text.strip() for seg in segments if seg.text).strip()
            langue = display_lang or getattr(info, "language", None) or "fr"
            duration = float(getattr(info, "duration", 0.0) or 0.0)

        if duration > MAX_AUDIO_DURATION_SEC:
            raise AudioValidationError(
                f"Durée audio ({duration:.1f} s) supérieure à la limite autorisée ({MAX_AUDIO_DURATION_SEC:.0f} s)."
            )

        texte_propre, reformule = self._reformuler_ollama_local(texte_brut)
        return STTTranscriptionResult(
            texte_brut=texte_brut,
            texte_propre=texte_propre,
            chemin_audio=str(path),
            langue_detectee=langue,
            duree_secondes=to_decimal(f"{duration:.2f}", "0.01"),
            modele_stt=f"faster-whisper:{self.model_size}",
            reformule_llm=reformule,
        )

    async def transcribe_file(
        self,
        audio_path: str,
        language_hint: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Transcrit un fichier audio localement sans jamais bloquer la boucle d'événements ASGI.
        Retourne le contrat dictionnaire §4.3 AGENTS.md.
        """
        loop = asyncio.get_running_loop()
        result: STTTranscriptionResult = await loop.run_in_executor(
            self._executor,
            self._transcribe_sync,
            audio_path,
            language_hint,
        )
        return {
            "transcription_brute": result.texte_brut,
            "compte_rendu_propose": result.texte_propre,
            "langue_detectee": result.langue_detectee,
            "duration_sec": float(result.duree_secondes),
            "chemin_audio": result.chemin_audio,
            "modele_stt": result.modele_stt,
            "result": result,
        }

    def shutdown(self) -> None:
        self._executor.shutdown(wait=False)


_SHARED_STT_LOCK = threading.Lock()
_SHARED_STT_INSTANCE: Optional[LocalSTTService] = None


def get_shared_stt_service() -> LocalSTTService:
    """Retourne un singleton thread-safe de `LocalSTTService` pour éviter de recharger Whisper en RAM."""
    global _SHARED_STT_INSTANCE
    if _SHARED_STT_INSTANCE is None:
        with _SHARED_STT_LOCK:
            if _SHARED_STT_INSTANCE is None:
                _SHARED_STT_INSTANCE = LocalSTTService()
    return _SHARED_STT_INSTANCE
