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
import os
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
from i18n import get_langue, install_auto_translator, is_rtl, set_langue, tr_statut, tr_type_alerte
from i18n_ui_ar import translate_ui_text_ar
from models import (
    SAVDocument,
    SAVReclamation,
    SAVUtilisateur,
    STATUTS_EMISSION_DOCUMENT,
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
    read_active_desktop_session,
    resolve_velopack_desktop_exe,
    run_client_alert_agent,
)

logger = logging.getLogger("sav.tray_agent")


def _tx_ui(text: str) -> str:
    return translate_ui_text_ar(text) if get_langue() == "ar" else text


class AlertToastBanner(QWidget):
    """
    Notification visuelle flottante (en coin d'écran, sans prise de focus).
    Garantit la visibilité à l'écran même en RDP / Windows Server lorsque les ballons Explorer sont masqués.
    """

    def __init__(self, on_click: Any) -> None:
        super().__init__(
            None,
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setObjectName("alertToastBanner")
        self._on_click = on_click
        self.setFixedWidth(420)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 10, 14, 10)
        lay.setSpacing(6)

        hdr = QHBoxLayout()
        self.lbl_title = QLabel("")
        self.lbl_title.setStyleSheet("background: transparent; font-weight: 700; font-size: 10.5pt; color: #FFFFFF;")
        self.lbl_title.setWordWrap(True)
        btn_close = QPushButton("×")
        btn_close.setFixedSize(22, 22)
        btn_close.setStyleSheet(
            "background: transparent; color: #FFFFFF; border: none; font-weight: 700; font-size: 13pt;"
        )
        btn_close.clicked.connect(self.hide)
        hdr.addWidget(self.lbl_title, 1)
        hdr.addWidget(btn_close)
        lay.addLayout(hdr)

        self.lbl_body = QLabel("")
        self.lbl_body.setWordWrap(True)
        self.lbl_body.setStyleSheet("background: transparent; color: #F8FAFC; font-size: 9.5pt;")
        lay.addWidget(self.lbl_body)

        self.lbl_hint = QLabel("")
        self.lbl_hint.setStyleSheet("background: transparent; color: #CBD5E1; font-size: 8.5pt; font-style: italic;")
        lay.addWidget(self.lbl_hint)

        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self.hide)

    def show_alert(
        self,
        title: str,
        message: str,
        *,
        is_critical: bool = False,
        timeout_ms: int = 12000,
    ) -> None:
        if os.environ.get("SAV_DISABLE_WIN_NOTIFICATIONS", "").strip() == "1":
            return
        if os.environ.get("QT_QPA_PLATFORM", "").strip().lower() == "offscreen":
            return
        lang = get_langue()
        rtl = is_rtl(lang)
        self.setLayoutDirection(Qt.LayoutDirection.RightToLeft if rtl else Qt.LayoutDirection.LeftToRight)
        bg = "#991B1B" if is_critical else "#1E293B"
        border = "#EF4444" if is_critical else "#F59E0B"
        self.setStyleSheet(
            f"QWidget#alertToastBanner {{ background-color: {bg}; border: 2px solid {border}; border-radius: 8px; }}"
            "QWidget#alertToastBanner QLabel { background-color: transparent; border: none; }"
        )
        self.lbl_title.setText(title)
        self.lbl_body.setText(message)
        self.lbl_hint.setText(_tx_ui("Cliquez pour ouvrir les alertes SAV"))
        self.adjustSize()

        screen = QApplication.primaryScreen()
        if screen is not None:
            geo = screen.availableGeometry()
            margin = 18
            x = geo.left() + margin if rtl else geo.right() - self.width() - margin
            y = geo.bottom() - self.height() - margin
            self.move(max(geo.left(), x), max(geo.top(), y))

        self.show()
        self.raise_()
        self._hide_timer.start(max(4000, timeout_ms))

    def mousePressEvent(self, event: Any) -> None:
        self.hide()
        if callable(self._on_click):
            self._on_click()
        super().mousePressEvent(event)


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

    if kind == "BL":
        has_bl = any(d.type_document == TypeDocument.BL_REPARATION for d in (rec.documents or []))
        if not has_bl and rec.statut_global not in STATUTS_EMISSION_DOCUMENT[TypeDocument.BL_REPARATION]:
            kind = "BR"

    if kind == "BR":
        has_br = any(d.type_document == TypeDocument.BON_RETOUR for d in (rec.documents or []))
        if not has_br and rec.statut_global not in STATUTS_EMISSION_DOCUMENT[TypeDocument.BON_RETOUR]:
            if any(d.type_document == TypeDocument.BON_ENLEVEMENT for d in (rec.documents or [])):
                kind = "BE"
            elif (
                any(d.type_document == TypeDocument.FICHE_PRISE_EN_CHARGE for d in (rec.documents or []))
                or rec.statut_global in STATUTS_EMISSION_DOCUMENT[TypeDocument.FICHE_PRISE_EN_CHARGE]
            ):
                kind = "PC"

    if kind == "BE":
        doc = _find_or_create_doc(db, rec, TypeDocument.BON_ENLEVEMENT, utilisateur)
        pdf_path = output_dir / f"{doc.numero_document}.pdf"
        generer_bon_enlevement_pdf(rec, doc, pdf_path)
        return pdf_path, f"Bon d'Enlèvement {doc.numero_document}"

    if kind == "PC":
        doc = _find_or_create_doc(db, rec, TypeDocument.FICHE_PRISE_EN_CHARGE, utilisateur)
        pdf_path = output_dir / f"{doc.numero_document}.pdf"
        generer_fiche_prise_en_charge_pdf(rec, doc, pdf_path)
        return pdf_path, f"Prise en Charge {doc.numero_document}"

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
        *,
        initial_user: Optional[SAVUtilisateur] = None,
        on_changed: Optional[Any] = None,
        embedded_in_desktop: bool = False,
    ) -> None:
        super().__init__(parent)
        self._db_factory = db_factory
        self._on_open_main_app = on_open_main_app
        self._on_changed = on_changed
        self._embedded_in_desktop = embedded_in_desktop
        self._db: Optional[SAVDatabase] = None
        self._user: Optional[SAVUtilisateur] = initial_user
        self._alertes: List[Dict[str, Any]] = []

        self.resize(1140, 560)
        self._build_ui()
        self.retranslate_ui()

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
        self.btn_login = QPushButton("👤 Connexion")
        self.btn_login.setProperty("secondary", True)
        self.btn_login.clicked.connect(self._prompt_login)

        self.chk_print_after = QCheckBox("🖨 Imprimer / aperçu PDF après action")
        self.chk_print_after.setChecked(True)

        self.btn_refresh = QPushButton("🔄 Actualiser")
        self.btn_refresh.setProperty("secondary", True)
        self.btn_refresh.clicked.connect(self.refresh_alertes)

        self.btn_open_app = QPushButton("Fermer" if self._embedded_in_desktop else "📂 Ouvrir Module SAV")
        self.btn_open_app.clicked.connect(self.close if self._embedded_in_desktop else self._on_open_main_app)

        top.addWidget(self.lbl_user, 1)
        top.addWidget(self.btn_login)
        top.addWidget(self.chk_print_after)
        top.addWidget(self.btn_refresh)
        top.addWidget(self.btn_open_app)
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
        """Masque la fenêtre si agent Tray autonome, ou ferme normalement si embarquée dans Desktop."""
        if self._embedded_in_desktop:
            super().closeEvent(event)
            return
        event.ignore()
        self.hide()

    def _sync_active_desktop_user(self) -> None:
        if self._user is not None or self._embedded_in_desktop:
            return
        active_login = read_active_desktop_session()
        if not active_login:
            return
        try:
            db = self._get_db()
            u = db.get_utilisateur(login=active_login)
            if u is not None and u.actif:
                self._user = u
        except Exception:
            pass

    def retranslate_ui(self) -> None:
        lang = get_langue()
        self.setLayoutDirection(Qt.LayoutDirection.RightToLeft if is_rtl(lang) else Qt.LayoutDirection.LeftToRight)
        self.setWindowTitle(_tx_ui("🔔 Alertes SAV — Actions Rapides"))
        self.btn_login.setText(_tx_ui("👤 Connexion"))
        self.chk_print_after.setText(_tx_ui("🖨 Imprimer / aperçu PDF après action"))
        self.btn_refresh.setText(_tx_ui("🔄 Actualiser"))
        self.btn_open_app.setText(_tx_ui("Fermer" if self._embedded_in_desktop else "📂 Ouvrir Module SAV"))
        self.tbl.setHorizontalHeaderLabels(
            [_tx_ui("Gravité"), _tx_ui("N° Dossier"), _tx_ui("Client / Tél"), _tx_ui("Statut"), _tx_ui("Alerte"), _tx_ui("Actions rapides")]
        )
        self._update_user_label()

    def _update_user_label(self) -> None:
        if self._user is not None:
            self.lbl_user.setText(_tx_ui(f"👤 Connecté : {self._user.nom_complet} ({self._user.role.value})"))
            self.lbl_user.setStyleSheet("font-weight: 600; color: #15803D;")
        else:
            self.lbl_user.setText(_tx_ui("👤 Non connecté (connexion demandée à la 1re action)"))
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
        self._sync_active_desktop_user()
        self.retranslate_ui()
        lang = get_langue()
        critiques = sum(1 for a in self._alertes if str(a.get("gravite", "")).upper() == "CRITIQUE")
        if not self._alertes:
            self.lbl_summary.setText(_tx_ui("✅ Aucune alerte active sur le serveur SAV."))
        else:
            self.lbl_summary.setText(
                _tx_ui(f"🔔 {len(self._alertes)} alerte(s) active(s) — dont {critiques} critique(s).")
            )

        self.tbl.setRowCount(0)
        for row_idx, al in enumerate(self._alertes):
            self.tbl.insertRow(row_idx)
            grav = str(al.get("gravite") or "ATTENTION").upper()
            it_g = QTableWidgetItem(_tx_ui("🔴 CRITIQUE" if grav == "CRITIQUE" else "🟠 ATTENTION"))
            it_g.setForeground(QColor("#DC2626" if grav == "CRITIQUE" else "#D97706"))
            self.tbl.setItem(row_idx, 0, it_g)

            self.tbl.setItem(row_idx, 1, QTableWidgetItem(str(al.get("numero_dossier") or "")))
            cli = str(al.get("client") or "")
            tel = str(al.get("telephone") or "").strip()
            self.tbl.setItem(row_idx, 2, QTableWidgetItem(f"{cli}\n{tel}" if tel else cli))

            st_val = str(al.get("statut_global") or "")
            self.tbl.setItem(row_idx, 3, QTableWidgetItem(tr_statut(st_val, lang)))
            raw_msg = str(al.get("message") or "").strip()
            if lang == "ar" and raw_msg:
                msg = translate_ui_text_ar(raw_msg)
                if msg == raw_msg:
                    msg = tr_type_alerte(str(al.get("type_alerte") or ""), "ar")
            else:
                msg = raw_msg or tr_type_alerte(str(al.get("type_alerte") or ""), lang)
            self.tbl.setItem(row_idx, 4, QTableWidgetItem(msg))

            # Widget Actions rapides : [Action principale] [⚙️] [🖨]
            w_act = QWidget()
            hl = QHBoxLayout(w_act)
            hl.setContentsMargins(4, 2, 4, 2)
            hl.setSpacing(4)

            id_rec = int(al["id_reclamation"])
            spec = get_quick_action_spec(st_val)

            btn_main = QPushButton(_tx_ui(spec.label))
            btn_main.setProperty("compact", True)
            btn_main.setMinimumWidth(max(160, btn_main.sizeHint().width() + 18))
            btn_main.clicked.connect(lambda _=False, rid=id_rec, sp=spec: self._run_quick_action(rid, sp))
            hl.addWidget(btn_main)

            btn_wiz = QPushButton("⚙️")
            btn_wiz.setProperty("secondary", True)
            btn_wiz.setProperty("compact", True)
            btn_wiz.setFixedWidth(32)
            btn_wiz.setToolTip(_tx_ui("Ouvrir le workflow complet de transition & documents"))
            btn_wiz.clicked.connect(lambda _=False, rid=id_rec: self._open_wizard(rid))
            hl.addWidget(btn_wiz)

            btn_pdf = QPushButton("🖨")
            btn_pdf.setProperty("secondary", True)
            btn_pdf.setProperty("compact", True)
            btn_pdf.setFixedWidth(32)
            btn_pdf.setToolTip(_tx_ui("Aperçu & impression PDF immédiate du document"))
            btn_pdf.clicked.connect(lambda _=False, rid=id_rec, dk=spec.doc_kind: self._print_dossier(rid, dk))
            hl.addWidget(btn_pdf)

            w_act.setMinimumWidth(btn_main.minimumWidth() + 84)
            self.tbl.setCellWidget(row_idx, 5, w_act)
            self.tbl.setRowHeight(row_idx, 44)

        self.tbl.resizeColumnsToContents()
        if self.tbl.columnWidth(1) < 125:
            self.tbl.setColumnWidth(1, 125)
        if self.tbl.columnWidth(5) < 255:
            self.tbl.setColumnWidth(5, 255)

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
                if callable(self._on_changed):
                    self._on_changed()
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
            if wiz.exec() == QDialog.DialogCode.Accepted and callable(self._on_changed):
                self._on_changed()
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


