# -*- coding: utf-8 -*-
"""
ui/tray_alert_agent.py — Agent interactif d'alertes SAV dans la zone de notification Windows (System Tray).

Permet sur les postes réseau (même lorsque l'application principale est fermée) de :
  - Recevoir les notifications système Windows dès qu'une alerte est détectée sur le PC Serveur.
  - Cliquer sur la notification ou l'icône près de l'horloge pour ouvrir la fenêtre compacte d'alertes.
  - Exécuter directement toutes les actions rapides métier (avec contrôle RBAC & audit complet) :
      * BON_RETOUR_EMIS / ENLEVEMENT_PLANIFIE -> RECU_USINE (« Marquer Reçu Usine »)
      * PRISE_EN_CHARGE / OUVERT             -> BON_RETOUR_EMIS (« Émettre Bon de Retour BR- »)
      * RECU_USINE / EN_DIAGNOSTIC / ATTENTE_PIECES -> EN_REPARATION (« Passer en Réparation »)
      * EN_REPARATION                        -> REPARE (« Marquer Réparé »)
      * REPARE / RDV_LIVRAISON_PLANIFIE / RESTITUTION_SANS_REPARATION / IRREPARABLE
                                             -> CLOTURE_LIVRE (« Clôturer & Livrer BL- »)
      * RDV_VISITE_PLANIFIE                  -> Ouverture directe du dialogue RDV / Visite
      * ATTENTE_ACCORD_DEVIS                 -> Ouverture directe du dialogue Devis & Règlements
      * Bouton ⚙️ (Workflow complet) et bouton 🖨 (Aperçu & Impression PDF immédiate) sur chaque ligne.
  - Option « 🖨 Imprimer / aperçu PDF après action » pour imprimer directement le document associé.
"""

from __future__ import annotations

import logging
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QAction, QColor, QIcon
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QStyle,
    QSystemTrayIcon,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from docs_generator import (
    generer_bl_reparation_pdf,
    generer_bon_enlevement_pdf,
    generer_bon_retour_pdf,
    generer_fiche_prise_en_charge_pdf,
    generer_fiche_visite_pdf,
)
from i18n import install_auto_translator, set_langue, tr_statut, tr_type_alerte
from models import (
    SAVDocument,
    SAVReclamation,
    SAVUtilisateur,
    StatutDossier,
    TypeDocument,
)
from sav_database import SAVDatabase, WorkflowError
from ui.dialog_devis import DialogDevisReglements
from ui.dialog_pdf_preview import DialogApercuImpressionPDF
from ui.dialog_rdv import DialogRDV
from ui.themes import get_stylesheet
from ui.windows_native import detect_windows_dark_mode
from ui.wizard_transition import WizardTransitionStatut
from windows_notifications import (
    ServerAlertNotifier,
    _acquire_single_instance_mutex,
    _release_single_instance_mutex,
    resolve_velopack_desktop_exe,
    run_client_alert_agent,
)

logger = logging.getLogger("sav.tray_agent")


@dataclass(frozen=True)
class QuickActionSpec:
    """Décrit l'action rapide principale associée à un statut de dossier en alerte."""

    kind: str  # "transition" | "dialog_rdv" | "dialog_devis" | "wizard"
    label: str
    target_status: Optional[StatutDossier] = None
    doc_kind: Optional[str] = None  # "BR" | "BE" | "BL" | "VISITE" | "PC"
    commentaire: str = ""


