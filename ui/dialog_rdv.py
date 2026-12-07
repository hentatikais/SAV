# -*- coding: utf-8 -*-
"""
ui/dialog_rdv.py — Planification de RDV (RG-26) & consultation du Compte-Rendu Mobile (constats,
transcription audio faster-whisper, signature client et écoute du mémo `AUDIO_CR`).
"""

from __future__ import annotations

import json
import os
import urllib.request
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from PySide6.QtCore import QDateTime, QThreadPool, QUrl
from PySide6.QtMultimedia import (
    QAudioInput,
    QMediaCaptureSession,
    QMediaDevices,
    QMediaFormat,
    QMediaRecorder,
)
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateTimeEdit,
    QDialog,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from models import CanalSaisie, RoleUtilisateur, SAVPieceJointe, SAVReclamation, SAVRendezVous, SAVUtilisateur, StatutRdv, TypePieceJointe, TypeRdv
from sav_database import SAVDatabase, ScheduleConflictError
from sav_security import create_access_token
from ui.workers import AsyncWorker


CONSTATS_EXCLUSIFS: Dict[str, str] = {
    "Réglage effectué sur place": "Retour atelier indispensable",
    "Retour atelier indispensable": "Réglage effectué sur place",
}


class DialogRDV(QDialog):
    """Dialogue d'agenda technicien + saisie/lecture du retour terrain (constats rapides, CR, audio)."""

    def __init__(
        self,
        db: SAVDatabase,
        reclamation: SAVReclamation,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.db = db
        self.reclamation = reclamation
        self.constat_decision: Optional[str] = None
        self.setWindowTitle(f"Rendez-vous & Constats Rapides — {reclamation.numero_dossier}")
        self.resize(740, 620)
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)

        # Planification nouveau RDV
        grp_new = QGroupBox("Planifier un rendez-vous (contrôle de conflit RG-26)")
        form = QFormLayout(grp_new)
        self.cmb_type = QComboBox()
        for t in TypeRdv:
            self.cmb_type.addItem(t.value, t)
        self.cmb_agent = QComboBox()
        for ag in self.db.lister_agents():
            self.cmb_agent.addItem(f"{ag.nom_complet} ({ag.specialite})", ag.id_agent)
        if self.reclamation.id_agent_affecte is not None:
            idx_ag = self.cmb_agent.findData(self.reclamation.id_agent_affecte)
            if idx_ag >= 0:
                self.cmb_agent.setCurrentIndex(idx_ag)
        now_qt = QDateTime.currentDateTime()
        self.dt_debut = QDateTimeEdit(now_qt.addSecs(2 * 3600))
        self.dt_fin = QDateTimeEdit(now_qt.addSecs(4 * 3600))
        btn_plan = QPushButton("Planifier ce RDV")
        btn_plan.clicked.connect(self._planifier)

        form.addRow("Type :", self.cmb_type)
        form.addRow("Technicien :", self.cmb_agent)
        form.addRow("Début :", self.dt_debut)
        form.addRow("Fin :", self.dt_fin)
        form.addRow("", btn_plan)
        self.cmb_agent.currentIndexChanged.connect(self._ajuster_creneau_libre)
        self._ajuster_creneau_libre()
        root.addWidget(grp_new)

        # Constats rapides 1-clic (Desktop) avec exclusion mutuelle
        grp_constats = QGroupBox("Constats rapides (1 clic)")
        grid_c = QGridLayout(grp_constats)
        self._chk_constats: Dict[str, QCheckBox] = {}
        constats_ref = self.db.lister_constats_rapides(actifs_seulement=True)
        for idx, c in enumerate(constats_ref):
            chk = QCheckBox(c.libelle)
            chk.toggled.connect(lambda checked, lib=c.libelle: self._on_constat_toggled(lib, checked))
            self._chk_constats[c.libelle] = chk
            grid_c.addWidget(chk, idx // 2, idx % 2)
        root.addWidget(grp_constats)

        # Saisie / Consultation compte-rendu terrain & audio
        grp_cr = QGroupBox("Compte-rendu d'intervention & audio terrain")
        lay_cr = QVBoxLayout(grp_cr)
        self.lbl_meta_rdv = QLabel("Aucun rendez-vous enregistré pour ce dossier.")
        self.lbl_meta_rdv.setStyleSheet("color: #475569; font-size: 9pt;")
        lay_cr.addWidget(self.lbl_meta_rdv)

        self.txt_cr_edit = QTextEdit()
        self.txt_cr_edit.setPlaceholderText("Saisir ou compléter le compte-rendu d'intervention...")
        lay_cr.addWidget(self.txt_cr_edit, 1)

        self.lbl_audio_status = QLabel("")
        self.lbl_audio_status.setStyleSheet("color: #475569; font-size: 9pt;")
        self.lbl_audio_status.setVisible(False)
        lay_cr.addWidget(self.lbl_audio_status)

        hl_audio = QHBoxLayout()
        self.lbl_sig = QLabel("Signature client : aucune")
        self.btn_rec_audio = QPushButton("🎙 Dicter (micro)")
        self.btn_rec_audio.setProperty("secondary", True)
        self.btn_rec_audio.setToolTip("Enregistrer un mémo vocal via le micro Windows et transcrire localement (faster-whisper)")
        self.cmb_stt_lang = QComboBox()
        self.cmb_stt_lang.setToolTip("Langue de dictée vocale (Whisper local)")
        self.cmb_stt_lang.addItem("🇹🇳 Tunisien / Arabe", "ar-TN")
        self.cmb_stt_lang.addItem("🇫🇷 Français", "fr")
        self.cmb_stt_lang.addItem("🌐 Auto (FR / TN)", None)
        self.cmb_stt_lang.setMaximumWidth(165)

        self.btn_rec_audio.clicked.connect(self._toggle_record_audio)
        self.btn_play_audio = QPushButton("🔊 Écouter (AUDIO_CR)")
        self.btn_play_audio.setProperty("secondary", True)
        self.btn_play_audio.setEnabled(False)
        self.btn_play_audio.clicked.connect(self._open_audio)
        btn_save_cr = QPushButton("💾 Enregistrer constats & CR")
        btn_save_cr.clicked.connect(self._enregistrer_cr)
        hl_audio.addWidget(self.lbl_sig)
        hl_audio.addStretch()
        hl_audio.addWidget(self.cmb_stt_lang)
        hl_audio.addWidget(self.btn_rec_audio)
        hl_audio.addWidget(self.btn_play_audio)
        hl_audio.addWidget(btn_save_cr)
        lay_cr.addLayout(hl_audio)
        root.addWidget(grp_cr, 1)

        self._audio_path: Optional[str] = None
        self._recording: bool = False
        self._pending_audio_path: Optional[Path] = None
        self._capture_session: Optional[QMediaCaptureSession] = None
        self._audio_input: Optional[QAudioInput] = None
        self._media_recorder: Optional[QMediaRecorder] = None
        self._pool = QThreadPool.globalInstance()
        self._active_workers: set[AsyncWorker] = set()
        self._load_latest_rdv()

    def _on_constat_toggled(self, libelle: str, checked: bool) -> None:
        if not checked:
            return
        oppose = CONSTATS_EXCLUSIFS.get(libelle)
        if oppose and oppose in self._chk_constats:
            chk_opp = self._chk_constats[oppose]
            if chk_opp.isChecked():
                chk_opp.blockSignals(True)
                chk_opp.setChecked(False)
                chk_opp.blockSignals(False)

    def _selected_constats(self) -> List[str]:
        return [lib for lib, chk in self._chk_constats.items() if chk.isChecked()]

    def _load_latest_rdv(self) -> None:
        if not self.reclamation.rendez_vous:
            self.lbl_meta_rdv.setText("Aucun rendez-vous enregistré — cochez vos constats ci-dessus pour enregistrer un CR.")
            return
        last = self.reclamation.rendez_vous[-1]
        self.lbl_meta_rdv.setText(
            f"Dernier RDV : {last.type_rdv.value} | Statut : {last.statut_rdv.value} | Canal : {last.canal_saisie.value}"
        )
        coches = set(last.constats_rapides or [])
        for lib, chk in self._chk_constats.items():
            chk.blockSignals(True)
            chk.setChecked(lib in coches)
            chk.blockSignals(False)
        cr_text = last.compte_rendu or ""
        if last.compte_rendu_transcription_brute and last.compte_rendu_transcription_brute not in cr_text:
            cr_text = (cr_text + "\n\n[Transcription brute]\n" + last.compte_rendu_transcription_brute).strip()
        self.txt_cr_edit.setPlainText(cr_text)
        if last.signature_client_chemin:
            self.lbl_sig.setText(f"Signature client : {Path(last.signature_client_chemin).name}")
        if last.chemin_audio_cr and Path(last.chemin_audio_cr).exists():
            self._audio_path = last.chemin_audio_cr
            self.btn_play_audio.setEnabled(True)

    def _enregistrer_cr(self) -> None:
        if self.reclamation.id_reclamation is None:
            return
        constats = self._selected_constats()
        is_reglage = "Réglage effectué sur place" in constats
        is_retour = "Retour atelier indispensable" in constats
        if not is_reglage and not is_retour:
            QMessageBox.warning(
                self,
                "Option obligatoire",
                "Vous devez obligatoirement sélectionner l'une des deux options :\n"
                "• « Réglage effectué sur place » (→ génère un BL-SAV-)\n"
                "• « Retour atelier indispensable » (→ génère un BR- ou planification d'enlèvement)",
            )
            return
        self.constat_decision: Optional[str] = "REGLAGE_SUR_PLACE" if is_reglage else "RETOUR_ATELIER"
        cr = self.txt_cr_edit.toPlainText().strip()
        self.db.enregistrer_cr_visite(
            id_reclamation=self.reclamation.id_reclamation,
            id_agent=self.cmb_agent.currentData() or self.reclamation.id_agent_affecte,
            statut_rdv=StatutRdv.REALISE,
            constats_rapides=constats,
            compte_rendu=cr,
            canal_saisie=CanalSaisie.DESKTOP,
        )
        maj = self.db.get_reclamation(self.reclamation.id_reclamation)
        if maj is not None:
            self.reclamation = maj
        suite_txt = (
            "→ Clôture & Bon de Livraison (BL-SAV-) pré-sélectionné dans le Wizard."
            if is_reglage
            else "→ Bon de Retour (BR-) / Planification enlèvement pré-sélectionné dans le Wizard."
        )
        QMessageBox.information(
            self,
            "Constats enregistrés",
            f"{len(constats)} constat(s) rapide(s) enregistré(s).\n{suite_txt}",
        )
        self.accept()

    def _open_audio(self) -> None:
        if self._audio_path and os.name == "nt":
            os.startfile(self._audio_path)  # type: ignore[attr-defined]

    def _set_audio_status(self, msg: str, color: str = "#475569") -> None:
        self.lbl_audio_status.setText(msg)
        self.lbl_audio_status.setStyleSheet(f"color: {color}; font-size: 9pt; font-weight: 600;")
        self.lbl_audio_status.setVisible(bool(msg))

    def _toggle_record_audio(self) -> None:
        if self.reclamation.id_reclamation is None:
            return
        if not self._recording:
            default_dev = QMediaDevices.defaultAudioInput()
            if default_dev.isNull():
                QMessageBox.warning(
                    self,
                    "Microphone introuvable",
                    "Aucun microphone Windows n'est détecté sur ce poste.",
                )
                return
            audio_dir = Path("media/audio")
            audio_dir.mkdir(parents=True, exist_ok=True)
            out_path = (audio_dir / f"cr_{self.reclamation.id_reclamation}_{uuid.uuid4().hex[:8]}.wav").resolve()
            self._pending_audio_path = out_path

            self._capture_session = QMediaCaptureSession(self)
            self._audio_input = QAudioInput(default_dev, self)
            self._media_recorder = QMediaRecorder(self)
            fmt = QMediaFormat(QMediaFormat.FileFormat.Wave)
            fmt.setAudioCodec(QMediaFormat.AudioCodec.Wave)
            self._media_recorder.setMediaFormat(fmt)
            self._media_recorder.setOutputLocation(QUrl.fromLocalFile(str(out_path)))
            self._capture_session.setAudioInput(self._audio_input)
            self._capture_session.setRecorder(self._media_recorder)
            self._media_recorder.recorderStateChanged.connect(self._on_recorder_state_changed)
            self._media_recorder.errorOccurred.connect(self._on_recorder_error)

            self._recording = True
            self.btn_rec_audio.setText("⏹ Arrêter & transcrire")
            self._set_audio_status("🎙 Enregistrement micro en cours... parlez puis cliquez sur Arrêter.", "#B45309")
            self._media_recorder.record()
        else:
            self._recording = False
            self.btn_rec_audio.setText("🎙 Dicter (micro)")
            self.btn_rec_audio.setEnabled(False)
            self._set_audio_status("⏳ Finalisation & transcription locale en cours...", "#1E3A5F")
            if self._media_recorder is not None:
                self._media_recorder.stop()

    def _on_recorder_error(self, _error: Any, error_string: str) -> None:
        self._recording = False
        self.btn_rec_audio.setText("🎙 Dicter (micro)")
        self.btn_rec_audio.setEnabled(True)
        self._set_audio_status(f"Erreur microphone : {error_string}", "#B91C1C")

    def _on_recorder_state_changed(self, state: Any) -> None:
        if state != QMediaRecorder.RecorderState.StoppedState:
            return
        if self._recording:
            return
        path = self._pending_audio_path
        self._pending_audio_path = None
        if path is None or not path.exists() or path.stat().st_size == 0:
            self.btn_rec_audio.setEnabled(True)
            self._set_audio_status("Enregistrement trop court (audio vide).", "#B45309")
            return
        lang_hint = self.cmb_stt_lang.currentData()
        worker = AsyncWorker(self._transcrire_audio_local, path, self.reclamation.id_reclamation, lang_hint)
        self._active_workers.add(worker)
        worker.signals.finished.connect(lambda res, w=worker: self._on_transcription_done(res, w))
        worker.signals.error.connect(lambda exc, w=worker, p=path: self._on_transcription_error(exc, p, w))
        self._pool.start(worker)

    def _transcrire_audio_local(
        self,
        audio_path: Path,
        id_rec: Optional[int],
        language_hint: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Transcrit l'audio localement via le singleton `LocalSTTService` ou fallback sur `127.0.0.1:8000`."""
        # 1. Essai direct in-process (modèle Whisper mis en cache en RAM via singleton)
        try:
            from stt_service import get_shared_stt_service

            stt = get_shared_stt_service()
            res = stt._transcribe_sync(str(audio_path), language_hint=language_hint)
            return {
                "texte_brut": res.texte_brut,
                "texte_propre": res.texte_propre,
                "langue": res.langue_detectee,
                "duree": float(res.duree_secondes),
                "audio_path": str(audio_path),
                "deja_archive": False,
            }
        except Exception as local_exc:
            # 2. Fallback sur le serveur local 127.0.0.1:8000 (mode compilé SAV_Desktop.exe sans faster_whisper)
            if id_rec is None:
                raise local_exc
            token = create_access_token(
                SAVUtilisateur(
                    id_utilisateur=0,
                    login="desktop_stt",
                    nom_complet="Bureau SAV",
                    role=RoleUtilisateur.RESPONSABLE_SAV,
                    mot_de_passe_hash="",
                    id_agent=None,
                )
            )
            boundary = f"----SAVDesktopBoundary{uuid.uuid4().hex}"
            raw_audio = audio_path.read_bytes()
            parts: List[bytes] = []
            if language_hint:
                parts.append(
                    (
                        f"--{boundary}\r\n"
                        f'Content-Disposition: form-data; name="language_hint"\r\n\r\n'
                        f"{language_hint}\r\n"
                    ).encode("utf-8")
                )
            parts.append(
                (
                    f"--{boundary}\r\n"
                    f'Content-Disposition: form-data; name="audio"; filename="{audio_path.name}"\r\n'
                    f"Content-Type: audio/wav\r\n\r\n"
                ).encode("utf-8")
                + raw_audio
                + f"\r\n--{boundary}--\r\n".encode("utf-8")
            )
            body = b"".join(parts)
            from db_backend import load_db_config

            srv_base = load_db_config().media_server_url.rstrip("/") or "http://127.0.0.1:8000"
            req = urllib.request.Request(
                f"{srv_base}/api/visites/{id_rec}/audio-cr",
                data=body,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": f"multipart/form-data; boundary={boundary}",
                },
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=120) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
                return {
                    "texte_brut": payload.get("transcription_brute") or "",
                    "texte_propre": payload.get("compte_rendu_propose") or "",
                    "langue": payload.get("langue_detectee") or "fr",
                    "duree": float(payload.get("duration_sec") or 0.0),
                    "audio_path": str(audio_path),
                    "deja_archive": True,
                }
            except Exception as srv_exc:
                raise RuntimeError(
                    f"Transcription locale indisponible ({local_exc}) et serveur {srv_base} injoignable ({srv_exc})."
                ) from srv_exc

    def _on_transcription_done(self, res: Dict[str, Any], worker: Optional[AsyncWorker] = None) -> None:
        if worker is not None:
            self._active_workers.discard(worker)
        self.btn_rec_audio.setEnabled(True)
        audio_path = str(res.get("audio_path") or "")
        if audio_path and Path(audio_path).exists():
            self._audio_path = audio_path
            self.btn_play_audio.setEnabled(True)
            if not res.get("deja_archive") and self.reclamation.id_reclamation is not None:
                self.db.ajouter_piece_jointe(
                    SAVPieceJointe(
                        id_reclamation=self.reclamation.id_reclamation,
                        type_piece=TypePieceJointe.AUDIO_CR,
                        chemin_fichier=audio_path,
                        nom_original=Path(audio_path).name,
                        ajoute_par="desktop",
                    )
                )
        added = str(res.get("texte_propre") or res.get("texte_brut") or "").strip()
        if added:
            prev = self.txt_cr_edit.toPlainText().strip()
            self.txt_cr_edit.setPlainText(f"{prev}\n{added}" if prev else added)
            self._set_audio_status(
                f"✅ Transcrit ({res.get('langue', 'fr')}, {res.get('duree', 0.0):.1f} s) — audio archivé.",
                "#15803D",
            )
        else:
            self._set_audio_status("Audio archivé, mais aucune parole détectée.", "#B45309")

    def _on_transcription_error(self, exc: Exception, audio_path: Path, worker: Optional[AsyncWorker] = None) -> None:
        if worker is not None:
            self._active_workers.discard(worker)
        self.btn_rec_audio.setEnabled(True)
        if audio_path.exists():
            self._audio_path = str(audio_path)
            self.btn_play_audio.setEnabled(True)
            if self.reclamation.id_reclamation is not None:
                self.db.ajouter_piece_jointe(
                    SAVPieceJointe(
                        id_reclamation=self.reclamation.id_reclamation,
                        type_piece=TypePieceJointe.AUDIO_CR,
                        chemin_fichier=str(audio_path),
                        nom_original=audio_path.name,
                        ajoute_par="desktop",
                    )
                )
        self._set_audio_status(f"⚠ Audio archivé, transcription échouée : {exc}", "#B45309")

    def closeEvent(self, event) -> None:
        if self._recording and self._media_recorder is not None:
            self._recording = False
            self._media_recorder.stop()
        super().closeEvent(event)

    def _ajuster_creneau_libre(self) -> None:
        """Propose automatiquement le prochain créneau libre RG-26 pour le technicien sélectionné."""
        id_ag = self.cmb_agent.currentData()
        if id_ag is None:
            return
        deb = datetime.fromtimestamp(self.dt_debut.dateTime().toSecsSinceEpoch())
        fin = datetime.fromtimestamp(self.dt_fin.dateTime().toSecsSinceEpoch())
        duree_min = max(15, int((fin - deb).total_seconds() // 60)) if fin > deb else 120
        n_deb, n_fin = self.db.trouver_prochain_creneau_libre(int(id_ag), deb, duree_minutes=duree_min)
        if n_deb != deb or n_fin != fin:
            self.dt_debut.setDateTime(QDateTime.fromSecsSinceEpoch(int(n_deb.timestamp())))
            self.dt_fin.setDateTime(QDateTime.fromSecsSinceEpoch(int(n_fin.timestamp())))

    def _planifier(self) -> None:
        if self.reclamation.id_reclamation is None:
            return
        try:
            rdv_cree = self.db.planifier_rdv(
                SAVRendezVous(
                    id_reclamation=self.reclamation.id_reclamation,
                    type_rdv=TypeRdv(self.cmb_type.currentData()),
                    date_debut=datetime.fromtimestamp(self.dt_debut.dateTime().toSecsSinceEpoch()),
                    date_fin=datetime.fromtimestamp(self.dt_fin.dateTime().toSecsSinceEpoch()),
                    id_agent=self.cmb_agent.currentData(),
                    adresse=self.reclamation.adresse_intervention or self.reclamation.client.adresse,
                ),
                auto_decaler_conflit=True,
            )
            plage = (
                f"{rdv_cree.date_debut.strftime('%d/%m/%Y %H:%M')} → {rdv_cree.date_fin.strftime('%H:%M')}"
                if rdv_cree.date_fin
                else rdv_cree.date_debut.strftime("%d/%m/%Y %H:%M")
            )
            QMessageBox.information(self, "RDV planifié", f"Rendez-vous enregistré : {plage}")
            self.accept()
        except ScheduleConflictError as exc:
            QMessageBox.warning(self, "Conflit d'agenda (RG-26)", str(exc))
