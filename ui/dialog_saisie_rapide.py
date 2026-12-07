# -*- coding: utf-8 -*-
"""
ui/dialog_saisie_rapide.py — Fenêtre de Saisie Rapide SAV Desktop (1 écran, zéro friction).

Permet à l'accueil ou l'atelier de créer un dossier SAV en quelques secondes avec routage métier
automatique selon le constat sélectionné :
  - « Réglage effectué sur place » : clôture directe (`CLOTURE_LIVRE`) + `BL-SAV-` (sauf dossier payant → Devis).
  - « Pièce de rechange à commander » : nouvelle visite à domicile planifiée (`RDV_VISITE_PLANIFIE`) + Fiche Visite.
  - « Dommage client / hors garantie » : bascule en `HORS_GARANTIE`, passage en `ATTENTE_ACCORD_DEVIS` et ouverture du Devis.
  - « Retour atelier indispensable » : choix immédiat entre Bon d'Enlèvement (`BE-` + créneau) ou Bon de Retour (`BR-`).
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import List, Optional, Set

from PySide6.QtCore import QDate, QDateTime, QThreadPool
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDateTimeEdit,
    QDialog,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QTextEdit,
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
from erp_gateway import PolysoftERPGateway
from models import (
    CanalReception,
    CanalSaisie,
    ERPBonCommandeDTO,
    ERPClientDTO,
    ERPLigneBCDTO,
    ModeIntervention,
    Priorite,
    RoleUtilisateur,
    SAVClient,
    SAVDocument,
    SAVReclamation,
    SAVReclamationLigne,
    SAVRendezVous,
    SourceOrigine,
    StatutDossier,
    StatutRdv,
    TypeDocument,
    TypeGarantie,
    TypeLigne,
    TypeRdv,
)
from sav_database import SAVDatabase
from ui.workers import AsyncWorker


CONSTAT_REGLAGE = "Réglage effectué sur place"
CONSTAT_PIECE_CMD = "Pièce de rechange à commander"
CONSTAT_HORS_GARANTIE = "Dommage client / hors garantie"
CONSTAT_RETOUR_ATELIER = "Retour atelier indispensable"


def _style_constat_button(btn: QPushButton, libelle: str) -> None:
    """Applique un style coloré distinct lorsque le bouton de constat rapide est sélectionné."""
    palettes = {
        CONSTAT_REGLAGE: ("#16A34A", "#15803D", "#15803D"),
        CONSTAT_PIECE_CMD: ("#2563EB", "#1D4ED8", "#1D4ED8"),
        CONSTAT_HORS_GARANTIE: ("#D97706", "#B45309", "#B45309"),
        CONSTAT_RETOUR_ATELIER: ("#DC2626", "#B91C1C", "#B91C1C"),
    }
    bg_chk, bd_chk, bg_chk_hov = palettes.get(libelle, ("#0284C7", "#0369A1", "#0369A1"))
    btn.setStyleSheet(
        f"""
        QPushButton {{
            background-color: #F1F5F9;
            color: #1E293B;
            border: 1px solid #CBD5E1;
            border-radius: 6px;
            padding: 6px 10px;
            font-weight: 500;
        }}
        QPushButton:hover {{
            background-color: #E2E8F0;
            border-color: #94A3B8;
        }}
        QPushButton:checked {{
            background-color: {bg_chk};
            color: #FFFFFF;
            border: 2px solid {bd_chk};
            font-weight: 700;
        }}
        QPushButton:checked:hover {{
            background-color: {bg_chk_hov};
            border-color: {bd_chk};
        }}
        """
    )


def _format_profil_domicile(profil: str) -> str:
    p = (profil or "POLYVALENT").strip().upper()
    if p == "DOMICILE":
        return "Domicile"
    if p == "POLYVALENT":
        return "Domicile/Usine"
    return p


class DialogSaisieRapide(QDialog):
    """Dialogue 1-écran de création ultra-rapide d'un dossier SAV avec routage intelligent par constat."""

    def __init__(
        self,
        db: SAVDatabase,
        erp: Optional[PolysoftERPGateway],
        utilisateur: str,
        role: RoleUtilisateur,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.db = db
        self.erp = erp
        self.utilisateur = utilisateur
        self.role = role
        self.pool = QThreadPool.globalInstance()

        self._erp_client: Optional[ERPClientDTO] = None
        self._selected_bc: Optional[ERPBonCommandeDTO] = None
        self._selected_erp_article: Optional[ERPLigneBCDTO] = None
        self._constats_selectionnes: Set[str] = set()
        self._delai_jours: int = 7

        self.reclamation_creee: Optional[SAVReclamation] = None
        self.pdf_pc_genere: Optional[Path] = None
        self.pdf_visite_genere: Optional[Path] = None
        self.pdf_be_genere: Optional[Path] = None
        self.pdf_br_genere: Optional[Path] = None
        self.pdf_bl_genere: Optional[Path] = None
        self.ouvrir_devis: bool = False

        self.setWindowTitle("⚡ Saisie Rapide SAV (Ctrl+Entrée pour valider)")
        self.resize(780, 760)
        self._build_ui()

        QShortcut(QKeySequence("Ctrl+Return"), self, self._on_submit)
        QShortcut(QKeySequence("Ctrl+Enter"), self, self._on_submit)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)

        # 1. Client (saisie directe ou lookup rapide Polysoft)
        grp_cli = QGroupBox("1. Client (saisie directe ou recherche rapide Polysoft)")
        lay_cli = QVBoxLayout(grp_cli)

        hl_erp = QHBoxLayout()
        self.txt_erp_lookup = QLineEdit()
        self.txt_erp_lookup.setPlaceholderText("Code/nom/tél client ou N° Bon de Commande Polysoft...")
        self.txt_erp_lookup.returnPressed.connect(self._lookup_erp_unified)
        self.btn_lookup_erp = QPushButton("🔍 Chercher (Client / BC)")
        self.btn_lookup_erp.setProperty("secondary", True)
        self.btn_lookup_erp.clicked.connect(self._lookup_erp_unified)
        hl_erp.addWidget(self.txt_erp_lookup, 1)
        hl_erp.addWidget(self.btn_lookup_erp)
        lay_cli.addLayout(hl_erp)

        self.lbl_erp_match = QLabel("")
        self.lbl_erp_match.setStyleSheet("color: #15803D; font-weight: 600;")
        self.lbl_erp_match.setVisible(False)
        lay_cli.addWidget(self.lbl_erp_match)

        self.lst_erp_matches = QListWidget()
        self.lst_erp_matches.setMaximumHeight(120)
        self.lst_erp_matches.setVisible(False)
        self.lst_erp_matches.itemClicked.connect(self._on_erp_match_selected)
        self.lst_erp_matches.itemDoubleClicked.connect(self._on_erp_match_selected)
        lay_cli.addWidget(self.lst_erp_matches)

        form_cli = QFormLayout()
        self.txt_nom = QLineEdit()
        self.txt_nom.setPlaceholderText("Nom / Raison sociale *")
        self.txt_tel = QLineEdit()
        self.txt_tel.setPlaceholderText("Téléphone *")
        self.txt_adr = QLineEdit()
        self.txt_adr.setPlaceholderText("Adresse / Ville")
        self.txt_mf = QLineEdit()
        self.txt_mf.setPlaceholderText("Matricule fiscal (pro)")
        self.txt_cin = QLineEdit()
        self.txt_cin.setPlaceholderText("N° CIN (si code TVA absent — particulier)")
        hl_fisc = QHBoxLayout()
        hl_fisc.addWidget(self.txt_mf, 1)
        hl_fisc.addWidget(self.txt_cin, 1)
        form_cli.addRow("Client * :", self.txt_nom)
        form_cli.addRow("Téléphone :", self.txt_tel)
        form_cli.addRow("Adresse :", self.txt_adr)
        form_cli.addRow("Code TVA / N° CIN :", hl_fisc)
        lay_cli.addLayout(form_cli)
        root.addWidget(grp_cli)

        # 2. Prise en charge initiale, Article & Paramètres d'intervention
        grp_art = QGroupBox("2. Prise en charge initiale, Article && Paramètres d'intervention")
        self.form_art = QFormLayout(grp_art)
        self.cmb_mode = QComboBox()
        self.cmb_mode.addItem("Prise en charge retour usine (Apporter l'article → BR-)", "PRISE_EN_CHARGE_RETOUR")
        self.cmb_mode.addItem("Visite à domicile (Sans réception article)", ModeIntervention.VISITE_DOMICILE)
        self.cmb_mode.addItem("Retour en usine / atelier (Article reçu)", ModeIntervention.RETOUR_USINE)
        self.cmb_mode.currentIndexChanged.connect(self._sync_action_panel)

        self.dt_date_predictive = QDateEdit(QDate.currentDate().addDays(2))
        self.dt_date_predictive.setDisplayFormat("dd/MM/yyyy")
        self.dt_date_predictive.setCalendarPopup(True)

        self.cmb_canal = QComboBox()
        for c in CanalReception:
            self.cmb_canal.addItem(c.value, c)

        self.cmb_priorite = QComboBox()
        for p in Priorite:
            self.cmb_priorite.addItem(p.value, p)

        hl_cp = QHBoxLayout()
        hl_cp.addWidget(self.cmb_canal, 1)
        hl_cp.addWidget(QLabel("Priorité :"))
        hl_cp.addWidget(self.cmb_priorite, 1)

        self.txt_remarques_client = QTextEdit()
        self.txt_remarques_client.setMaximumHeight(65)
        self.txt_remarques_client.setPlaceholderText(
            "Réclamations et remarques du client (ajoutées sur la Fiche de Visite à Domicile)..."
        )

        self.txt_article = QLineEdit()
        self.txt_article.setPlaceholderText("Désignation de l'article (ex: Canapé Milano 3 places) *")
        self.txt_code_art = QLineEdit()
        self.txt_code_art.setPlaceholderText("Code article ERP (optionnel si hors ERP)")
        self.txt_partie = QLineEdit()
        self.txt_partie.setPlaceholderText("Partie défectueuse précise (optionnel — ex: Mécanisme relax droit)")

        self.cmb_garantie = QComboBox()
        self.cmb_garantie.addItem("Sous garantie (Gratuit)", TypeGarantie.SOUS_GARANTIE)
        self.cmb_garantie.addItem("Hors garantie (Payant)", TypeGarantie.HORS_GARANTIE)
        self.cmb_garantie.addItem("Externe / Autre fournisseur (Payant)", TypeGarantie.EXTERNE_PAYANT)
        self.cmb_garantie.currentIndexChanged.connect(self._sync_action_panel)

        self.cmb_agent = QComboBox()
        self.cmb_agent.addItem("Non affecté", None)
        for ag in self.db.lister_agents(profil="DOMICILE"):
            spec = f" ({ag.specialite})" if ag.specialite else ""
            tag = _format_profil_domicile(ag.profil_technicien)
            self.cmb_agent.addItem(f"{ag.nom_complet}{spec} [{tag}]", ag.id_agent)
        self.cmb_agent.currentIndexChanged.connect(self._sync_action_panel)

        self.cmb_agent_atelier = QComboBox()
        self.cmb_agent_atelier.addItem("Non affecté", None)
        for ag in self.db.lister_agents(profil="USINE"):
            spec = f" ({ag.specialite})" if ag.specialite else ""
            tag = _format_profil_domicile(ag.profil_technicien)
            self.cmb_agent_atelier.addItem(f"{ag.nom_complet}{spec} [{tag}]", ag.id_agent)

        self.txt_chauffeur = QComboBox()
        self.txt_chauffeur.setEditable(True)
        self.txt_chauffeur.addItem("")
        for c in self.db.lister_chauffeurs():
            self.txt_chauffeur.addItem(str(c["nom_complet"]))
        le_ch = self.txt_chauffeur.lineEdit()
        if le_ch is not None:
            le_ch.setPlaceholderText("Chauffeur (optionnel)")

        self.txt_camion = QComboBox()
        self.txt_camion.setEditable(True)
        self.txt_camion.addItem("")
        for cm in self.db.lister_camions():
            lbl = f"{cm['matricule']} ({cm['libelle']})" if cm.get("libelle") else str(cm["matricule"])
            self.txt_camion.addItem(lbl)
        le_cam = self.txt_camion.lineEdit()
        if le_cam is not None:
            le_cam.setPlaceholderText("Camion / Matricule (optionnel)")
        self.txt_chauffeur.currentTextChanged.connect(self._on_chauffeur_changed)
        self.w_transport = QWidget()
        hl_tr = QHBoxLayout(self.w_transport)
        hl_tr.setContentsMargins(0, 0, 0, 0)
        hl_tr.addWidget(self.txt_chauffeur, 1)
        hl_tr.addWidget(self.txt_camion, 1)

        self.cmb_fournisseur = QComboBox()
        self.cmb_fournisseur.setEditable(True)
        self.cmb_fournisseur.addItem("")
        for f_nom in self.db.lister_fournisseurs_connus():
            self.cmb_fournisseur.addItem(f_nom)
        le_f = self.cmb_fournisseur.lineEdit()
        if le_f is not None:
            le_f.setPlaceholderText("Auto Polysoft ou saisir si absent...")

        self.form_art.addRow("Mode d'intervention :", self.cmb_mode)
        self.form_art.addRow("Date prédictive :", self.dt_date_predictive)
        self.form_art.addRow("Canal de réception :", hl_cp)
        self.form_art.addRow("Réclamations & remarques client :", self.txt_remarques_client)
        self.form_art.addRow("Article * :", self.txt_article)
        self.form_art.addRow("Code ERP :", self.txt_code_art)
        self.form_art.addRow("Fournisseur :", self.cmb_fournisseur)
        self.form_art.addRow("Garantie :", self.cmb_garantie)
        self.form_art.addRow("Technicien visite domicile :", self.cmb_agent)
        self.form_art.addRow("Technicien usine / atelier :", self.cmb_agent_atelier)
        self.form_art.addRow("Chauffeur / Camion :", self.w_transport)
        self.form_art.addRow("Partie libre :", self.txt_partie)
        root.addWidget(grp_art)

        # 3. Puces constats rapides (1 clic) + Grand champ Constat / Panne
        self.grp_panne = QGroupBox("3. Constats rapides (1 clic) && Description détaillée de la panne")
        lay_panne = QVBoxLayout(self.grp_panne)

        grid_chips = QGridLayout()
        self._constat_buttons: dict[str, QPushButton] = {}
        constats = self.db.lister_constats_rapides(actifs_seulement=True)
        for i, c in enumerate(constats):
            btn = QPushButton(c.libelle)
            btn.setCheckable(True)
            _style_constat_button(btn, c.libelle)
            btn.toggled.connect(lambda checked, lib=c.libelle: self._toggle_constat(lib, checked))
            self._constat_buttons[c.libelle] = btn
            grid_chips.addWidget(btn, i // 3, i % 3)
        lay_panne.addLayout(grid_chips)

        self.txt_panne = QTextEdit()
        self.txt_panne.setMinimumHeight(80)
        self.txt_panne.setMaximumHeight(115)
        self.txt_panne.setPlaceholderText(
            "Complétez ou détaillez la panne constatée (les puces cochées sont ajoutées automatiquement)..."
        )
        lay_panne.addWidget(self.txt_panne)
        root.addWidget(self.grp_panne)

        # 4. Suite / Document automatique selon le constat sélectionné
        self.grp_suite = QGroupBox("4. Suite automatique && Document à générer")
        vl_suite = QVBoxLayout(self.grp_suite)

        self.lbl_workflow_info = QLabel("")
        self.lbl_workflow_info.setWordWrap(True)
        self.lbl_workflow_info.setStyleSheet("color: #1E3A5F; font-weight: 600;")
        vl_suite.addWidget(self.lbl_workflow_info)

        # Choix Bon de Retour (BR-) vs Bon d'Enlèvement (BE-) pour Retour atelier
        self.w_doc_atelier = QWidget()
        hl_doc_at = QHBoxLayout(self.w_doc_atelier)
        hl_doc_at.setContentsMargins(0, 0, 0, 0)
        hl_doc_at.addWidget(QLabel("Document atelier :"))
        self.rad_br = QRadioButton("Bon de Retour (BR-)")
        self.rad_be = QRadioButton("Bon d'Enlèvement (BE-)")
        self.rad_br.setChecked(True)
        self.rad_br.toggled.connect(self._sync_action_panel)
        self.rad_be.toggled.connect(self._sync_action_panel)
        hl_doc_at.addWidget(self.rad_br)
        hl_doc_at.addWidget(self.rad_be)
        hl_doc_at.addStretch()
        vl_suite.addWidget(self.w_doc_atelier)

        # Créneau RDV (Nouvelle visite à domicile ou Enlèvement camion BE-)
        self.w_rdv_slot = QWidget()
        hl_slot = QHBoxLayout(self.w_rdv_slot)
        hl_slot.setContentsMargins(0, 0, 0, 0)
        self.lbl_slot_title = QLabel("Créneau prévu :")
        now_qt = QDateTime.currentDateTime()
        self.dt_slot_debut = QDateTimeEdit(now_qt.addSecs(2 * 3600))
        self.dt_slot_debut.setDisplayFormat("dd/MM/yyyy HH:mm")
        self.dt_slot_debut.setCalendarPopup(True)
        self.dt_slot_fin = QDateTimeEdit(now_qt.addSecs(4 * 3600))
        self.dt_slot_fin.setDisplayFormat("dd/MM/yyyy HH:mm")
        self.dt_slot_fin.setCalendarPopup(True)
        hl_slot.addWidget(self.lbl_slot_title)
        hl_slot.addWidget(self.dt_slot_debut)
        hl_slot.addWidget(QLabel("→"))
        hl_slot.addWidget(self.dt_slot_fin)
        hl_slot.addStretch()
        vl_suite.addWidget(self.w_rdv_slot)

        # Date réelle de passage technicien (Réglage effectué sur place)
        self.w_passage_reel = QWidget()
        hl_pass = QHBoxLayout(self.w_passage_reel)
        hl_pass.setContentsMargins(0, 0, 0, 0)
        hl_pass.addWidget(QLabel("Date / heure réelle de passage :"))
        self.dt_passage_reel = QDateTimeEdit(now_qt)
        self.dt_passage_reel.setDisplayFormat("dd/MM/yyyy HH:mm")
        self.dt_passage_reel.setCalendarPopup(True)
        hl_pass.addWidget(self.dt_passage_reel)
        hl_pass.addStretch()
        vl_suite.addWidget(self.w_passage_reel)

        self.chk_emit_br = QCheckBox("Émettre && ouvrir l'aperçu du document immédiatement")
        self.chk_emit_br.setChecked(True)
        vl_suite.addWidget(self.chk_emit_br)
        root.addWidget(self.grp_suite)

        # Boutons finaux
        hl_act = QHBoxLayout()
        hl_act.addStretch()
        btn_cancel = QPushButton("Annuler")
        btn_cancel.setProperty("secondary", True)
        btn_cancel.clicked.connect(self.reject)
        self.btn_submit = QPushButton("⚡ Créer le dossier SAV")
        self.btn_submit.clicked.connect(self._on_submit)
        hl_act.addWidget(btn_cancel)
        hl_act.addWidget(self.btn_submit)
        root.addLayout(hl_act)

        self._sync_action_panel()

    def _mode_selection_kind(self) -> str:
        raw = self.cmb_mode.currentData()
        if raw == "PRISE_EN_CHARGE_RETOUR":
            return "PRISE_EN_CHARGE_RETOUR"
        if raw == ModeIntervention.RETOUR_USINE:
            return "ARTICLE_RECU"
        return "VISITE"

    def _resolve_workflow_kind(self) -> str:
        """
        Détermine le parcours métier exact à exécuter selon les constats cochés et le mode :
          - 'CLOTURE_SUR_PLACE' : Réglage effectué sur place (sous garantie) → CLOTURE_LIVRE + BL-SAV-.
          - 'DEVIS'             : Dommage client / hors garantie (sans retour atelier) → ATTENTE_ACCORD_DEVIS + Devis.
          - 'RETOUR_BE'         : Retour atelier avec Bon d'Enlèvement (BE- + créneau enlèvement).
          - 'RETOUR_BR'         : Retour atelier avec Bon de Retour (BR-).
          - 'NOUVELLE_VISITE'   : Pièce de rechange à commander / Visite domicile → RDV_VISITE_PLANIFIE + Fiche Visite.
        """
        mode_key = self._mode_selection_kind()
        if mode_key == "VISITE":
            if self.cmb_agent.currentData() is None:
                return "PRISE_EN_CHARGE"
            return "NOUVELLE_VISITE"
        if mode_key == "PRISE_EN_CHARGE_RETOUR":
            return "RETOUR_BE" if self.rad_be.isChecked() else "RETOUR_BR"

        sel = self._constats_selectionnes
        has_reglage = CONSTAT_REGLAGE in sel
        has_piece = CONSTAT_PIECE_CMD in sel
        has_hg = CONSTAT_HORS_GARANTIE in sel
        has_retour = CONSTAT_RETOUR_ATELIER in sel

        garantie_courante = TypeGarantie(self.cmb_garantie.currentData())
        code_art = self.txt_code_art.text().strip()
        est_payant = has_hg or garantie_courante != TypeGarantie.SOUS_GARANTIE or not code_art

        if has_reglage and not est_payant:
            return "CLOTURE_SUR_PLACE"
        if has_retour:
            return "RETOUR_BE" if self.rad_be.isChecked() else "RETOUR_BR"
        if has_hg or (has_reglage and est_payant):
            return "DEVIS"
        if has_piece:
            return "NOUVELLE_VISITE"

        return "RETOUR_BE" if self.rad_be.isChecked() else "RETOUR_BR"

    def _adapt_window_size(self) -> None:
        """Adapte dynamiquement la taille de la fenêtre aux champs actuellement visibles."""
        self.adjustSize()
        scr = self.screen()
        if scr is not None:
            avail = scr.availableGeometry()
            w = max(720, min(self.sizeHint().width() + 24, int(avail.width() * 0.92)))
            h = min(max(480, self.sizeHint().height() + 16), int(avail.height() * 0.90))
            self.resize(w, h)

    def _toggle_constat(self, libelle: str, checked: bool) -> None:
        exclusifs = {
            CONSTAT_REGLAGE: [CONSTAT_RETOUR_ATELIER, CONSTAT_PIECE_CMD],
            CONSTAT_RETOUR_ATELIER: [CONSTAT_REGLAGE],
            CONSTAT_PIECE_CMD: [CONSTAT_REGLAGE],
        }
        if checked:
            for opp in exclusifs.get(libelle, []):
                if opp in self._constat_buttons and self._constat_buttons[opp].isChecked():
                    self._constat_buttons[opp].setChecked(False)
            self._constats_selectionnes.add(libelle)

            # Ajustements automatiques cohérents sur Mode & Garantie
            if libelle in (CONSTAT_REGLAGE, CONSTAT_PIECE_CMD):
                idx_m = self.cmb_mode.findData(ModeIntervention.VISITE_DOMICILE)
                if idx_m >= 0:
                    self.cmb_mode.setCurrentIndex(idx_m)
            elif libelle == CONSTAT_RETOUR_ATELIER:
                idx_m = self.cmb_mode.findData(ModeIntervention.RETOUR_USINE)
                if idx_m >= 0:
                    self.cmb_mode.setCurrentIndex(idx_m)
            elif libelle == CONSTAT_HORS_GARANTIE:
                cur_g = TypeGarantie(self.cmb_garantie.currentData())
                if cur_g == TypeGarantie.SOUS_GARANTIE:
                    idx_g = self.cmb_garantie.findData(TypeGarantie.HORS_GARANTIE)
                    if idx_g >= 0:
                        self.cmb_garantie.setCurrentIndex(idx_g)
        else:
            self._constats_selectionnes.discard(libelle)
        btn = self._constat_buttons.get(libelle)
        if btn is not None:
            btn.setText(f"✓ {libelle}" if checked else libelle)
        self._sync_action_panel()

    def _sync_action_panel(self) -> None:
        kind = self._resolve_workflow_kind()
        has_hg = CONSTAT_HORS_GARANTIE in self._constats_selectionnes

        self.w_doc_atelier.setVisible(kind in ("RETOUR_BE", "RETOUR_BR"))
        self.w_rdv_slot.setVisible(kind in ("NOUVELLE_VISITE", "RETOUR_BE"))
        self.w_passage_reel.setVisible(kind == "CLOTURE_SUR_PLACE")

        mode_key = self._mode_selection_kind()
        article_recu = mode_key == "ARTICLE_RECU"
        pec_retour = mode_key == "PRISE_EN_CHARGE_RETOUR"
        sans_planif_effectif = (mode_key == "VISITE") and (self.cmb_agent.currentData() is None)
        self.form_art.setRowVisible(self.dt_date_predictive, sans_planif_effectif)
        if article_recu:
            self.cmb_agent.setCurrentIndex(0)
            self.cmb_agent.setEnabled(False)
            self.form_art.setRowVisible(self.cmb_agent, False)
            self.cmb_agent_atelier.setEnabled(True)
            self.form_art.setRowVisible(self.cmb_agent_atelier, True)
            self.form_art.setRowVisible(self.w_transport, False)
            self.txt_remarques_client.setEnabled(False)
            self.form_art.setRowVisible(self.txt_remarques_client, False)
            self.form_art.setRowVisible(self.txt_partie, True)
            self.grp_panne.setVisible(True)
        elif pec_retour:
            self.cmb_agent.setEnabled(True)
            self.form_art.setRowVisible(self.cmb_agent, True)
            self.cmb_agent_atelier.setCurrentIndex(0)
            self.cmb_agent_atelier.setEnabled(False)
            self.form_art.setRowVisible(self.cmb_agent_atelier, False)
            self.form_art.setRowVisible(self.w_transport, True)
            self.txt_remarques_client.setEnabled(True)
            self.form_art.setRowVisible(self.txt_remarques_client, True)
            self.form_art.setRowVisible(self.txt_partie, False)
            self.grp_panne.setVisible(False)
        else:
            self.cmb_agent.setEnabled(True)
            self.form_art.setRowVisible(self.cmb_agent, True)
            self.cmb_agent_atelier.setCurrentIndex(0)
            self.cmb_agent_atelier.setEnabled(False)
            self.form_art.setRowVisible(self.cmb_agent_atelier, False)
            self.form_art.setRowVisible(self.w_transport, self.cmb_agent.currentData() is not None)
            self.txt_remarques_client.setEnabled(True)
            self.form_art.setRowVisible(self.txt_remarques_client, True)
            self.form_art.setRowVisible(self.txt_partie, False)
            self.grp_panne.setVisible(False)

        if kind == "PRISE_EN_CHARGE":
            self.lbl_workflow_info.setText(
                "📋 Prise en charge initiale sans planification → Le dossier est créé au statut PRISE_EN_CHARGE avec date prédictive et Accusé de Prise en Charge (PC-SAV-) avant la Fiche de Visite."
            )
            self.chk_emit_br.setText("Générer && ouvrir l'Accusé de Prise en Charge (PC-SAV-) immédiatement")
            self.btn_submit.setText("📋 Créer && Émettre PC-SAV-")
        elif kind == "CLOTURE_SUR_PLACE":
            self.lbl_workflow_info.setText(
                "✅ Réglage effectué sur place → Le dossier sera créé et clôturé immédiatement (CLOTURE_LIVRE)."
            )
            self.chk_emit_br.setText("Émettre && ouvrir l'aperçu du Bon de Livraison (BL-SAV-) immédiatement")
            self.btn_submit.setText("✓ Créer && Clôturer le dossier")
        elif kind == "NOUVELLE_VISITE":
            self.lbl_slot_title.setText("Nouvelle visite prévue :")
            self.lbl_workflow_info.setText(
                "🏠 Pièce à commander / Visite domicile → Le dossier passe en RDV_VISITE_PLANIFIE avec une nouvelle visite à pourvoir."
            )
            self.chk_emit_br.setText("Générer && ouvrir l'aperçu de la Fiche de Visite à Domicile")
            self.btn_submit.setText("🏠 Créer && Planifier la visite")
        elif kind == "DEVIS":
            self.lbl_workflow_info.setText(
                "📄 Dommage client / Hors garantie → Le dossier passe en ATTENTE_ACCORD_DEVIS et ouvre le Devis SAV (DEV-SAV-)."
            )
            self.chk_emit_br.setText("Ouvrir la fenêtre Devis && Règlements immédiatement après création")
            self.btn_submit.setText("📄 Créer && Générer le Devis")
        elif kind == "RETOUR_BE":
            self.lbl_slot_title.setText("Enlèvement prévu :")
            extra = " (+ ouverture Devis car hors garantie)" if has_hg else ""
            self.lbl_workflow_info.setText(
                f"🚚 Retour atelier (Enlèvement) → Le dossier passe en ENLEVEMENT_PLANIFIE avec Bon d'Enlèvement (BE-){extra}."
            )
            self.chk_emit_br.setText("Émettre && ouvrir l'aperçu du Bon d'Enlèvement (BE-) immédiatement")
            self.btn_submit.setText("🚚 Créer && Émettre le BE-")
        else:
            extra = " (+ ouverture Devis car hors garantie)" if has_hg else ""
            self.lbl_workflow_info.setText(
                f"📦 Retour atelier → Le dossier passe en BON_RETOUR_EMIS avec Bon de Retour (BR-){extra}."
            )
            self.chk_emit_br.setText("Émettre && ouvrir l'aperçu du Bon de Retour (BR-) immédiatement")
            self.btn_submit.setText("⚡ Créer le dossier SAV")
        self._adapt_window_size()

    def _on_erp_error(self, exc: Exception) -> None:
        QMessageBox.warning(self, "Erreur Polysoft", str(exc))

    def _lookup_erp_unified(self) -> None:
        if not self.erp:
            QMessageBox.information(self, "Polysoft hors ligne", "Passerelle Polysoft indisponible — saisissez manuellement.")
            return
        q = self.txt_erp_lookup.text().strip()
        if not q:
            return

        def _fetch():
            assert self.erp is not None
            return self.erp.rechercher_clients(q, 15), self.erp.rechercher_bc(numero_bc=q, limit=15)

        worker = AsyncWorker(_fetch)
        worker.signals.finished.connect(self._on_erp_unified_found)
        worker.signals.error.connect(self._on_erp_error)
        self.pool.start(worker)

    def _on_erp_unified_found(self, data) -> None:
        clients, bcs = data
        self.lst_erp_matches.clear()
        if not clients and not bcs:
            self.lst_erp_matches.setVisible(False)
            self.lbl_erp_match.setVisible(False)
            QMessageBox.information(self, "Polysoft", "Aucun client ni Bon de Commande trouvé pour cette recherche.")
            return
        if len(bcs) == 1 and not clients:
            self._load_bc_details(bcs[0])
            return
        if len(clients) == 1 and not bcs:
            self._apply_erp_client(clients[0])
            return
        self.lbl_erp_match.setStyleSheet("color: #1D4ED8; font-weight: 600;")
        self.lbl_erp_match.setText(
            f"{len(clients)} client(s) et {len(bcs)} BC trouvé(s) — cliquez sur l'élément à sélectionner :"
        )
        self.lbl_erp_match.setVisible(True)
        for bc in bcs:
            item = QListWidgetItem(f"[BC] {bc.numero_bc} — {bc.nom_client} ({bc.date_bc or '-'})")
            item.setData(1000, bc)
            self.lst_erp_matches.addItem(item)
        for cli in clients:
            tel = cli.telephone or cli.telephone_2 or "-"
            ville = f" | {cli.ville}" if cli.ville else ""
            item = QListWidgetItem(f"[CLIENT] {cli.code_client} — {cli.nom_raison_sociale} | Tél: {tel}{ville}")
            item.setData(1000, cli)
            self.lst_erp_matches.addItem(item)
        self.lst_erp_matches.setVisible(True)

    def _lookup_client_erp(self) -> None:
        if not self.erp:
            QMessageBox.information(self, "Polysoft hors ligne", "Passerelle Polysoft indisponible — saisissez le client manuellement.")
            return
        q = self.txt_erp_lookup.text().strip()
        if not q:
            return
        worker = AsyncWorker(self.erp.rechercher_clients, q, 25)
        worker.signals.finished.connect(self._on_erp_clients_found)
        worker.signals.error.connect(self._on_erp_error)
        self.pool.start(worker)

    def _lookup_bc_erp(self) -> None:
        if not self.erp:
            QMessageBox.information(self, "Polysoft hors ligne", "Passerelle Polysoft indisponible — saisissez manuellement.")
            return
        q = self.txt_erp_lookup.text().strip()
        if not q:
            return
        worker = AsyncWorker(self.erp.rechercher_bc, numero_bc=q, limit=25)
        worker.signals.finished.connect(self._on_erp_bcs_found)
        worker.signals.error.connect(self._on_erp_error)
        self.pool.start(worker)

    def _apply_erp_client(self, cli: ERPClientDTO, keep_list: bool = False) -> None:
        self._erp_client = cli
        self.txt_nom.setText(cli.nom_raison_sociale)
        self.txt_tel.setText(cli.telephone or cli.telephone_2)
        self.txt_adr.setText(f"{cli.adresse} {cli.ville}".strip())
        self.txt_mf.setText(cli.matricule_fiscal or "")
        self.txt_cin.setText(cli.cin or "")
        self.lbl_erp_match.setStyleSheet("color: #15803D; font-weight: 600;")
        self.lbl_erp_match.setText(f"✓ Client Polysoft lié : {cli.code_client} — {cli.nom_raison_sociale}")
        self.lbl_erp_match.setVisible(True)
        if not keep_list:
            self.lst_erp_matches.setVisible(False)

    def _apply_erp_article(self, art: ERPLigneBCDTO) -> None:
        self._selected_erp_article = art
        self.txt_article.setText(art.designation)
        self.txt_code_art.setText(art.code_article)
        self.cmb_fournisseur.setCurrentText((art.fournisseur or "").strip())
        if CONSTAT_HORS_GARANTIE not in self._constats_selectionnes:
            idx = self.cmb_garantie.findData(art.statut_garantie_calcule)
            if idx >= 0:
                self.cmb_garantie.setCurrentIndex(idx)
        self.lbl_erp_match.setStyleSheet("color: #15803D; font-weight: 600;")
        bc_txt = self._selected_bc.numero_bc if self._selected_bc else art.numero_bc
        self.lbl_erp_match.setText(
            f"✓ BC {bc_txt} — Article : {art.code_article} ({art.statut_garantie_calcule.value})"
        )
        self.lbl_erp_match.setVisible(True)
        self.lst_erp_matches.setVisible(False)
        self._sync_action_panel()

    def _load_bc_details(self, bc: ERPBonCommandeDTO) -> None:
        if not self.erp:
            return
        self._selected_bc = bc

        def _fetch():
            assert self.erp is not None
            gar_def = self.db.get_duree_garantie_defaut_mois()
            return self.erp.get_client(bc.code_client), self.erp.get_lignes_bc(bc.numero_bc, duree_garantie_defaut_mois=gar_def)

        worker = AsyncWorker(_fetch)
        worker.signals.finished.connect(self._on_bc_details_loaded)
        worker.signals.error.connect(self._on_erp_error)
        self.pool.start(worker)

    def _on_bc_details_loaded(self, data) -> None:
        cli, lignes = data
        if cli:
            self._apply_erp_client(cli, keep_list=len(lignes) > 1)
        self.lst_erp_matches.clear()
        if not lignes:
            self.lst_erp_matches.setVisible(False)
            return
        if len(lignes) == 1:
            self._apply_erp_article(lignes[0])
            return
        self.lbl_erp_match.setStyleSheet("color: #1D4ED8; font-weight: 600;")
        self.lbl_erp_match.setText(f"{len(lignes)} articles sur ce BC — cliquez sur l'article concerné :")
        self.lbl_erp_match.setVisible(True)
        for art in lignes:
            item = QListWidgetItem(
                f"[ARTICLE] {art.code_article} — {art.designation} | {art.statut_garantie_calcule.value}"
            )
            item.setData(1000, art)
            self.lst_erp_matches.addItem(item)
        self.lst_erp_matches.setVisible(True)

    def _on_erp_bcs_found(self, bcs: List[ERPBonCommandeDTO]) -> None:
        self.lst_erp_matches.clear()
        if not bcs:
            self.lst_erp_matches.setVisible(False)
            self.lbl_erp_match.setVisible(False)
            QMessageBox.information(self, "Polysoft", "Aucun Bon de Commande trouvé pour ce numéro.")
            return
        if len(bcs) == 1:
            self._load_bc_details(bcs[0])
            return
        self.lbl_erp_match.setStyleSheet("color: #1D4ED8; font-weight: 600;")
        self.lbl_erp_match.setText(f"{len(bcs)} Bons de Commande trouvés — cliquez sur celui à charger :")
        self.lbl_erp_match.setVisible(True)
        for bc in bcs:
            item = QListWidgetItem(f"[BC] {bc.numero_bc} — {bc.nom_client} ({bc.date_bc or '-'})")
            item.setData(1000, bc)
            self.lst_erp_matches.addItem(item)
        self.lst_erp_matches.setVisible(True)

    def _on_erp_clients_found(self, clients: List[ERPClientDTO]) -> None:
        self.lst_erp_matches.clear()
        if not clients:
            self.lst_erp_matches.setVisible(False)
            self.lbl_erp_match.setVisible(False)
            QMessageBox.information(self, "Polysoft", "Aucun client trouvé pour cette recherche.")
            return
        if len(clients) == 1:
            self._apply_erp_client(clients[0])
            return

        # Plusieurs résultats : afficher la liste et laisser l'utilisateur choisir
        self.lbl_erp_match.setStyleSheet("color: #1D4ED8; font-weight: 600;")
        self.lbl_erp_match.setText(f"{len(clients)} clients trouvés — cliquez sur celui à sélectionner :")
        self.lbl_erp_match.setVisible(True)
        for cli in clients:
            tel = cli.telephone or cli.telephone_2 or "-"
            ville = f" | {cli.ville}" if cli.ville else ""
            item = QListWidgetItem(f"{cli.code_client} — {cli.nom_raison_sociale} | Tél: {tel}{ville}")
            item.setData(1000, cli)
            self.lst_erp_matches.addItem(item)
        self.lst_erp_matches.setVisible(True)

    def _on_erp_match_selected(self, item: QListWidgetItem) -> None:
        payload = item.data(1000)
        if isinstance(payload, ERPClientDTO):
            self._apply_erp_client(payload)
        elif isinstance(payload, ERPBonCommandeDTO):
            self._load_bc_details(payload)
        elif isinstance(payload, ERPLigneBCDTO):
            self._apply_erp_article(payload)

    def _on_chauffeur_changed(self, nom_chauffeur: str) -> None:
        cam_def = self.db.get_camion_defaut_chauffeur(nom_chauffeur)
        if cam_def:
            if self.txt_camion.findText(cam_def) < 0:
                self.txt_camion.addItem(cam_def)
            self.txt_camion.setCurrentText(cam_def)

    def _nom_agent_selectionne(self, id_agent: Optional[int]) -> Optional[str]:
        if id_agent is None:
            return None
        for ag in self.db.lister_agents(actifs_seulement=False):
            if ag.id_agent == id_agent:
                return ag.nom_complet
        return None

    def _on_submit(self) -> None:
        nom = self.txt_nom.text().strip()
        art = self.txt_article.text().strip()
        if not nom or not art:
            QMessageBox.warning(self, "Champs obligatoires", "Veuillez renseigner au minimum le nom du client et l'article.")
            return

        kind = self._resolve_workflow_kind()
        id_agent = self.cmb_agent.currentData()
        id_agent_atelier = self.cmb_agent_atelier.currentData()
        mode_key = self._mode_selection_kind()
        article_recu = mode_key == "ARTICLE_RECU"
        sans_planif = (mode_key == "VISITE") and (id_agent is None)
        if article_recu:
            if id_agent_atelier is None:
                QMessageBox.warning(
                    self,
                    "Technicien usine obligatoire",
                    "Sélectionnez un technicien usine / atelier lorsque l'article est reçu à la création.",
                )
                return
            id_agent = None
        elif sans_planif:
            id_agent = None
            id_agent_atelier = None
        else:
            id_agent_atelier = None

        if kind in ("NOUVELLE_VISITE", "RETOUR_BE"):
            dt_deb = datetime.fromtimestamp(self.dt_slot_debut.dateTime().toSecsSinceEpoch())
            dt_fin = datetime.fromtimestamp(self.dt_slot_fin.dateTime().toSecsSinceEpoch())
            if dt_fin <= dt_deb:
                QMessageBox.warning(self, "Créneau invalide", "L'heure de fin doit être postérieure à l'heure de début.")
                return
        else:
            dt_deb = dt_fin = datetime.now()

        if self._erp_client:
            client = SAVClient.from_erp_dto(self._erp_client)
            client.telephone = self.txt_tel.text().strip()
            client.adresse = self.txt_adr.text().strip()
            client.matricule_fiscal = self.txt_mf.text().strip() or None
            client.cin = self.txt_cin.text().strip() or None
            source = SourceOrigine.BC_ERP if self._selected_bc else SourceOrigine.CLIENT_ERP
        else:
            client = SAVClient(
                nom_raison_sociale=nom,
                est_externe=True,
                telephone=self.txt_tel.text().strip(),
                adresse=self.txt_adr.text().strip(),
                matricule_fiscal=self.txt_mf.text().strip() or None,
                cin=self.txt_cin.text().strip() or None,
            )
            source = SourceOrigine.EXTERNE

        code_art = self.txt_code_art.text().strip() or None
        garantie = TypeGarantie(self.cmb_garantie.currentData())
        if CONSTAT_HORS_GARANTIE in self._constats_selectionnes and garantie == TypeGarantie.SOUS_GARANTIE:
            garantie = TypeGarantie.HORS_GARANTIE

        if code_art and garantie != TypeGarantie.EXTERNE_PAYANT:
            type_ligne = TypeLigne.ARTICLE_ERP
        else:
            type_ligne = TypeLigne.ARTICLE_EXTERNE
            garantie = TypeGarantie.EXTERNE_PAYANT

        mode_final = (
            ModeIntervention.RETOUR_USINE
            if kind in ("RETOUR_BR", "RETOUR_BE")
            else ModeIntervention.VISITE_DOMICILE
        )

        partie = self.txt_partie.text().strip() or None
        constats_sorted = sorted(self._constats_selectionnes)
        parties_panne: List[str] = []
        if constats_sorted:
            parties_panne.append("Constats : " + " | ".join(constats_sorted))
        if self.txt_panne.toPlainText().strip():
            parties_panne.append(self.txt_panne.toPlainText().strip())
        desc_panne = "\n".join(parties_panne)
        if article_recu and not desc_panne:
            QMessageBox.warning(
                self,
                "Constats obligatoires",
                "Renseignez au moins un constat ou la description de la panne lorsque l'article est reçu à la création.",
            )
            return

        # Contrôle doublons RG-17 (client ERP ou externe via nom/téléphone)
        doublons = self.db.verifier_doublon_ouvert(
            code_client_erp=client.code_client_erp,
            code_article_erp=code_art if type_ligne == TypeLigne.ARTICLE_ERP else None,
            designation=art,
            nom_client=client.nom_raison_sociale,
            telephone=client.telephone,
        )
        if doublons:
            rep = QMessageBox.question(
                self,
                "Alerte doublon (RG-17)",
                f"Un dossier non clôturé existe déjà ({', '.join(doublons)}) pour cet article. Continuer quand même ?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if rep != QMessageBox.StandardButton.Yes:
                return

        chauf = None if article_recu else (self.txt_chauffeur.currentText().strip() or None)
        cam = None if article_recu else (self.txt_camion.currentText().strip() or None)
        nom_soc = self.db.get_nom_societe_polysoft()
        dt_reel = datetime.fromtimestamp(self.dt_passage_reel.dateTime().toSecsSinceEpoch())

        try:
            ligne = SAVReclamationLigne(
                type_ligne=type_ligne,
                code_article_erp=code_art if type_ligne == TypeLigne.ARTICLE_ERP else None,
                designation=art,
                famille=self._selected_erp_article.famille if self._selected_erp_article else "",
                fournisseur=(
                    self.cmb_fournisseur.currentText().strip()
                    or (self._selected_erp_article.fournisseur if self._selected_erp_article else "")
                ),
                quantite=Decimal("1.000"),
                date_livraison_origine=self._selected_erp_article.date_livraison_bl if self._selected_erp_article else None,
                date_fin_garantie=self._selected_erp_article.date_fin_garantie if self._selected_erp_article else None,
                est_partie_libre=bool(partie),
                libelle_partie=partie,
                description_panne=desc_panne,
                type_garantie_calcule=garantie,
                type_garantie_retenu=garantie,
            )
            rec = SAVReclamation(
                numero_dossier="",
                source_origine=source,
                mode_intervention=mode_final,
                client=client,
                canal_reception=CanalReception(self.cmb_canal.currentData()),
                priorite=Priorite(self.cmb_priorite.currentData()),
                numero_bc_erp=self._selected_bc.numero_bc if self._selected_bc else None,
                date_bc_erp=self._selected_bc.date_bc if self._selected_bc else None,
                magasin_bc_erp=self._selected_bc.depot if self._selected_bc else None,
                adresse_intervention=self.txt_adr.text().strip() or client.adresse,
                remarques_client=(
                    self.txt_remarques_client.toPlainText().strip()
                    if not article_recu
                    else ""
                ),
                date_visite_predictive=(
                    date(
                        self.dt_date_predictive.date().year(),
                        self.dt_date_predictive.date().month(),
                        self.dt_date_predictive.date().day(),
                    )
                    if sans_planif
                    else None
                ),
                id_agent_affecte=id_agent,
                id_agent_atelier=id_agent_atelier,
                lignes=[ligne],
                date_creation=datetime.now(),
            )
            entete = self.db.get_entete_polysoft(rec.magasin_bc_erp)
            constats_ref = [c.libelle for c in self.db.lister_constats_rapides(actifs_seulement=True)]
            nom_tech = self._nom_agent_selectionne(id_agent)
            emettre_doc = self.chk_emit_br.isChecked()
            parcours_cible = "OUVERT" if (kind == "RETOUR_BR" and not emettre_doc) else kind

            res = self.db.creer_reclamation_parcours_atomique(
                reclamation=rec,
                utilisateur=self.utilisateur,
                role=self.role,
                parcours=parcours_cible,
                constats_rapides=constats_sorted,
                compte_rendu=self.txt_panne.toPlainText().strip() or None,
                chauffeur=chauf,
                camion=cam,
                dt_rdv_debut=dt_deb,
                dt_rdv_fin=dt_fin,
                dt_passage_reelle=dt_reel,
                emettre_document=emettre_doc,
                generer_pdf_pc_fn=lambda r, d, p: generer_fiche_prise_en_charge_pdf(
                    r, d, p, nom_societe=nom_soc, entete_lignes=entete or None,
                ),
                generer_pdf_visite_fn=lambda r, p: generer_fiche_visite_pdf(
                    r, p, nom_societe=nom_soc, entete_lignes=entete or None,
                    nom_technicien=nom_tech, constats_reference=constats_ref or None,
                ),
                generer_pdf_be_fn=lambda r, d, p: generer_bon_enlevement_pdf(
                    r, d, p, nom_societe=nom_soc, entete_lignes=entete or None,
                ),
                generer_pdf_br_fn=lambda r, d, p: generer_bon_retour_pdf(
                    r, d, p, nom_societe=nom_soc, entete_lignes=entete or None,
                ),
                generer_pdf_bl_fn=lambda r, d, p: generer_bl_reparation_pdf(
                    r, d, p, nom_societe=nom_soc, entete_lignes=entete or None,
                ),
            )
            self.reclamation_creee = res["rec"]
            self.pdf_pc_genere = res.get("pdf_pc")
            self.pdf_visite_genere = res["pdf_visite"]
            self.pdf_be_genere = res["pdf_be"]
            self.pdf_br_genere = res["pdf_br"]
            self.pdf_bl_genere = res["pdf_bl"]
            self.ouvrir_devis = bool(res["ouvrir_devis"])
        except Exception as exc:
            QMessageBox.warning(
                self,
                "Création annulée (aucune donnée enregistrée)",
                str(exc),
            )
            return

        self.accept()