def get_quick_action_spec(statut_global: str) -> QuickActionSpec:
    """Retourne l'action rapide métier la plus pertinente pour un statut d'alerte donné."""
    st = (statut_global or "").strip().upper()
    if st in ("BON_RETOUR_EMIS", "ENLEVEMENT_PLANIFIE"):
        return QuickActionSpec(
            kind="transition",
            label="📦 Marquer Reçu Usine",
            target_status=StatutDossier.RECU_USINE,
            doc_kind="BR",
            commentaire="Réception usine validée depuis l'agent d'alertes.",
        )
    if st in ("PRISE_EN_CHARGE", "OUVERT"):
        return QuickActionSpec(
            kind="transition",
            label="📦 Émettre BR-",
            target_status=StatutDossier.BON_RETOUR_EMIS,
            doc_kind="BR",
            commentaire="Bon de Retour émis depuis l'agent d'alertes.",
        )
    if st == "RECU_USINE":
        return QuickActionSpec(
            kind="transition",
            label="🔍 Démarrer Diagnostic",
            target_status=StatutDossier.EN_DIAGNOSTIC,
            doc_kind="BR",
            commentaire="Diagnostic atelier démarré depuis l'agent d'alertes.",
        )
    if st in ("EN_DIAGNOSTIC", "ATTENTE_PIECES"):
        return QuickActionSpec(
            kind="transition",
            label="🔧 En réparation",
            target_status=StatutDossier.EN_REPARATION,
            doc_kind="BR",
            commentaire="Passage en réparation depuis l'agent d'alertes.",
        )
    if st == "EN_REPARATION":
        return QuickActionSpec(
            kind="transition",
            label="✅ Marquer Réparé",
            target_status=StatutDossier.REPARE,
            doc_kind="BL",
            commentaire="Réparation terminée depuis l'agent d'alertes.",
        )
    if st in ("REPARE", "RDV_LIVRAISON_PLANIFIE", "RESTITUTION_SANS_REPARATION", "IRREPARABLE"):
        return QuickActionSpec(
            kind="transition",
            label="🚚 Clôturer & Livrer",
            target_status=StatutDossier.CLOTURE_LIVRE,
            doc_kind="BL",
            commentaire="Livraison / clôture validée depuis l'agent d'alertes.",
        )
    if st == "RDV_VISITE_PLANIFIE":
        return QuickActionSpec(
            kind="dialog_rdv",
            label="📅 Ouvrir RDV / Visite",
            doc_kind="VISITE",
        )
    if st == "ATTENTE_ACCORD_DEVIS":
        return QuickActionSpec(
            kind="dialog_devis",
            label="📄 Ouvrir Devis",
            doc_kind=None,
        )
    return QuickActionSpec(kind="wizard", label="⚙️ Traiter...", doc_kind="BR")


def _find_or_create_doc(
    db: SAVDatabase,
    rec: SAVReclamation,
    type_doc: TypeDocument,
    utilisateur: str,
) -> SAVDocument:
    """Retourne le dernier document du type demandé sur le dossier, ou le crée en base."""
    for d in reversed(rec.documents or []):
        if d.type_document == type_doc:
            return d
    assert rec.id_reclamation is not None
    return db.creer_document(
        SAVDocument(
            id_reclamation=rec.id_reclamation,
            type_document=type_doc,
            numero_document="",
        ),
        utilisateur=utilisateur,
    )