def _activate_existing_desktop_window() -> bool:
    """Met au premier plan la fenêtre Desktop si elle est déjà ouverte."""
    if os.name != "nt" or read_active_desktop_session() is None:
        return False
    try:
        import ctypes

        user32 = ctypes.windll.user32
        found_hwnd_box: List[int] = []

        @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        def _enum_cb(hwnd: int, _lparam: int) -> bool:
            if not user32.IsWindowVisible(hwnd):
                return True
            buf = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(hwnd, buf, 256)
            t = buf.value or ""
            if ("Module SAV" in t or "وحدة خدمة ما بعد البيع" in t) and "Alertes" not in t and "تنبيهات" not in t:
                found_hwnd_box.append(hwnd)
                return False
            return True

        user32.EnumWindows(_enum_cb, 0)
        if found_hwnd_box:
            found_hwnd = found_hwnd_box[0]
            SW_RESTORE = 9
            if user32.IsIconic(found_hwnd):
                user32.ShowWindow(found_hwnd, SW_RESTORE)
            user32.SetForegroundWindow(found_hwnd)
            return True
    except Exception:
        pass
    return False


def _launch_main_sav_desktop() -> None:
    """Active la fenêtre Desktop existante ou lance SAV_Desktop.exe dans le dossier de travail courant."""
    if _activate_existing_desktop_window():
        return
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
        try:
            init_db = _db_factory()
            app.setLayoutDirection(
                Qt.LayoutDirection.RightToLeft if is_rtl(get_langue()) else Qt.LayoutDirection.LeftToRight
            )
        except Exception:
            init_db = None

        popup = TrayAlertPopupDialog(_db_factory, _launch_main_sav_desktop)

        def _show_popup() -> None:
            popup.refresh_alertes()
            popup.show()
            popup.raise_()
            popup.activateWindow()

        toast_banner = AlertToastBanner(on_click=_show_popup)

        tray = QSystemTrayIcon(icon, app)
        tray.setToolTip(_tx_ui("Module SAV — Agent d'alertes actif"))

        menu = QMenu()
        act_show = QAction(_tx_ui("🔔 Afficher les alertes"), menu)
        act_refresh = QAction(_tx_ui("🔄 Actualiser maintenant"), menu)
        act_open_app = QAction(_tx_ui("📂 Ouvrir Module SAV"), menu)
        act_login = QAction(_tx_ui("👤 Connexion / Changer d'utilisateur"), menu)
        act_quit = QAction(_tx_ui("❌ Quitter l'agent d'alertes"), menu)

        def _retranslate_tray_chrome(nb_alertes: int, nb_critiques: int) -> None:
            lang_cur = get_langue()
            app.setLayoutDirection(Qt.LayoutDirection.RightToLeft if is_rtl(lang_cur) else Qt.LayoutDirection.LeftToRight)
            menu.setLayoutDirection(app.layoutDirection())
            act_refresh.setText(_tx_ui("🔄 Actualiser maintenant"))
            act_open_app.setText(_tx_ui("📂 Ouvrir Module SAV"))
            act_login.setText(_tx_ui("👤 Connexion / Changer d'utilisateur"))
            act_quit.setText(_tx_ui("❌ Quitter l'agent d'alertes"))
            if nb_alertes > 0:
                act_show.setText(_tx_ui(f"🔔 Afficher les alertes ({nb_alertes})"))
                tray.setToolTip(_tx_ui(f"Module SAV — {nb_alertes} alerte(s) ({nb_critiques} critique(s))"))
            else:
                act_show.setText(_tx_ui("🔔 Afficher les alertes (0)"))
                tray.setToolTip(_tx_ui("Module SAV — Aucune alerte active"))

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

        def _tray_notify(title: str, message: str, *, is_critical: bool = False, timeout_ms: int = 8000) -> bool:
            ic = QSystemTrayIcon.MessageIcon.Critical if is_critical else QSystemTrayIcon.MessageIcon.Warning
            tray.showMessage(title, message, ic, timeout_ms)
            toast_banner.show_alert(title, message, is_critical=is_critical, timeout_ms=max(10000, timeout_ms))
            return True

        notifier_box: Dict[str, Any] = {"notifier": None, "last_alertes": []}
        if init_db is not None:
            notifier_box["notifier"] = ServerAlertNotifier(init_db, notify_fn=_tray_notify, cooldown_minutes=60)

        def _poll_tick() -> None:
            try:
                if notifier_box["notifier"] is None:
                    db = _db_factory()
                    notifier_box["notifier"] = ServerAlertNotifier(db, notify_fn=_tray_notify, cooldown_minutes=60)
                notif: ServerAlertNotifier = notifier_box["notifier"]
                set_langue(notif.sav_db.get_langue_interface())
                alertes = notif.sav_db.detecter_alertes()
                critiques = sum(1 for a in alertes if str(a.get("gravite", "")).upper() == "CRITIQUE")
                _retranslate_tray_chrome(len(alertes), critiques)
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