def generer_pdf_dossier_rapide(
    db: SAVDatabase,
    rec: SAVReclamation,
    *,
    utilisateur: str,
    doc_kind: Optional[str] = None,
    output_dir: Path = Path("media/pdfs"),
) -> Tuple[Path, str]:
    """
    Génère le PDF approprié au dossier (BR, BE, BL, Fiche Visite ou PC-SAV) et retourne `(chemin_pdf, titre)`.
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    kind = (doc_kind or "").strip().upper()
    if not kind:
        st = rec.statut_global.value if isinstance(rec.statut_global, StatutDossier) else str(rec.statut_global)
        if st in ("REPARE", "RDV_LIVRAISON_PLANIFIE", "CLOTURE_LIVRE", "RESTITUTION_SANS_REPARATION", "IRREPARABLE"):
            kind = "BL"
        elif st == "RDV_VISITE_PLANIFIE":
            kind = "VISITE"
        elif st == "ENLEVEMENT_PLANIFIE":
            kind = "BE"
        elif st == "PRISE_EN_CHARGE":
            kind = "PC"
        else:
            kind = "BR"

    if kind == "VISITE":
        pdf_path = output_dir / f"FICHE_VISITE_{rec.numero_dossier}.pdf"
        nom_tech: Optional[str] = None
        if rec.id_agent_affecte:
            for ag in db.lister_agents(actifs_seulement=False):
                if ag.id_agent == rec.id_agent_affecte:
                    nom_tech = ag.nom_complet
                    break
        constats = [c.libelle for c in db.lister_constats_rapides(actifs_seulement=True)]
        generer_fiche_visite_pdf(rec, pdf_path, nom_technicien=nom_tech, constats_reference=constats)
        return pdf_path, f"Fiche de Visite — {rec.numero_dossier}"

    if kind == "PC":
        doc = _find_or_create_doc(db, rec, TypeDocument.FICHE_PRISE_EN_CHARGE, utilisateur)
        pdf_path = output_dir / f"{doc.numero_document}.pdf"
        generer_fiche_prise_en_charge_pdf(rec, doc, pdf_path)
        return pdf_path, f"Prise en Charge {doc.numero_document}"

    if kind == "BE":
        doc = _find_or_create_doc(db, rec, TypeDocument.BON_ENLEVEMENT, utilisateur)
        pdf_path = output_dir / f"{doc.numero_document}.pdf"
        generer_bon_enlevement_pdf(rec, doc, pdf_path)
        return pdf_path, f"Bon d'Enlèvement {doc.numero_document}"

    if kind == "BL":
        doc = _find_or_create_doc(db, rec, TypeDocument.BL_REPARATION, utilisateur)
        pdf_path = output_dir / f"{doc.numero_document}.pdf"
        generer_bl_reparation_pdf(rec, doc, pdf_path)
        return pdf_path, f"Bon de Livraison {doc.numero_document}"

    doc = _find_or_create_doc(db, rec, TypeDocument.BON_RETOUR, utilisateur)
    pdf_path = output_dir / f"{doc.numero_document}.pdf"
    generer_bon_retour_pdf(rec, doc, pdf_path)
    return pdf_path, f"Bon de Retour {doc.numero_document}"


def execute_quick_alert_action(
    db: SAVDatabase,
    id_reclamation: int,
    user: SAVUtilisateur,
    *,
    generate_pdf: bool = False,
    output_dir: Path = Path("media/pdfs"),
) -> Dict[str, Any]:
    """
    Exécute l'action rapide de transition associée au statut courant d'un dossier SAV.
    Respecte intégralement RBAC, `row_version`, l'audit et génère le PDF si `generate_pdf=True`.
    """
    rec = db.get_reclamation(id_reclamation)
    if rec is None:
        raise ValueError(f"Dossier SAV #{id_reclamation} introuvable.")
    st_val = rec.statut_global.value if isinstance(rec.statut_global, StatutDossier) else str(rec.statut_global)
    spec = get_quick_action_spec(st_val)
    if spec.kind != "transition" or spec.target_status is None:
        return {
            "executed": False,
            "kind": spec.kind,
            "rec": rec,
            "pdf_path": None,
            "pdf_title": None,
            "message": f"Action interactive requise ({spec.label}).",
        }

    rec_maj = db.changer_statut(
        id_reclamation=id_reclamation,
        nouveau_statut=spec.target_status,
        utilisateur=user.login,
        role=user.role,
        row_version=rec.row_version,
        commentaire=spec.commentaire,
    )

    pdf_path: Optional[Path] = None
    pdf_title: Optional[str] = None
    if generate_pdf and spec.doc_kind:
        rec_fresh = db.get_reclamation(id_reclamation) or rec_maj
        pdf_path, pdf_title = generer_pdf_dossier_rapide(
            db,
            rec_fresh,
            utilisateur=user.login,
            doc_kind=spec.doc_kind,
            output_dir=output_dir,
        )

    return {
        "executed": True,
        "kind": "transition",
        "rec": rec_maj,
        "new_status": spec.target_status.value,
        "pdf_path": pdf_path,
        "pdf_title": pdf_title,
        "message": f"{rec_maj.numero_dossier} passé en {tr_statut(spec.target_status.value)}.",
    }


class DialogConnexionRapideAgent(QDialog):
    """Boîte d'authentification compacte pour valider les actions RBAC depuis l'agent d'alertes."""

    def __init__(self, db: SAVDatabase, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.db = db
        self.user: Optional[SAVUtilisateur] = None
        self.setWindowTitle("Connexion — Agent d'Alertes SAV")
        self.setFixedWidth(360)

        lay = QVBoxLayout(self)
        lbl = QLabel("Identifiez-vous pour exécuter et tracer les actions SAV :")
        lbl.setWordWrap(True)
        lay.addWidget(lbl)

        form = QFormLayout()
        self.txt_login = QLineEdit()
        self.txt_login.setPlaceholderText("Identifiant SAV")
        self.txt_mdp = QLineEdit()
        self.txt_mdp.setEchoMode(QLineEdit.EchoMode.Password)
        self.txt_mdp.setPlaceholderText("Mot de passe")
        self.txt_mdp.returnPressed.connect(self._on_login)
        form.addRow("Identifiant :", self.txt_login)
        form.addRow("Mot de passe :", self.txt_mdp)
        lay.addLayout(form)

        self.lbl_err = QLabel("")
        self.lbl_err.setStyleSheet("color: #DC2626; font-weight: 600;")
        lay.addWidget(self.lbl_err)

        hl = QHBoxLayout()
        hl.addStretch()
        btn_cancel = QPushButton("Annuler")
        btn_cancel.setProperty("secondary", True)
        btn_cancel.clicked.connect(self.reject)
        btn_ok = QPushButton("Se connecter")
        btn_ok.clicked.connect(self._on_login)
        hl.addWidget(btn_cancel)
        hl.addWidget(btn_ok)
        lay.addLayout(hl)

    def _on_login(self) -> None:
        login = self.txt_login.text().strip()
        mdp = self.txt_mdp.text()
        if not login or not mdp:
            self.lbl_err.setText("Veuillez saisir votre identifiant et mot de passe.")
            return
        try:
            u = self.db.authentifier_utilisateur(login, mdp)
        except Exception as exc:
            self.lbl_err.setText(f"Erreur connexion base : {exc}")
            return
        if u is None:
            self.lbl_err.setText("Identifiant ou mot de passe incorrect.")
            return
        self.user = u
        self.accept()


class TrayAlertPopupDialog(QDialog):
    """Fenêtre compacte listant les alertes actives avec actions rapides & impression PDF."""

    def __init__(
        self,
        db_factory: Any,
        on_open_main_app: Any,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._db_factory = db_factory
        self._on_open_main_app = on_open_main_app
        self._db: Optional[SAVDatabase] = None
        self._user: Optional[SAVUtilisateur] = None
        self._alertes: List[Dict[str, Any]] = []

        self.setWindowTitle("🔔 Alertes SAV — Actions Rapides")
        self.resize(1040, 540)
        self._build_ui()

    def _get_db(self) -> SAVDatabase:
        if self._db is None:
            self._db = self._db_factory()
        return self._db

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)

        # Barre supérieure : utilisateur connecté + option impression + boutons
        top = QHBoxLayout()
        self.lbl_user = QLabel("👤 Non connecté (connexion demandée à la 1re action)")
        self.lbl_user.setStyleSheet("font-weight: 600; color: #1E3A5F;")
        btn_login = QPushButton("👤 Connexion")
        btn_login.setProperty("secondary", True)
        btn_login.clicked.connect(self._prompt_login)

        self.chk_print_after = QCheckBox("🖨 Imprimer / aperçu PDF après action")
        self.chk_print_after.setChecked(True)

        btn_refresh = QPushButton("🔄 Actualiser")
        btn_refresh.setProperty("secondary", True)
        btn_refresh.clicked.connect(self.refresh_alertes)

        btn_open_app = QPushButton("📂 Ouvrir Module SAV")
        btn_open_app.clicked.connect(self._on_open_main_app)

        top.addWidget(self.lbl_user, 1)
        top.addWidget(btn_login)
        top.addWidget(self.chk_print_after)
        top.addWidget(btn_refresh)
        top.addWidget(btn_open_app)
        root.addLayout(top)

        self.lbl_summary = QLabel("Chargement des alertes...")
        self.lbl_summary.setStyleSheet("color: #475569; font-weight: 600;")
        root.addWidget(self.lbl_summary)

        # Tableau des alertes avec colonne Actions Rapides
        self.tbl = QTableWidget(0, 6)
        self.tbl.setHorizontalHeaderLabels(
            ["Gravité", "N° Dossier", "Client / Tél", "Statut", "Alerte", "Actions rapides"]
        )
        self.tbl.setAlternatingRowColors(True)
        self.tbl.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.tbl.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.tbl.verticalHeader().setVisible(False)
        hdr = self.tbl.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        root.addWidget(self.tbl, 1)

        self.lbl_feedback = QLabel("")
        self.lbl_feedback.setWordWrap(True)
        root.addWidget(self.lbl_feedback)

    def closeEvent(self, event: Any) -> None:
        """Masque la fenêtre au lieu de quitter l'agent Tray."""
        event.ignore()
        self.hide()

    def _update_user_label(self) -> None:
        if self._user is not None:
            self.lbl_user.setText(f"👤 Connecté : {self._user.nom_complet} ({self._user.role.value})")
            self.lbl_user.setStyleSheet("font-weight: 600; color: #15803D;")
        else:
            self.lbl_user.setText("👤 Non connecté (connexion demandée à la 1re action)")
            self.lbl_user.setStyleSheet("font-weight: 600; color: #1E3A5F;")

    def _prompt_login(self) -> Optional[SAVUtilisateur]:
        try:
            db = self._get_db()
        except Exception as exc:
            QMessageBox.critical(self, "Connexion serveur", f"Base SAV inaccessible : {exc}")
            return None
        dlg = DialogConnexionRapideAgent(db, self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.user is not None:
            self._user = dlg.user
            self._update_user_label()
            return self._user
        return None

    def _ensure_user(self) -> Optional[SAVUtilisateur]:
        if self._user is not None:
            return self._user
        return self._prompt_login()

    def set_alertes(self, alertes: List[Dict[str, Any]]) -> None:
        self._alertes = list(alertes)
        critiques = sum(1 for a in self._alertes if str(a.get("gravite", "")).upper() == "CRITIQUE")
        if not self._alertes:
            self.lbl_summary.setText("✅ Aucune alerte active sur le serveur SAV.")
        else:
            self.lbl_summary.setText(
                f"🔔 {len(self._alertes)} alerte(s) active(s) — dont {critiques} critique(s)."
            )

        self.tbl.setRowCount(0)
        for row_idx, al in enumerate(self._alertes):
            self.tbl.insertRow(row_idx)
            grav = str(al.get("gravite") or "ATTENTION").upper()
            it_g = QTableWidgetItem("🔴 CRITIQUE" if grav == "CRITIQUE" else "🟠 ATTENTION")
            it_g.setForeground(QColor("#DC2626" if grav == "CRITIQUE" else "#D97706"))
            self.tbl.setItem(row_idx, 0, it_g)

            self.tbl.setItem(row_idx, 1, QTableWidgetItem(str(al.get("numero_dossier") or "")))
            cli = str(al.get("client") or "")
            tel = str(al.get("telephone") or "").strip()
            self.tbl.setItem(row_idx, 2, QTableWidgetItem(f"{cli}\n{tel}" if tel else cli))

            st_val = str(al.get("statut_global") or "")
            self.tbl.setItem(row_idx, 3, QTableWidgetItem(tr_statut(st_val)))
            msg = str(al.get("message") or tr_type_alerte(str(al.get("type_alerte") or "")))
            self.tbl.setItem(row_idx, 4, QTableWidgetItem(msg))

            # Widget Actions rapides : [Action principale] [⚙️] [🖨]
            w_act = QWidget()
            hl = QHBoxLayout(w_act)
            hl.setContentsMargins(4, 2, 4, 2)
            hl.setSpacing(4)

            id_rec = int(al["id_reclamation"])
            spec = get_quick_action_spec(st_val)

            btn_main = QPushButton(spec.label)
            btn_main.setProperty("compact", True)
            btn_main.clicked.connect(lambda _=False, rid=id_rec, sp=spec: self._run_quick_action(rid, sp))
            hl.addWidget(btn_main)

            btn_wiz = QPushButton("⚙️")
            btn_wiz.setProperty("secondary", True)
            btn_wiz.setProperty("compact", True)
            btn_wiz.setFixedWidth(32)
            btn_wiz.setToolTip("Ouvrir le workflow complet de transition & documents")
            btn_wiz.clicked.connect(lambda _=False, rid=id_rec: self._open_wizard(rid))
            hl.addWidget(btn_wiz)

            btn_pdf = QPushButton("🖨")
            btn_pdf.setProperty("secondary", True)
            btn_pdf.setProperty("compact", True)
            btn_pdf.setFixedWidth(32)
            btn_pdf.setToolTip("Aperçu & impression PDF immédiate du document")
            btn_pdf.clicked.connect(lambda _=False, rid=id_rec, dk=spec.doc_kind: self._print_dossier(rid, dk))
            hl.addWidget(btn_pdf)

            self.tbl.setCellWidget(row_idx, 5, w_act)
            self.tbl.setRowHeight(row_idx, 44)

    def refresh_alertes(self) -> None:
        try:
            db = self._get_db()
            alertes = db.detecter_alertes()
            self.set_alertes(alertes)
        except Exception as exc:
            self._db = None
            self.lbl_feedback.setStyleSheet("color: #DC2626; font-weight: 600;")
            self.lbl_feedback.setText(f"❌ Impossible d'actualiser les alertes : {exc}")

    def _open_pdf_preview(self, pdf_path: Path, title: str) -> None:
        dlg = DialogApercuImpressionPDF(pdf_path, titre=title, parent=self)
        dlg.exec()

    def _run_quick_action(self, id_reclamation: int, spec: QuickActionSpec) -> None:
        user = self._ensure_user()
        if user is None:
            return
        try:
            db = self._get_db()
            if spec.kind == "transition":
                res = execute_quick_alert_action(
                    db,
                    id_reclamation,
                    user,
                    generate_pdf=self.chk_print_after.isChecked(),
                )
                self.lbl_feedback.setStyleSheet("color: #15803D; font-weight: 600;")
                self.lbl_feedback.setText(f"✅ {res['message']}")
                if res.get("pdf_path"):
                    self._open_pdf_preview(res["pdf_path"], str(res.get("pdf_title") or "Document SAV"))
                self.refresh_alertes()
                return

            rec = db.get_reclamation(id_reclamation)
            if rec is None:
                QMessageBox.warning(self, "Introuvable", f"Dossier #{id_reclamation} introuvable.")
                return

            if spec.kind == "dialog_rdv":
                dlg = DialogRDV(db, rec, parent=self)
                dlg.exec()
                if self.chk_print_after.isChecked():
                    rec2 = db.get_reclamation(id_reclamation) or rec
                    pdf_p, title = generer_pdf_dossier_rapide(
                        db, rec2, utilisateur=user.login, doc_kind="VISITE"
                    )
                    self._open_pdf_preview(pdf_p, title)
                self.refresh_alertes()
                return

            if spec.kind == "dialog_devis":
                dlg = DialogDevisReglements(db, rec, user.login, parent=self)
                dlg.exec()
                self.refresh_alertes()
                return

            self._open_wizard(id_reclamation)
        except (WorkflowError, PermissionError, ValueError) as exc:
            QMessageBox.warning(self, "Action refusée", str(exc))
        except Exception as exc:
            QMessageBox.critical(self, "Erreur", str(exc))

    def _open_wizard(self, id_reclamation: int) -> None:
        user = self._ensure_user()
        if user is None:
            return
        try:
            db = self._get_db()
            rec = db.get_reclamation(id_reclamation)
            if rec is None:
                return
            wiz = WizardTransitionStatut(db, rec, user.login, user.role, parent=self, user=user)
            wiz.exec()
            self.refresh_alertes()
        except Exception as exc:
            QMessageBox.critical(self, "Erreur workflow", str(exc))

    def _print_dossier(self, id_reclamation: int, doc_kind: Optional[str]) -> None:
        user = self._ensure_user()
        if user is None:
            return
        try:
            db = self._get_db()
            rec = db.get_reclamation(id_reclamation)
            if rec is None:
                return
            pdf_path, title = generer_pdf_dossier_rapide(
                db, rec, utilisateur=user.login, doc_kind=doc_kind
            )
            self._open_pdf_preview(pdf_path, title)
        except Exception as exc:
            QMessageBox.critical(self, "Erreur impression PDF", str(exc))


def _launch_main_sav_desktop() -> None:
    """Lance l'application principale SAV_Desktop.exe (ou sav_main.py) dans le dossier de travail courant."""
    wd = Path.cwd().resolve()
    vpk_exe = resolve_velopack_desktop_exe()
    if vpk_exe is not None:
        argv = [str(vpk_exe), "--workdir", str(wd)]
    else:
        exe = Path(sys.executable).resolve()
        if exe.name.lower() in ("python.exe", "pythonw.exe"):
            script = (Path(__file__).resolve().parent.parent / "sav_main.py").resolve()
            argv = [str(exe), str(script), "--workdir", str(wd)]
        else:
            argv = [str(exe), "--workdir", str(wd)]
    try:
        subprocess.Popen(argv, cwd=str(wd))
    except Exception as exc:
        logger.warning("Impossible de lancer l'application principale SAV : %s", exc)


def run_tray_alert_agent(poll_interval_sec: Optional[int] = None) -> int:
    """
    Point d'entrée de l'agent d'alertes interactif System Tray (`SAV_Desktop.exe --agent-alertes`).
    Bascule automatiquement sur l'agent headless si aucune zone de notification n'est disponible.
    """
    mutex_handle = _acquire_single_instance_mutex()
    if mutex_handle is None:
        logger.info("Agent d'alertes SAV déjà actif sur cette session — arrêt de l'instance doublon.")
        return 0

    try:
        app = QApplication(sys.argv)
        app.setQuitOnLastWindowClosed(False)

        if not QSystemTrayIcon.isSystemTrayAvailable():
            _release_single_instance_mutex(mutex_handle)
            return run_client_alert_agent(poll_interval_sec=poll_interval_sec, single_instance=True)

        icon = QIcon()
        for cand in (
            Path(__file__).resolve().parent.parent / "assets" / "sav_icon.ico",
            Path("assets/sav_icon.ico"),
        ):
            if cand.is_file():
                icon = QIcon(str(cand))
                break
        if icon.isNull():
            icon = app.style().standardIcon(QStyle.StandardPixmap.SP_MessageBoxInformation)
        app.setWindowIcon(icon)

        dark = detect_windows_dark_mode()
        app.setStyleSheet(get_stylesheet(dark))

        def _db_factory() -> SAVDatabase:
            db = SAVDatabase.from_config()
            set_langue(db.get_langue_interface())
            return db

        install_auto_translator(app)

        popup = TrayAlertPopupDialog(_db_factory, _launch_main_sav_desktop)

        tray = QSystemTrayIcon(icon, app)
        tray.setToolTip("Module SAV — Agent d'alertes actif")

        menu = QMenu()
        act_show = QAction("🔔 Afficher les alertes", menu)
        act_refresh = QAction("🔄 Actualiser maintenant", menu)
        act_open_app = QAction("📂 Ouvrir Module SAV", menu)
        act_login = QAction("👤 Connexion / Changer d'utilisateur", menu)
        act_quit = QAction("❌ Quitter l'agent d'alertes", menu)

        def _show_popup() -> None:
            popup.refresh_alertes()
            popup.show()
            popup.raise_()
            popup.activateWindow()

        act_show.triggered.connect(_show_popup)
        act_refresh.triggered.connect(popup.refresh_alertes)
        act_open_app.triggered.connect(_launch_main_sav_desktop)
        act_login.triggered.connect(lambda: (_show_popup(), popup._prompt_login()))
        act_quit.triggered.connect(app.quit)

        menu.addAction(act_show)
        menu.addAction(act_refresh)
        menu.addSeparator()
        menu.addAction(act_open_app)
        menu.addAction(act_login)
        menu.addSeparator()
        menu.addAction(act_quit)
        tray.setContextMenu(menu)

        def _on_tray_activated(reason: QSystemTrayIcon.ActivationReason) -> None:
            if reason in (
                QSystemTrayIcon.ActivationReason.Trigger,
                QSystemTrayIcon.ActivationReason.DoubleClick,
            ):
                _show_popup()

        tray.activated.connect(_on_tray_activated)
        tray.messageClicked.connect(_show_popup)
        tray.show()

        notifier_box: Dict[str, Any] = {"notifier": None}

        def _tray_notify(title: str, message: str, *, is_critical: bool = False, timeout_ms: int = 8000) -> bool:
            ic = QSystemTrayIcon.MessageIcon.Critical if is_critical else QSystemTrayIcon.MessageIcon.Warning
            tray.showMessage(title, message + "\n(Cliquez pour agir directement)", ic, timeout_ms)
            return True

        def _poll_tick() -> None:
            try:
                if notifier_box["notifier"] is None:
                    db = _db_factory()
                    notifier_box["notifier"] = ServerAlertNotifier(db, notify_fn=_tray_notify, cooldown_minutes=60)
                notif: ServerAlertNotifier = notifier_box["notifier"]
                alertes = notif.sav_db.detecter_alertes()
                critiques = sum(1 for a in alertes if str(a.get("gravite", "")).upper() == "CRITIQUE")
                if alertes:
                    act_show.setText(f"🔔 Afficher les alertes ({len(alertes)})")
                    tray.setToolTip(f"Module SAV — {len(alertes)} alerte(s) ({critiques} critique(s))")
                else:
                    act_show.setText("🔔 Afficher les alertes (0)")
                    tray.setToolTip("Module SAV — Aucune alerte active")
                if popup.isVisible():
                    popup.set_alertes(alertes)
                notif.check_once()
                next_ms = int((poll_interval_sec or notif._get_interval_seconds()) * 1000)
                timer.setInterval(max(15000, next_ms))
            except Exception as exc:
                logger.warning("Agent Tray : erreur de synchronisation (%s).", exc)
                notifier_box["notifier"] = None
                tray.setToolTip("Module SAV — Serveur momentanément injoignable")
                timer.setInterval(120000)

        timer = QTimer(app)
        timer.timeout.connect(_poll_tick)
        timer.start(300000)
        QTimer.singleShot(1500, _poll_tick)

        return app.exec()
    finally:
        _release_single_instance_mutex(mutex_handle)
