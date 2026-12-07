# -*- coding: utf-8 -*-
"""
ui/wizard_reclamation.py — Assistant complet multi-étapes (QWizard 4 étapes) de création SAV.

Couvre 100 % du parcours Cahier des Charges v2.2 :
  - Étape 1 : Identification Client & Commande (Cas A Client ERP / Cas B BC ERP / Cas C Hors ERP).
  - Étape 2 : Sélection Multi-Articles, Garantie + Dérogation (RG-20), Ligne libre (RG-14),
              Puces constats rapides & grand champ Constat / Panne.
  - Étape 3 : Circuit d'intervention, Technicien, Chauffeur / Camion,
              Pièces jointes photos (compression JPEG <= 1920 px, EXIF auto, RG-16) & Transition auto.
  - Étape 4 : Récapitulatif complet, contrôle doublons (RG-17), création atomique & PDF BR-.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from PySide6.QtCore import QDate, QDateTime, QEvent, QObject, Qt, QThreadPool
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDateTimeEdit,
    QDialog,
    QFileDialog,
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
    QSpinBox,
    QTextEdit,
    QVBoxLayout,
    QWidget,
    QWizard,
    QWizardPage,
)

from docs_generator import (
    generer_bl_reparation_pdf,
    generer_bon_enlevement_pdf,
    generer_bon_retour_pdf,
    generer_fiche_prise_en_charge_pdf,
    generer_fiche_visite_pdf,
)
from erp_gateway import ERPGatewayOfflineError, PolysoftERPGateway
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
    SAVUtilisateur,
    SourceOrigine,
    StatutDossier,
    StatutRdv,
    TypeDocument,
    TypeGarantie,
    TypeLigne,
    TypeRdv,
)
from sav_database import SAVDatabase
from sav_security import utilisateur_a_permission, verifier_permission
from ui.dialog_quick_add import DialogQuickAddAgent, DialogQuickAddCamion, DialogQuickAddChauffeur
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


class WizardReclamationDialog(QWizard):
    """Assistant complet en 4 étapes pour créer un dossier SAV (Cas A / B / C)."""

    def __init__(
        self,
        db: SAVDatabase,
        erp: Optional[PolysoftERPGateway],
        utilisateur: str,
        role: RoleUtilisateur = RoleUtilisateur.ACCUEIL,
        parent: Optional[QWidget] = None,
        user: Optional[SAVUtilisateur] = None,
    ) -> None:
        super().__init__(parent)
        self.db = db
        self.erp = erp
        self.utilisateur = utilisateur
        self.role = role
        self.user = user
        self.pool = QThreadPool.globalInstance()

        self._selected_erp_client: Optional[ERPClientDTO] = None
        self._selected_bc: Optional[ERPBonCommandeDTO] = None
        self._lignes_bc_cache: List[ERPLigneBCDTO] = []
        self._lignes_ajoutees: List[SAVReclamationLigne] = []
        self._constats_sel: Set[str] = set()
        self._last_auto_panne: str = ""
        self._photos_sources: List[Path] = []
        self._updating_client_fields: bool = False
        self._erp_req_seq: int = 0
        self._bc_req_seq: int = 0
        self._active_workers: Set[AsyncWorker] = set()
        self._creation_in_progress: bool = False
        self._creation_confirmed: bool = False

        self.reclamation_creee: Optional[SAVReclamation] = None
        self.pdf_pc_genere: Optional[Path] = None
        self.pdf_visite_genere: Optional[Path] = None
        self.pdf_be_genere: Optional[Path] = None
        self.pdf_br_genere: Optional[Path] = None
        self.pdf_bl_genere: Optional[Path] = None
        self.ouvrir_devis: bool = False

        self.setWindowTitle("Assistant Réclamation SAV — Cas A / B / C")
        self.setWizardStyle(QWizard.WizardStyle.ModernStyle)
        self.setOption(QWizard.WizardOption.NoBackButtonOnStartPage, True)
        self.setButtonText(QWizard.WizardButton.BackButton, "← Précédent")
        self.setButtonText(QWizard.WizardButton.NextButton, "Suivant →")
        self.setButtonText(QWizard.WizardButton.FinishButton, "✓ Créer le dossier SAV")
        self.setButtonText(QWizard.WizardButton.CancelButton, "Annuler")
        self.resize(880, 740)

        self.addPage(self._build_page_1_client())
        self.addPage(self._build_page_2_articles())
        self.addPage(self._build_page_3_circuit())
        self.addPage(self._build_page_4_recap())

        self._sync_action_panel()
        self.currentIdChanged.connect(self._on_page_changed)

    def _has_derogation_perm(self) -> bool:
        if self.user is not None:
            return utilisateur_a_permission(self.user, "garantie:derogation")
        return verifier_permission(self.role, "garantie:derogation")

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if (
            watched is getattr(self, "txt_erp_search", None)
            and event.type() == QEvent.Type.KeyPress
            and getattr(event, "key", lambda: None)() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
        ):
            self._search_erp_combined()
            event.accept()
            return True
        return super().eventFilter(watched, event)

    # =========================================================================
    # ÉTAPE 1 : CLIENT & COMMANDE (CAS A / B / C)
    # =========================================================================

    def _build_page_1_client(self) -> QWizardPage:
        page = QWizardPage()
        page.setTitle("Étape 1/4 — Client & Bon de Commande")
        page.setSubTitle("Recherchez un client (Cas A), un Bon de Commande Polysoft (Cas B), ou saisissez un client externe (Cas C).")
        lay = QVBoxLayout(page)

        grp_erp = QGroupBox("Recherche ERP Polysoft (Cas A && Cas B)")
        vl_erp = QVBoxLayout(grp_erp)
        hl_s = QHBoxLayout()
        self.txt_erp_search = QLineEdit()
        self.txt_erp_search.setPlaceholderText("Code client, nom, téléphone ou N° Bon de Commande...")
        self.txt_erp_search.installEventFilter(self)
        self.btn_erp_search = QPushButton("🔍 Chercher (Client / BC)")
        self.btn_erp_search.setAutoDefault(False)
        self.btn_erp_search.setDefault(False)
        self.btn_erp_search.clicked.connect(self._search_erp_combined)
        btn_hors_erp = QPushButton("Saisie Hors ERP")
        btn_hors_erp.setAutoDefault(False)
        btn_hors_erp.setStyleSheet(
            "QPushButton { background-color: #D97706; color: #FFFFFF; border: 1px solid #B45309; "
            "border-radius: 6px; padding: 6px 12px; font-weight: 600; }"
            "QPushButton:hover { background-color: #B45309; }"
            "QPushButton:pressed { background-color: #92400E; }"
        )
        btn_hors_erp.clicked.connect(self._reset_to_external_client)
        hl_s.addWidget(self.txt_erp_search, 1)
        hl_s.addWidget(self.btn_erp_search)
        hl_s.addWidget(btn_hors_erp)
        vl_erp.addLayout(hl_s)

        self.lbl_erp_status = QLabel("Saisissez un critère puis cliquez sur un résultat (double-clic sur un client pour voir ses BC).")
        vl_erp.addWidget(self.lbl_erp_status)

        self.lst_erp_results = QListWidget()
        self.lst_erp_results.setMaximumHeight(165)
        self.lst_erp_results.itemClicked.connect(self._on_erp_item_clicked)
        self.lst_erp_results.itemDoubleClicked.connect(self._on_erp_item_activated)
        vl_erp.addWidget(self.lst_erp_results)
        lay.addWidget(grp_erp)

        grp_cli = QGroupBox("Coordonnées Client (pré-remplies depuis Polysoft ou saisie directe Cas C)")
        form = QFormLayout(grp_cli)
        self.txt_cli_nom = QLineEdit()
        self.txt_cli_nom.setPlaceholderText("Nom / Raison sociale *")
        self.txt_cli_nom.textEdited.connect(self._on_client_nom_edited)
        self.txt_cli_tel = QLineEdit()
        self.txt_cli_tel.setPlaceholderText("Téléphone principal")
        self.txt_cli_adr = QLineEdit()
        self.txt_cli_adr.setPlaceholderText("Adresse / Ville")
        self.txt_cli_mf = QLineEdit()
        self.txt_cli_mf.setPlaceholderText("Code TVA / Matricule fiscal (pro)")
        self.txt_cli_cin = QLineEdit()
        self.txt_cli_cin.setPlaceholderText("N° CIN (si code TVA absent)")
        hl_fisc = QHBoxLayout()
        hl_fisc.addWidget(self.txt_cli_mf, 1)
        hl_fisc.addWidget(self.txt_cli_cin, 1)
        self.lbl_bc_resume = QLabel("Aucun BC Polysoft sélectionné (mode Hors ERP / Client seul)")
        self.lbl_bc_resume.setStyleSheet("color: #1D4ED8; font-weight: 600;")

        form.addRow("Nom / Raison sociale * :", self.txt_cli_nom)
        form.addRow("Téléphone :", self.txt_cli_tel)
        form.addRow("Adresse :", self.txt_cli_adr)
        form.addRow("Code TVA / N° CIN :", hl_fisc)
        form.addRow("Commande ERP :", self.lbl_bc_resume)
        lay.addWidget(grp_cli)
        return page

    # =========================================================================
    # ÉTAPE 2 : MODE D'INTERVENTION, MULTI-ARTICLES & GARANTIE
    # =========================================================================

    def _build_page_2_articles(self) -> QWizardPage:
        page = QWizardPage()
        page.setTitle("Étape 2/4 — Mode d'intervention, Articles & Garantie")
        page.setSubTitle(
            "Choisissez d'abord le mode de prise en charge (réception usine ou visite à domicile), puis ajoutez les articles et leur garantie."
        )
        lay = QVBoxLayout(page)

        # Choix initial du mode d'intervention, canal, priorité & remarques client (avant constats et pannes)
        grp_mode = QGroupBox("Prise en charge initiale")
        self.form_mode = QFormLayout(grp_mode)
        self.cmb_mode = QComboBox()
        self.cmb_mode.addItem("Visite à domicile (Sans réception article)", ModeIntervention.VISITE_DOMICILE)
        self.cmb_mode.addItem("Prise en charge retour usine (Apporter l'article → BR-)", "PRISE_EN_CHARGE_RETOUR")
        self.cmb_mode.addItem("Retour en usine / atelier (Article reçu)", ModeIntervention.RETOUR_USINE)
        self.cmb_mode.currentIndexChanged.connect(self._sync_action_panel)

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

        self.form_mode.addRow("Mode d'intervention :", self.cmb_mode)
        self.form_mode.addRow("Canal de réception :", hl_cp)
        self.form_mode.addRow("Réclamations & remarques client :", self.txt_remarques_client)
        lay.addWidget(grp_mode)

        # Articles du BC Polysoft
        grp_bc = QGroupBox("Articles du Bon de Commande Polysoft (double-clic pour ajouter)")
        vl_bc = QVBoxLayout(grp_bc)
        self.lst_bc_articles = QListWidget()
        self.lst_bc_articles.setMaximumHeight(110)
        self.lst_bc_articles.setToolTip("Double-cliquez sur un article du BC pour l'ajouter immédiatement au dossier SAV.")
        self.lst_bc_articles.itemDoubleClicked.connect(self._on_bc_article_double_clicked)
        vl_bc.addWidget(self.lst_bc_articles)

        hl_ext = QHBoxLayout()
        self.txt_ext_art = QLineEdit()
        self.txt_ext_art.setPlaceholderText("Ou saisir un article externe (autre fournisseur — EXTERNE_PAYANT)...")
        self.txt_ext_marque = QLineEdit()
        self.txt_ext_marque.setPlaceholderText("Marque / Fournisseur")
        hl_ext.addWidget(self.txt_ext_art, 2)
        hl_ext.addWidget(self.txt_ext_marque, 1)
        vl_bc.addLayout(hl_ext)
        lay.addWidget(grp_bc)

        # Garantie & ajout d'articles
        grp_det = QGroupBox("Garantie && Quantité défectueuse")
        vl_det = QVBoxLayout(grp_det)

        hl_gar = QHBoxLayout()
        hl_gar.addWidget(QLabel("Garantie retenue :"))
        self.cmb_garantie_choix = QComboBox()
        self.cmb_garantie_choix.addItem("Automatique (calcul Polysoft BLBR)", None)
        if self._has_derogation_perm():
            self.cmb_garantie_choix.addItem("Sous garantie (Gratuit / Dérogation)", TypeGarantie.SOUS_GARANTIE)
        self.cmb_garantie_choix.addItem("Hors garantie (Payant)", TypeGarantie.HORS_GARANTIE)
        self.txt_motif_derog = QLineEdit()
        self.txt_motif_derog.setPlaceholderText("Motif écrit si dérogation commerciale (RG-20)...")
        self.txt_motif_derog.setEnabled(self._has_derogation_perm())
        hl_gar.addWidget(self.cmb_garantie_choix, 1)
        hl_gar.addWidget(self.txt_motif_derog, 1)
        hl_gar.addWidget(QLabel("Qté défectueuse :"))
        self.spn_qte = QSpinBox()
        self.spn_qte.setRange(1, 999)
        self.spn_qte.setValue(1)
        hl_gar.addWidget(self.spn_qte)
        vl_det.addLayout(hl_gar)

        hl_fourn = QHBoxLayout()
        hl_fourn.addWidget(QLabel("Fournisseur :"))
        self.cmb_fournisseur_erp = QComboBox()
        self.cmb_fournisseur_erp.setEditable(True)
        self.cmb_fournisseur_erp.addItem("")
        for f_nom in self.db.lister_fournisseurs_connus():
            self.cmb_fournisseur_erp.addItem(f_nom)
        le_fe = self.cmb_fournisseur_erp.lineEdit()
        if le_fe is not None:
            le_fe.setPlaceholderText("Auto Polysoft ou saisir si absent...")
        hl_fourn.addWidget(self.cmb_fournisseur_erp, 1)
        vl_det.addLayout(hl_fourn)

        self.lst_bc_articles.currentItemChanged.connect(self._on_bc_article_selected)

        hl_add = QHBoxLayout()
        btn_add_erp = QPushButton("+ Ajouter l'article ERP sélectionné")
        btn_add_erp.clicked.connect(self._add_selected_erp_article)
        btn_add_ext = QPushButton("+ Ajouter l'article externe")
        btn_add_ext.setProperty("secondary", True)
        btn_add_ext.clicked.connect(self._add_external_article)
        btn_del_ligne = QPushButton("Retirer la ligne sélectionnée")
        btn_del_ligne.setProperty("secondary", True)
        btn_del_ligne.clicked.connect(self._remove_selected_ligne)
        hl_add.addWidget(btn_add_erp)
        hl_add.addWidget(btn_add_ext)
        hl_add.addStretch()
        hl_add.addWidget(btn_del_ligne)
        vl_det.addLayout(hl_add)
        lay.addWidget(grp_det)

        lay.addWidget(QLabel("Articles ajoutés au dossier SAV :"))
        self.lst_lignes = QListWidget()
        self.lst_lignes.setMaximumHeight(120)
        lay.addWidget(self.lst_lignes)
        return page

    # =========================================================================
    # ÉTAPE 3 : PARAMÈTRES D'INTERVENTION, PARTIE LIBRE / CONSTATS & PHOTOS
    # =========================================================================

    def _build_page_3_circuit(self) -> QWizardPage:
        page = QWizardPage()
        page.setTitle("Étape 3/4 — Paramètres d'intervention, Constats / Pannes & Pièces Jointes")
        page.setSubTitle(
            "Affectez le technicien, complétez les constats/pannes si l'article est reçu en usine et joignez des photos."
        )
        lay = QVBoxLayout(page)

        # 1. Paramètres d'intervention & Transport (AVANT partie libre et constats)
        grp_c = QGroupBox("Paramètres d'intervention && Transport")
        self.form_interv = QFormLayout(grp_c)

        self.cmb_agent = QComboBox()
        self.cmb_agent.currentIndexChanged.connect(self._sync_action_panel)
        self.cmb_agent.currentIndexChanged.connect(self._ajuster_creneau_libre)
        self.w_agent_dom = QWidget()
        hl_ag_dom = QHBoxLayout(self.w_agent_dom)
        hl_ag_dom.setContentsMargins(0, 0, 0, 0)
        hl_ag_dom.addWidget(self.cmb_agent, 1)
        self.btn_add_ag_dom = QPushButton("+")
        self.btn_add_ag_dom.setProperty("secondary", True)
        self.btn_add_ag_dom.setProperty("compact", True)
        self.btn_add_ag_dom.setFixedWidth(32)
        self.btn_add_ag_dom.setToolTip("Ajouter un nouveau technicien visite domicile")
        self.btn_add_ag_dom.clicked.connect(lambda: self._quick_add_agent("DOMICILE"))
        hl_ag_dom.addWidget(self.btn_add_ag_dom)

        self.cmb_agent_atelier = QComboBox()
        self.w_agent_at = QWidget()
        hl_ag_at = QHBoxLayout(self.w_agent_at)
        hl_ag_at.setContentsMargins(0, 0, 0, 0)
        hl_ag_at.addWidget(self.cmb_agent_atelier, 1)
        self.btn_add_ag_at = QPushButton("+")
        self.btn_add_ag_at.setProperty("secondary", True)
        self.btn_add_ag_at.setProperty("compact", True)
        self.btn_add_ag_at.setFixedWidth(32)
        self.btn_add_ag_at.setToolTip("Ajouter un nouveau technicien usine / atelier")
        self.btn_add_ag_at.clicked.connect(lambda: self._quick_add_agent("USINE"))
        hl_ag_at.addWidget(self.btn_add_ag_at)

        self._reload_agents_combos()

        self.txt_adresse_interv = QLineEdit()
        self.txt_adresse_interv.setPlaceholderText("Laisser vide pour reprendre l'adresse client")

        self.txt_chauffeur = QComboBox()
        self.txt_chauffeur.setEditable(True)
        self.txt_chauffeur.addItem("")
        vus_ch: Set[str] = set()
        for c in self.db.lister_chauffeurs():
            n = str(c["nom_complet"]).strip()
            if n and n.lower() not in vus_ch:
                vus_ch.add(n.lower())
                self.txt_chauffeur.addItem(n)
        for ag in self.db.lister_agents(profil="DOMICILE"):
            n = ag.nom_complet.strip()
            if n and n.lower() not in vus_ch:
                vus_ch.add(n.lower())
                self.txt_chauffeur.addItem(n)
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
        btn_add_ch = QPushButton("+")
        btn_add_ch.setProperty("secondary", True)
        btn_add_ch.setProperty("compact", True)
        btn_add_ch.setFixedWidth(32)
        btn_add_ch.setToolTip("Ajouter un nouveau chauffeur dans le référentiel")
        btn_add_ch.clicked.connect(self._quick_add_chauffeur)
        hl_tr.addWidget(btn_add_ch)
        hl_tr.addWidget(self.txt_camion, 1)
        btn_add_cm = QPushButton("+")
        btn_add_cm.setProperty("secondary", True)
        btn_add_cm.setProperty("compact", True)
        btn_add_cm.setFixedWidth(32)
        btn_add_cm.setToolTip("Ajouter un nouveau camion / matricule dans le référentiel")
        btn_add_cm.clicked.connect(self._quick_add_camion)
        hl_tr.addWidget(btn_add_cm)

        self.form_interv.addRow("Technicien visite domicile :", self.w_agent_dom)
        self.form_interv.addRow("Technicien usine / atelier :", self.w_agent_at)
        self.form_interv.addRow("Chauffeur / Camion :", self.w_transport)
        self.form_interv.addRow("Adresse intervention :", self.txt_adresse_interv)
        lay.addWidget(grp_c)

        # 2. Partie libre (RG-14), Constats rapides & Description de la panne (uniquement après réception usine)
        self.grp_panne = QGroupBox("Partie libre (RG-14) && Constat / Panne")
        vl_panne = QVBoxLayout(self.grp_panne)

        hl_lib = QHBoxLayout()
        self.chk_partie_libre = QCheckBox("Défaut partiel (ligne libre)")
        self.txt_libelle_partie = QLineEdit()
        self.txt_libelle_partie.setPlaceholderText("Ex: Mécanisme relax droit, Assise, Pied avant...")
        self.txt_libelle_partie.setEnabled(False)
        self.chk_partie_libre.toggled.connect(self.txt_libelle_partie.setEnabled)
        hl_lib.addWidget(self.chk_partie_libre)
        hl_lib.addWidget(self.txt_libelle_partie, 1)
        vl_panne.addLayout(hl_lib)

        grid_chips = QGridLayout()
        self._constat_buttons: dict[str, QPushButton] = {}
        for i, c in enumerate(self.db.lister_constats_rapides(actifs_seulement=True)):
            b = QPushButton(c.libelle)
            b.setCheckable(True)
            _style_constat_button(b, c.libelle)
            b.toggled.connect(lambda checked, lib=c.libelle: self._toggle_constat(lib, checked))
            self._constat_buttons[c.libelle] = b
            grid_chips.addWidget(b, i // 3, i % 3)
        vl_panne.addLayout(grid_chips)

        self.txt_desc_panne = QTextEdit()
        self.txt_desc_panne.setMinimumHeight(55)
        self.txt_desc_panne.setMaximumHeight(80)
        self.txt_desc_panne.setPlaceholderText("Description détaillée du constat et de la panne (imprimée intégralement sur le Bon de Retour)...")
        vl_panne.addWidget(self.txt_desc_panne)
        lay.addWidget(self.grp_panne)

        # Suite automatique & Document selon constat (même logique que DialogSaisieRapide)
        self.grp_suite = QGroupBox("Suite automatique && Document à générer")
        vl_suite = QVBoxLayout(self.grp_suite)

        self.lbl_workflow_info = QLabel("")
        self.lbl_workflow_info.setWordWrap(True)
        self.lbl_workflow_info.setStyleSheet("color: #1E3A5F; font-weight: 600;")
        vl_suite.addWidget(self.lbl_workflow_info)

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

        self.w_date_predictive = QWidget()
        hl_pred = QHBoxLayout(self.w_date_predictive)
        hl_pred.setContentsMargins(0, 0, 0, 0)
        hl_pred.addWidget(QLabel("Date prédictive (PC-SAV-) :"))
        self.dt_date_predictive = QDateEdit(QDate.currentDate().addDays(2))
        self.dt_date_predictive.setDisplayFormat("dd/MM/yyyy")
        self.dt_date_predictive.setCalendarPopup(True)
        hl_pred.addWidget(self.dt_date_predictive)
        hl_pred.addStretch()
        vl_suite.addWidget(self.w_date_predictive)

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

        self.chk_auto_transition = QCheckBox(
            "Appliquer la transition automatique && ouvrir l'aperçu du document immédiatement"
        )
        self.chk_auto_transition.setChecked(True)
        self.chk_auto_transition.toggled.connect(self._sync_action_panel)
        vl_suite.addWidget(self.chk_auto_transition)

        self.chk_cloture_rapide = QCheckBox(
            "⚡ Clôture rapide 1-clic : clôturer immédiatement && imprimer le BL-SAV-"
        )
        self.chk_cloture_rapide.setChecked(False)
        self.chk_cloture_rapide.toggled.connect(self._on_cloture_rapide_toggled)
        vl_suite.addWidget(self.chk_cloture_rapide)
        lay.addWidget(self.grp_suite)

        grp_ph = QGroupBox("Photos du défaut / Preuves d'achat (stockées sur disque, compression JPEG auto — RG-16)")
        vl_ph = QVBoxLayout(grp_ph)
        hl_ph = QHBoxLayout()
        btn_add_ph = QPushButton("📷 Joindre des photos...")
        btn_add_ph.setProperty("secondary", True)
        btn_add_ph.clicked.connect(self._pick_photos)
        btn_clr_ph = QPushButton("Vider la liste")
        btn_clr_ph.setProperty("secondary", True)
        btn_clr_ph.clicked.connect(self._clear_photos)
        hl_ph.addWidget(btn_add_ph)
        hl_ph.addWidget(btn_clr_ph)
        hl_ph.addStretch()
        vl_ph.addLayout(hl_ph)
        self.lst_photos = QListWidget()
        self.lst_photos.setMaximumHeight(110)
        vl_ph.addWidget(self.lst_photos)
        lay.addWidget(grp_ph)
        self._sync_action_panel()
        return page

    # =========================================================================
    # ÉTAPE 4 : RÉCAPITULATIF & VALIDATION
    # =========================================================================

    def _build_page_4_recap(self) -> QWizardPage:
        page = QWizardPage()
        page.setTitle("Étape 4/4 — Récapitulatif & Validation")
        page.setSubTitle("Vérifiez les informations ci-dessous puis cliquez sur « Créer le dossier SAV ».")
        lay = QVBoxLayout(page)
        self.txt_recap = QTextEdit()
        self.txt_recap.setReadOnly(True)
        lay.addWidget(self.txt_recap, 1)
        return page

    # =========================================================================
    # NAVIGATION & VALIDATION DES ÉTAPES
    # =========================================================================

    def _ajuster_creneau_libre(self) -> None:
        """Décale automatiquement le créneau prévu au prochain créneau libre RG-26 du technicien choisi."""
        if not hasattr(self, "dt_slot_debut") or not hasattr(self, "dt_slot_fin"):
            return
        id_ag = self.cmb_agent.currentData()
        if id_ag is None:
            return
        deb = datetime.fromtimestamp(self.dt_slot_debut.dateTime().toSecsSinceEpoch())
        fin = datetime.fromtimestamp(self.dt_slot_fin.dateTime().toSecsSinceEpoch())
        duree_min = max(15, int((fin - deb).total_seconds() // 60)) if fin > deb else 120
        n_deb, n_fin = self.db.trouver_prochain_creneau_libre(int(id_ag), deb, duree_minutes=duree_min)
        if n_deb != deb or n_fin != fin:
            self.dt_slot_debut.setDateTime(QDateTime.fromSecsSinceEpoch(int(n_deb.timestamp())))
            self.dt_slot_fin.setDateTime(QDateTime.fromSecsSinceEpoch(int(n_fin.timestamp())))

    def _on_cloture_rapide_toggled(self, checked: bool) -> None:
        if checked and not self.chk_auto_transition.isChecked():
            self.chk_auto_transition.setChecked(True)
        self._sync_action_panel()

    def _mode_selection_kind(self) -> str:
        """Retourne 'VISITE', 'PRISE_EN_CHARGE_RETOUR' (apporter à l'usine → BR-), ou 'ARTICLE_RECU'."""
        raw = self.cmb_mode.currentData()
        if raw == "PRISE_EN_CHARGE_RETOUR":
            return "PRISE_EN_CHARGE_RETOUR"
        if raw == ModeIntervention.RETOUR_USINE:
            return "ARTICLE_RECU"
        return "VISITE"

    def _mode_intervention_db(self) -> ModeIntervention:
        return (
            ModeIntervention.VISITE_DOMICILE
            if self._mode_selection_kind() == "VISITE"
            else ModeIntervention.RETOUR_USINE
        )

    def _resolve_workflow_kind(self) -> str:
        """
        Détermine le parcours métier exact selon le mode, les constats cochés et la garantie :
          - En visite à domicile : 'PRISE_EN_CHARGE' (auto OFF) ou 'NOUVELLE_VISITE' (auto ON).
          - En prise en charge retour usine (apporter l'article → BR-) : 'RETOUR_BR' (ou 'RETOUR_BE').
          - En réception usine (article reçu) :
            - 'CLOTURE_SUR_PLACE' : Réglage effectué sur place (100 % sous garantie) → CLOTURE_LIVRE + BL-SAV-.
            - 'DEVIS'             : Dommage client / hors garantie (sans retour atelier) → ATTENTE_ACCORD_DEVIS + Devis.
            - 'RETOUR_BE'         : Retour atelier avec Bon d'Enlèvement (BE- + créneau enlèvement).
            - 'RETOUR_BR'         : Retour atelier avec Bon de Retour (BR-).
            - 'NOUVELLE_VISITE'   : Pièce de rechange à commander → RDV_VISITE_PLANIFIE + Fiche Visite.
        """
        if hasattr(self, "chk_cloture_rapide") and self.chk_cloture_rapide.isChecked():
            return "CLOTURE_SUR_PLACE"
        mode_key = self._mode_selection_kind()
        if mode_key == "VISITE":
            if hasattr(self, "chk_auto_transition") and not self.chk_auto_transition.isChecked():
                return "PRISE_EN_CHARGE"
            return "NOUVELLE_VISITE"
        if mode_key == "PRISE_EN_CHARGE_RETOUR":
            return "RETOUR_BE" if self.rad_be.isChecked() else "RETOUR_BR"

        sel = self._constats_sel
        has_reglage = CONSTAT_REGLAGE in sel
        has_piece = CONSTAT_PIECE_CMD in sel
        has_hg = CONSTAT_HORS_GARANTIE in sel
        has_retour = CONSTAT_RETOUR_ATELIER in sel
        est_payant = has_hg or any(l.est_payante for l in self._lignes_ajoutees)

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
            w = max(780, min(self.sizeHint().width() + 24, int(avail.width() * 0.92)))
            h = min(max(520, self.sizeHint().height() + 16), int(avail.height() * 0.90))
            self.resize(w, h)

    def _sync_action_panel(self) -> None:
        if not hasattr(self, "lbl_workflow_info"):
            return
        auto = self.chk_auto_transition.isChecked()
        if not auto and hasattr(self, "chk_cloture_rapide") and self.chk_cloture_rapide.isChecked():
            self.chk_cloture_rapide.blockSignals(True)
            self.chk_cloture_rapide.setChecked(False)
            self.chk_cloture_rapide.blockSignals(False)
        kind = self._resolve_workflow_kind()
        has_hg = CONSTAT_HORS_GARANTIE in self._constats_sel

        mode_key = self._mode_selection_kind()
        article_recu = mode_key == "ARTICLE_RECU"
        pec_retour = mode_key == "PRISE_EN_CHARGE_RETOUR"

        self.w_doc_atelier.setVisible(auto and kind in ("RETOUR_BE", "RETOUR_BR"))
        self.w_rdv_slot.setVisible(auto and kind in ("NOUVELLE_VISITE", "RETOUR_BE"))
        self.w_date_predictive.setVisible((mode_key == "VISITE") and (not auto))
        self.w_passage_reel.setVisible(auto and kind == "CLOTURE_SUR_PLACE")

        if article_recu:
            # Article déjà reçu à l'usine : pas de chauffeur/camion ni d'adresse d'intervention
            self.form_mode.setRowVisible(self.txt_remarques_client, False)
            self.txt_remarques_client.setEnabled(False)
            self.cmb_agent.setCurrentIndex(0)
            self.cmb_agent.setEnabled(False)
            self.form_interv.setRowVisible(self.w_agent_dom, False)
            self.cmb_agent_atelier.setEnabled(True)
            self.form_interv.setRowVisible(self.w_agent_at, True)
            self.form_interv.setRowVisible(self.w_transport, False)
            self.form_interv.setRowVisible(self.txt_adresse_interv, False)
            self.grp_panne.setVisible(True)
        elif pec_retour:
            # Prise en charge d'apporter l'article à l'usine (BR-) : technicien domicile + transport + adresse ;
            # le technicien usine ne sera affiché qu'après réception usine (RECU_USINE).
            self.form_mode.setRowVisible(self.txt_remarques_client, True)
            self.txt_remarques_client.setEnabled(True)
            self.cmb_agent.setEnabled(True)
            self.form_interv.setRowVisible(self.w_agent_dom, True)
            self.cmb_agent_atelier.setCurrentIndex(0)
            self.cmb_agent_atelier.setEnabled(False)
            self.form_interv.setRowVisible(self.w_agent_at, False)
            self.form_interv.setRowVisible(self.w_transport, True)
            self.form_interv.setRowVisible(self.txt_adresse_interv, True)
            self.grp_panne.setVisible(False)
        else:
            self.form_mode.setRowVisible(self.txt_remarques_client, True)
            self.txt_remarques_client.setEnabled(True)
            self.cmb_agent.setEnabled(True)
            self.form_interv.setRowVisible(self.w_agent_dom, True)
            self.cmb_agent_atelier.setCurrentIndex(0)
            self.cmb_agent_atelier.setEnabled(False)
            self.form_interv.setRowVisible(self.w_agent_at, False)
            self.form_interv.setRowVisible(self.w_transport, auto and self.cmb_agent.currentData() is not None)
            self.form_interv.setRowVisible(self.txt_adresse_interv, True)
            self.grp_panne.setVisible(False)

        if not auto:
            if mode_key == "VISITE":
                self.lbl_workflow_info.setText(
                    "📋 Transition automatique désactivée → Le dossier reste au statut PRISE_EN_CHARGE avec date prédictive et Accusé de Prise en Charge (PC-SAV-)."
                )
                self.chk_auto_transition.setText(
                    "Activer la transition automatique → RDV_VISITE_PLANIFIE (Fiche Visite · Tech. requis)"
                )
                self.setButtonText(QWizard.WizardButton.FinishButton, "📋 Créer && Émettre PC-SAV-")
            else:
                self.lbl_workflow_info.setText(
                    "⏸ Transition automatique désactivée → Le dossier sera créé au statut PRISE_EN_CHARGE sans document immédiat."
                )
                self.chk_auto_transition.setText("Appliquer la transition automatique && générer le document immédiatement")
                self.setButtonText(QWizard.WizardButton.FinishButton, "✓ Créer le dossier SAV")
            self._adapt_window_size()
            return

        if kind == "PRISE_EN_CHARGE":
            self.lbl_workflow_info.setText(
                "📋 Prise en charge initiale → Le dossier reste au statut PRISE_EN_CHARGE avec date prédictive et Accusé de Prise en Charge (PC-SAV-)."
            )
            self.chk_auto_transition.setText("Générer && ouvrir l'Accusé de Prise en Charge (PC-SAV-) immédiatement")
            self.setButtonText(QWizard.WizardButton.FinishButton, "📋 Créer && Émettre PC-SAV-")
        elif kind == "CLOTURE_SUR_PLACE":
            self.lbl_workflow_info.setText(
                "✅ Réglage effectué sur place → Le dossier sera créé et clôturé immédiatement (CLOTURE_LIVRE)."
            )
            self.chk_auto_transition.setText("Clôturer && ouvrir l'aperçu du Bon de Livraison (BL-SAV-) immédiatement")
            self.setButtonText(QWizard.WizardButton.FinishButton, "✓ Créer && Clôturer le dossier")
        elif kind == "NOUVELLE_VISITE":
            self.lbl_slot_title.setText("Visite prévue :")
            self.lbl_workflow_info.setText(
                "🏠 Transition automatique activée → Le dossier passe en RDV_VISITE_PLANIFIE (Fiche Visite · Technicien domicile requis)."
            )
            self.chk_auto_transition.setText("Planifier la visite → RDV_VISITE_PLANIFIE (Fiche Visite · Tech. requis)")
            self.setButtonText(QWizard.WizardButton.FinishButton, "🏠 Créer && Planifier la visite")
        elif kind == "DEVIS":
            self.lbl_workflow_info.setText(
                "📄 Dommage client / Hors garantie → Le dossier passe en ATTENTE_ACCORD_DEVIS et ouvre le Devis SAV (DEV-SAV-)."
            )
            self.chk_auto_transition.setText("Passer en ATTENTE_ACCORD_DEVIS && ouvrir Devis / Règlements immédiatement")
            self.setButtonText(QWizard.WizardButton.FinishButton, "📄 Créer && Générer le Devis")
        elif kind == "RETOUR_BE":
            self.lbl_slot_title.setText("Enlèvement prévu :")
            extra = " (+ ouverture Devis car hors garantie)" if has_hg else ""
            self.lbl_workflow_info.setText(
                f"🚚 Retour atelier (Enlèvement) → Le dossier passe en ENLEVEMENT_PLANIFIE avec Bon d'Enlèvement (BE-){extra}."
            )
            self.chk_auto_transition.setText("Planifier l'enlèvement && ouvrir l'aperçu du Bon d'Enlèvement (BE-) immédiatement")
            self.setButtonText(QWizard.WizardButton.FinishButton, "🚚 Créer && Émettre le BE-")
        else:
            extra = " (+ ouverture Devis car hors garantie)" if has_hg else ""
            self.lbl_workflow_info.setText(
                f"📦 Retour atelier → Le dossier passe en BON_RETOUR_EMIS avec Bon de Retour (BR-){extra}."
            )
            self.chk_auto_transition.setText("Passer en BON_RETOUR_EMIS && ouvrir l'aperçu du Bon de Retour (BR-) immédiatement")
            self.setButtonText(QWizard.WizardButton.FinishButton, "✓ Créer le dossier SAV")
        self._adapt_window_size()

    def _reload_agents_combos(
        self,
        select_dom_id: Optional[int] = None,
        select_at_id: Optional[int] = None,
    ) -> None:
        prev_dom = select_dom_id if select_dom_id is not None else self.cmb_agent.currentData()
        prev_at = select_at_id if select_at_id is not None else self.cmb_agent_atelier.currentData()

        self.cmb_agent.blockSignals(True)
        self.cmb_agent.clear()
        self.cmb_agent.addItem("Non affecté", None)
        for ag in self.db.lister_agents(profil="DOMICILE"):
            spec = f" ({ag.specialite})" if ag.specialite else ""
            tag = _format_profil_domicile(ag.profil_technicien)
            self.cmb_agent.addItem(f"{ag.nom_complet}{spec} [{tag}]", ag.id_agent)
        if prev_dom is not None:
            idx_d = self.cmb_agent.findData(prev_dom)
            if idx_d >= 0:
                self.cmb_agent.setCurrentIndex(idx_d)
        self.cmb_agent.blockSignals(False)

        self.cmb_agent_atelier.blockSignals(True)
        self.cmb_agent_atelier.clear()
        self.cmb_agent_atelier.addItem("Non affecté", None)
        for ag in self.db.lister_agents(profil="USINE"):
            spec = f" ({ag.specialite})" if ag.specialite else ""
            tag = _format_profil_domicile(ag.profil_technicien)
            self.cmb_agent_atelier.addItem(f"{ag.nom_complet}{spec} [{tag}]", ag.id_agent)
        if prev_at is not None:
            idx_a = self.cmb_agent_atelier.findData(prev_at)
            if idx_a >= 0:
                self.cmb_agent_atelier.setCurrentIndex(idx_a)
        self.cmb_agent_atelier.blockSignals(False)

    def _quick_add_agent(self, profil_defaut: str = "DOMICILE") -> None:
        dlg = DialogQuickAddAgent(self.db, profil_defaut=profil_defaut, parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted or dlg.agent_cree is None:
            return
        ag = dlg.agent_cree
        if ag.profil_technicien == "USINE":
            self._reload_agents_combos(select_at_id=ag.id_agent)
        else:
            self._reload_agents_combos(select_dom_id=ag.id_agent)
        if dlg.chauffeur_ajoute and self.txt_chauffeur.findText(dlg.chauffeur_ajoute) < 0:
            self.txt_chauffeur.addItem(dlg.chauffeur_ajoute)
        self._sync_action_panel()

    def _quick_add_chauffeur(self) -> None:
        dlg = DialogQuickAddChauffeur(self.db, parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted or not dlg.chauffeur_nom:
            return
        nom_clean = dlg.chauffeur_nom
        if self.txt_chauffeur.findText(nom_clean) < 0:
            self.txt_chauffeur.addItem(nom_clean)
        self.txt_chauffeur.setCurrentText(nom_clean)
        if dlg.agent_cree is not None:
            self._reload_agents_combos()

    def _on_chauffeur_changed(self, nom_chauffeur: str) -> None:
        cam_def = self.db.get_camion_defaut_chauffeur(nom_chauffeur)
        if cam_def:
            if self.txt_camion.findText(cam_def) < 0:
                self.txt_camion.addItem(cam_def)
            self.txt_camion.setCurrentText(cam_def)

    def _quick_add_camion(self) -> None:
        dlg = DialogQuickAddCamion(self.db, parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted or not dlg.camion_label:
            return
        mat_clean = dlg.camion_label
        if self.txt_camion.findText(mat_clean) < 0:
            self.txt_camion.addItem(mat_clean)
        self.txt_camion.setCurrentText(mat_clean)

    def _nom_agent_selectionne(self, id_agent: Optional[int]) -> Optional[str]:
        if id_agent is None:
            return None
        for ag in self.db.lister_agents(actifs_seulement=False):
            if ag.id_agent == id_agent:
                return ag.nom_complet
        return None

    def validateCurrentPage(self) -> bool:
        cid = self.currentId()
        if cid == 0:
            if not self.txt_cli_nom.text().strip():
                QMessageBox.warning(self, "Étape 1", "Renseignez ou sélectionnez un client avant de continuer.")
                return False
            return True
        if cid == 1:
            if not self._lignes_ajoutees:
                QMessageBox.warning(self, "Étape 2", "Ajoutez au moins un article au dossier SAV avant de continuer.")
                return False
            return True
        if cid == 2:
            auto = self.chk_auto_transition.isChecked()
            kind = self._resolve_workflow_kind()
            if auto and kind in ("NOUVELLE_VISITE", "RETOUR_BE"):
                dt_deb = datetime.fromtimestamp(self.dt_slot_debut.dateTime().toSecsSinceEpoch())
                dt_fin = datetime.fromtimestamp(self.dt_slot_fin.dateTime().toSecsSinceEpoch())
                if dt_fin <= dt_deb:
                    QMessageBox.warning(
                        self,
                        "Étape 3 — Créneau invalide",
                        "L'heure de fin du créneau doit être postérieure à l'heure de début.",
                    )
                    return False

            mode_key = self._mode_selection_kind()
            mode_effectif = (
                (ModeIntervention.RETOUR_USINE if kind in ("RETOUR_BR", "RETOUR_BE") else ModeIntervention.VISITE_DOMICILE)
                if auto
                else self._mode_intervention_db()
            )
            if mode_effectif == ModeIntervention.VISITE_DOMICILE:
                if auto and kind == "NOUVELLE_VISITE" and self.cmb_agent.currentData() is None:
                    QMessageBox.warning(
                        self,
                        "Étape 3 — Technicien domicile requis",
                        "Sélectionnez un technicien visite domicile pour passer en RDV_VISITE_PLANIFIE (Fiche Visite), "
                        "ou décochez la transition automatique pour rester en PRISE_EN_CHARGE avec PC-SAV- et date prédictive.",
                    )
                    return False
                if kind != "PRISE_EN_CHARGE":
                    adr = (self.txt_adresse_interv.text().strip() or self.txt_cli_adr.text().strip())
                    if not adr:
                        QMessageBox.warning(
                            self,
                            "Étape 3 — Adresse obligatoire",
                            "Renseignez une adresse d'intervention (ou l'adresse client) pour la visite à domicile.",
                        )
                        return False
            elif mode_key == "ARTICLE_RECU":
                if not self._compose_panne_text():
                    QMessageBox.warning(
                        self,
                        "Étape 3 — Constat obligatoire",
                        "Renseignez un constat rapide ou décrivez la panne avant de continuer.",
                    )
                    return False
                if self.cmb_agent_atelier.currentData() is None:
                    QMessageBox.warning(
                        self,
                        "Étape 3 — Technicien usine obligatoire",
                        "Sélectionnez un technicien usine / atelier lorsque l'article est reçu à la création.",
                    )
                    return False
            self._sync_panne_to_lines()
            return True
        if cid == 3:
            if self._creation_confirmed:
                return True
            self._start_async_creation()
            return False
        return True

    def _on_page_changed(self, page_id: int) -> None:
        if page_id in (1, 2):
            self._sync_action_panel()
        elif page_id == 3:
            self._sync_action_panel()
            self._render_recap()
        self._adapt_window_size()

    def _render_recap(self) -> None:
        auto = self.chk_auto_transition.isChecked()
        kind = self._resolve_workflow_kind()
        mode_key = self._mode_selection_kind()
        mode = (
            (ModeIntervention.RETOUR_USINE if kind in ("RETOUR_BR", "RETOUR_BE") else ModeIntervention.VISITE_DOMICILE)
            if auto
            else self._mode_intervention_db()
        )
        suite_labels = {
            "PRISE_EN_CHARGE": "PRISE_EN_CHARGE (date prédictive + Accusé PC-SAV-)",
            "CLOTURE_SUR_PLACE": "Clôture directe (CLOTURE_LIVRE) + Bon de Livraison (BL-SAV-)",
            "NOUVELLE_VISITE": "RDV_VISITE_PLANIFIE (Fiche Visite · Technicien domicile)",
            "DEVIS": "Devis SAV à établir (ATTENTE_ACCORD_DEVIS) + ouverture Devis",
            "RETOUR_BE": "Enlèvement camion (ENLEVEMENT_PLANIFIE) + Bon d'Enlèvement (BE-)",
            "RETOUR_BR": "Retour atelier (BON_RETOUR_EMIS) + Bon de Retour (BR-)",
        }
        if auto:
            suite_str = suite_labels[kind]
        elif mode_key == "VISITE":
            suite_str = suite_labels["PRISE_EN_CHARGE"]
        else:
            suite_str = "NON (reste au statut PRISE_EN_CHARGE sans document)"
        lines = [
            f"Client : {self.txt_cli_nom.text().strip()}  (Tél : {self.txt_cli_tel.text().strip() or '-'})",
        ]
        if mode_key != "ARTICLE_RECU":
            lines.append(f"Adresse : {self.txt_adresse_interv.text().strip() or self.txt_cli_adr.text().strip() or '-'}")
        lines.extend(
            [
                f"N° BC Polysoft : {self._selected_bc.numero_bc if self._selected_bc else 'Hors ERP'}",
                f"Circuit : {mode.value}  |  Canal : {self.cmb_canal.currentText()}  |  Priorité : {self.cmb_priorite.currentText()}",
                f"Technicien usine : {self.cmb_agent_atelier.currentText()}"
                if mode_key == "ARTICLE_RECU"
                else f"Technicien domicile : {self.cmb_agent.currentText()}",
            ]
        )
        if mode_key != "ARTICLE_RECU":
            lines.append(
                f"Chauffeur : {self.txt_chauffeur.currentText().strip() or '-'}  |  Camion : {self.txt_camion.currentText().strip() or '-'}"
            )
        lines.extend(
            [
                f"Photos jointes : {len(self._photos_sources)}",
                f"Suite automatique : {suite_str}",
            ]
        )
        rem_cli = self.txt_remarques_client.toPlainText().strip()
        if mode == ModeIntervention.VISITE_DOMICILE and rem_cli:
            lines.append(f"Réclamations & remarques client : {rem_cli}")
        if auto and kind in ("NOUVELLE_VISITE", "RETOUR_BE"):
            deb = self.dt_slot_debut.dateTime().toString("dd/MM/yyyy HH:mm")
            fin = self.dt_slot_fin.dateTime().toString("HH:mm")
            lines.append(f"Créneau prévu : {deb} → {fin}")
        elif auto and kind == "CLOTURE_SUR_PLACE":
            lines.append(f"Passage réel technicien : {self.dt_passage_reel.dateTime().toString('dd/MM/yyyy HH:mm')}")
        lines.extend(["", f"--- Articles ({len(self._lignes_ajoutees)}) ---"])
        for idx, l in enumerate(self._lignes_ajoutees, start=1):
            part = f" [Partie : {l.libelle_partie}]" if l.est_partie_libre else ""
            lines.append(f"{idx}. {l.designation}{part} — {l.type_garantie_retenu.value}")
            if l.description_panne:
                lines.append(f"   Constat : {l.description_panne}")
        self.txt_recap.setPlainText("\n".join(lines))

    # =========================================================================
    # RECHERCHE ERP ASYNCHRONE (Slots QObject thread-safe -> QueuedConnection)
    # =========================================================================

    def _launch_erp_worker(self, fn, on_finished, on_error) -> None:
        """Exécute `fn` sur QThreadPool et garantit le retour sur le thread principal Qt via méthodes liées."""
        worker = AsyncWorker(fn)
        self._active_workers.add(worker)
        worker.signals.finished.connect(on_finished)
        worker.signals.error.connect(on_error)
        self.pool.start(worker)

    def _cleanup_finished_workers(self) -> None:
        if len(self._active_workers) > 20:
            self._active_workers.clear()

    def _search_erp_clients(self) -> None:
        if not self.erp:
            QMessageBox.warning(self, "ERP hors ligne", "Passerelle Polysoft indisponible — saisissez le client directement.")
            return
        q = self.txt_erp_search.text().strip()
        if not q:
            return
        self._erp_req_seq += 1
        seq = self._erp_req_seq
        self.lbl_erp_status.setText("Recherche clients Polysoft en cours...")

        def _fetch():
            assert self.erp is not None
            return seq, self.erp.rechercher_clients(q, 25)

        self._launch_erp_worker(_fetch, self._on_clients_loaded_seq, self._on_erp_error)

    def _search_erp_combined(self) -> None:
        """Recherche simultanée Clients + Bons de Commande (déclenchée par la touche Entrée)."""
        if not self.erp:
            QMessageBox.warning(self, "ERP hors ligne", "Passerelle Polysoft indisponible — saisissez le client directement.")
            return
        q = self.txt_erp_search.text().strip()
        if not q:
            return
        self._erp_req_seq += 1
        seq = self._erp_req_seq
        self.lbl_erp_status.setText("Recherche Clients & Bons de Commande Polysoft en cours...")

        def _fetch_both():
            assert self.erp is not None
            return seq, (self.erp.rechercher_clients(q, 15), self.erp.rechercher_bc(numero_bc=q, limit=15))

        self._launch_erp_worker(_fetch_both, self._on_combined_loaded_seq, self._on_erp_error)

    def _on_combined_loaded_seq(self, payload) -> None:
        self._cleanup_finished_workers()
        seq, data = payload
        if seq != self._erp_req_seq:
            return
        self._on_combined_loaded(data)

    def _on_combined_loaded(self, data) -> None:
        clients, bcs = data
        self.lst_erp_results.clear()
        for bc in bcs:
            item = QListWidgetItem(f"[BC] {bc.numero_bc} — {bc.nom_client} ({bc.date_bc or '-'})")
            item.setData(1000, ("BC", bc))
            self.lst_erp_results.addItem(item)
        for cli in clients:
            item = QListWidgetItem(f"[CLIENT] {cli.code_client} — {cli.nom_raison_sociale} ({cli.telephone or cli.telephone_2})")
            item.setData(1000, ("CLIENT", cli))
            self.lst_erp_results.addItem(item)
        if len(bcs) == 1 and not clients:
            self.lst_erp_results.setCurrentRow(0)
            self._activate_bc(bcs[0])
            self.lbl_erp_status.setText(f"1 BC trouvé ({bcs[0].numero_bc}) — chargement automatique en cours...")
        else:
            self.lbl_erp_status.setText(f"{len(bcs)} BC et {len(clients)} client(s) trouvé(s).")

    def _on_clients_loaded_seq(self, payload) -> None:
        self._cleanup_finished_workers()
        seq, clients = payload
        if seq != self._erp_req_seq:
            return
        self._on_clients_loaded(clients)

    def _on_clients_loaded(self, clients: List[ERPClientDTO]) -> None:
        self.lst_erp_results.clear()
        for cli in clients:
            item = QListWidgetItem(f"[CLIENT] {cli.code_client} — {cli.nom_raison_sociale} ({cli.telephone or cli.telephone_2})")
            item.setData(1000, ("CLIENT", cli))
            self.lst_erp_results.addItem(item)
        if not clients:
            self.lbl_erp_status.setText("Aucun client Polysoft trouvé pour cette recherche.")
        else:
            self.lbl_erp_status.setText(f"{len(clients)} client(s) trouvé(s). Cliquez pour sélectionner ou double-cliquez pour voir les BC.")

    def _search_erp_bc(self) -> None:
        if not self.erp:
            QMessageBox.warning(self, "ERP hors ligne", "Passerelle Polysoft indisponible.")
            return
        q = self.txt_erp_search.text().strip()
        if not q:
            return
        self._erp_req_seq += 1
        seq = self._erp_req_seq
        self.lbl_erp_status.setText("Recherche Bons de Commande Polysoft en cours...")

        def _fetch():
            assert self.erp is not None
            return seq, self.erp.rechercher_bc(numero_bc=q, limit=25)

        self._launch_erp_worker(_fetch, self._on_bcs_loaded_seq, self._on_erp_error)

    def _on_bcs_loaded_seq(self, payload) -> None:
        self._cleanup_finished_workers()
        seq, bcs = payload
        if seq != self._erp_req_seq:
            return
        self._on_bcs_loaded(bcs)

    def _on_bcs_loaded(self, bcs: List[ERPBonCommandeDTO]) -> None:
        self.lst_erp_results.clear()
        if not bcs:
            self.lbl_erp_status.setText("Aucun Bon de Commande trouvé pour ce numéro.")
            return
        for bc in bcs:
            item = QListWidgetItem(f"[BC] {bc.numero_bc} — {bc.nom_client} ({bc.date_bc or '-'})")
            item.setData(1000, ("BC", bc))
            self.lst_erp_results.addItem(item)
        if len(bcs) == 1:
            self.lst_erp_results.setCurrentRow(0)
            self._activate_bc(bcs[0])
            self.lbl_erp_status.setText(f"1 BC trouvé ({bcs[0].numero_bc}) — chargement automatique du client et des articles...")
        else:
            self.lbl_erp_status.setText(f"{len(bcs)} BC trouvé(s). Cliquez ou double-cliquez pour charger les articles.")

    def _clear_bc_selection(self) -> None:
        self._selected_bc = None
        self._lignes_bc_cache = []
        self.lst_bc_articles.clear()
        self.lbl_bc_resume.setText("Aucun BC Polysoft sélectionné (mode Hors ERP / Client seul)")

    def _reset_to_external_client(self) -> None:
        self._selected_erp_client = None
        self._clear_bc_selection()
        self._updating_client_fields = True
        try:
            self.txt_cli_nom.clear()
            self.txt_cli_tel.clear()
            self.txt_cli_adr.clear()
            self.txt_cli_mf.clear()
            self.txt_cli_cin.clear()
        finally:
            self._updating_client_fields = False
        self.lbl_erp_status.setText("Mode saisie Hors ERP (Cas C) activé.")
        self.txt_cli_nom.setFocus()

    def _on_client_nom_edited(self, _text: str) -> None:
        if self._updating_client_fields:
            return
        if self._selected_erp_client is not None:
            self._selected_erp_client = None
            self._clear_bc_selection()
            self.lbl_erp_status.setText("Nom modifié manuellement : bascule en client Hors ERP (Cas C).")

    def _fill_client_fields(self, cli: ERPClientDTO) -> None:
        bc_code = (self._selected_bc.code_client or "").strip().upper() if self._selected_bc else ""
        cli_code = (cli.code_client or "").strip().upper()
        if self._selected_bc and bc_code and cli_code and bc_code != cli_code:
            self._clear_bc_selection()
            self._lignes_ajoutees.clear()
            self.lst_lignes.clear()
        self._selected_erp_client = cli
        self._updating_client_fields = True
        try:
            self.txt_cli_nom.setText(cli.nom_raison_sociale)
            self.txt_cli_tel.setText(cli.telephone or cli.telephone_2)
            self.txt_cli_adr.setText(f"{cli.adresse} {cli.ville}".strip())
            self.txt_cli_mf.setText(cli.matricule_fiscal or "")
            self.txt_cli_cin.setText(cli.cin or "")
        finally:
            self._updating_client_fields = False

    def _on_erp_item_clicked(self, item: QListWidgetItem) -> None:
        kind, payload = item.data(1000)
        if kind == "CLIENT":
            self._fill_client_fields(payload)
        elif kind == "BC":
            self._activate_bc(payload)

    def _on_erp_item_activated(self, item: QListWidgetItem) -> None:
        if not self.erp:
            return
        kind, payload = item.data(1000)
        if kind == "CLIENT":
            self._fill_client_fields(payload)
            self._erp_req_seq += 1
            seq = self._erp_req_seq
            code_cli = payload.code_client

            def _fetch():
                assert self.erp is not None
                return seq, self.erp.rechercher_bc(code_client=code_cli, limit=25)

            self._launch_erp_worker(_fetch, self._on_bcs_loaded_seq, self._on_erp_error)
        elif kind == "BC":
            self._activate_bc(payload)

    def _activate_bc(self, bc: ERPBonCommandeDTO) -> None:
        if not self.erp:
            return
        self._bc_req_seq += 1
        seq = self._bc_req_seq
        self.lbl_bc_resume.setText(f"⏳ Chargement du BC {bc.numero_bc} ({bc.date_bc or '-'})...")

        def _load():
            assert self.erp is not None
            gar_def = self.db.get_duree_garantie_defaut_mois()
            return seq, bc, (
                self.erp.get_client(bc.code_client),
                self.erp.get_lignes_bc(bc.numero_bc, duree_garantie_defaut_mois=gar_def),
            )

        self._launch_erp_worker(_load, self._on_bc_lines_loaded_seq, self._on_bc_load_error)

    def _on_bc_load_error(self, exc: Exception) -> None:
        self._cleanup_finished_workers()
        self._clear_bc_selection()
        self._on_erp_error(exc)

    def _on_bc_lines_loaded_seq(self, payload) -> None:
        self._cleanup_finished_workers()
        seq, bc, data = payload
        if seq != self._bc_req_seq:
            return
        self._on_bc_lines_loaded(bc, data)

    def _on_bc_lines_loaded(self, bc: ERPBonCommandeDTO, data) -> None:
        cli, lignes = data
        self._selected_bc = bc
        if cli:
            self._fill_client_fields(cli)
        elif bc.nom_client:
            self._updating_client_fields = True
            try:
                self.txt_cli_nom.setText(bc.nom_client)
            finally:
                self._updating_client_fields = False
        self._lignes_bc_cache = lignes
        self.lst_bc_articles.clear()
        for l in lignes:
            gar_info = f"{l.statut_garantie_calcule.value} (fin: {l.date_fin_garantie or 'N/A'})"
            item = QListWidgetItem(f"{l.code_article} — {l.designation} (Qté BC: {l.quantite:g}) | {gar_info}")
            item.setData(1000, l)
            self.lst_bc_articles.addItem(item)
        if len(lignes) == 1:
            self.lst_bc_articles.setCurrentRow(0)
        self.lbl_bc_resume.setText(f"✓ BC {bc.numero_bc} chargé ({len(lignes)} article(s) disponibles à l'étape 2)")

    def _on_erp_error(self, exc: Exception) -> None:
        self._cleanup_finished_workers()
        msg = f"Mode dégradé — ERP Polysoft injoignable : {exc}" if isinstance(exc, ERPGatewayOfflineError) else str(exc)
        self.lbl_erp_status.setText(msg)
        QMessageBox.warning(self, "Erreur ERP Polysoft", msg)

    # =========================================================================
    # GESTION LIGNES & PHOTOS
    # =========================================================================

    def _on_bc_article_selected(self, current: Optional[QListWidgetItem], _prev: Optional[QListWidgetItem]) -> None:
        if current is None:
            return
        art: ERPLigneBCDTO = current.data(1000)
        max_qte = max(1, int(art.quantite))
        self.spn_qte.setMaximum(max_qte)
        self.spn_qte.setValue(min(1, max_qte))
        if hasattr(self, "cmb_fournisseur_erp"):
            self.cmb_fournisseur_erp.setCurrentText((art.fournisseur or "").strip())

    def _on_bc_article_double_clicked(self, item: QListWidgetItem) -> None:
        """Ajoute directement l'article ERP sélectionné au dossier SAV par double-clic."""
        self.lst_bc_articles.setCurrentItem(item)
        self._on_bc_article_selected(item, None)
        self._add_selected_erp_article()

    def _refresh_lignes_widget(self) -> None:
        self.lst_lignes.clear()
        for ligne in self._lignes_ajoutees:
            if ligne.type_ligne == TypeLigne.ARTICLE_EXTERNE:
                self.lst_lignes.addItem(f"[EXTERNE] {ligne.designation} x{ligne.quantite:g} ({ligne.type_garantie_retenu.value})")
            else:
                suffix = f" [Partie: {ligne.libelle_partie}]" if ligne.est_partie_libre else ""
                self.lst_lignes.addItem(
                    f"{ligne.code_article_erp} — {ligne.designation}{suffix} x{ligne.quantite:g} ({ligne.type_garantie_retenu.value})"
                )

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
            self._constats_sel.add(libelle)

            # Ajustements automatiques identiques à la Saisie Rapide
            if libelle in (CONSTAT_REGLAGE, CONSTAT_PIECE_CMD) and hasattr(self, "cmb_mode"):
                idx_m = self.cmb_mode.findData(ModeIntervention.VISITE_DOMICILE)
                if idx_m >= 0:
                    self.cmb_mode.setCurrentIndex(idx_m)
            elif libelle == CONSTAT_RETOUR_ATELIER and hasattr(self, "cmb_mode"):
                idx_m = self.cmb_mode.findData(ModeIntervention.RETOUR_USINE)
                if idx_m >= 0:
                    self.cmb_mode.setCurrentIndex(idx_m)
            elif libelle == CONSTAT_HORS_GARANTIE:
                idx_g = self.cmb_garantie_choix.findData(TypeGarantie.HORS_GARANTIE)
                if idx_g >= 0:
                    self.cmb_garantie_choix.setCurrentIndex(idx_g)
                changed = False
                for l in self._lignes_ajoutees:
                    if l.type_ligne == TypeLigne.ARTICLE_ERP and l.type_garantie_retenu == TypeGarantie.SOUS_GARANTIE:
                        l.type_garantie_retenu = TypeGarantie.HORS_GARANTIE
                        l.derogation = False
                        l.motif_derogation = None
                        l.derogation_validee_par = None
                        l.date_derogation = None
                        changed = True
                if changed:
                    self._refresh_lignes_widget()
        else:
            self._constats_sel.discard(libelle)
            if libelle == CONSTAT_HORS_GARANTIE:
                idx_auto = self.cmb_garantie_choix.findData(None)
                if idx_auto >= 0 and self.cmb_garantie_choix.currentData() == TypeGarantie.HORS_GARANTIE:
                    self.cmb_garantie_choix.setCurrentIndex(idx_auto)
                changed = False
                for l in self._lignes_ajoutees:
                    if l.type_ligne == TypeLigne.ARTICLE_ERP and l.type_garantie_calcule == TypeGarantie.SOUS_GARANTIE:
                        l.type_garantie_retenu = TypeGarantie.SOUS_GARANTIE
                        changed = True
                if changed:
                    self._refresh_lignes_widget()
        btn = self._constat_buttons.get(libelle)
        if btn is not None:
            btn.setText(f"✓ {libelle}" if checked else libelle)
        self._sync_action_panel()

    def _compose_panne_text(self) -> str:
        parts: List[str] = []
        if self._constats_sel:
            parts.append("Constats : " + " | ".join(sorted(self._constats_sel)))
        if self.txt_desc_panne.toPlainText().strip():
            parts.append(self.txt_desc_panne.toPlainText().strip())
        return "\n".join(parts)

    def _sync_panne_to_lines(self) -> None:
        new_panne = self._compose_panne_text()
        est_libre = self.chk_partie_libre.isChecked()
        lib_partie = self.txt_libelle_partie.text().strip() or None
        for l in self._lignes_ajoutees:
            if not l.description_panne or l.description_panne == self._last_auto_panne:
                l.description_panne = new_panne
            if est_libre:
                l.est_partie_libre = True
                if lib_partie:
                    l.libelle_partie = lib_partie
        self._last_auto_panne = new_panne

    def _add_selected_erp_article(self) -> None:
        item = self.lst_bc_articles.currentItem()
        if not item:
            QMessageBox.information(self, "Sélection", "Sélectionnez un article du BC dans la liste ci-dessus.")
            return
        art: ERPLigneBCDTO = item.data(1000)
        est_libre = self.chk_partie_libre.isChecked()
        lib_partie = self.txt_libelle_partie.text().strip() or None
        for ex in self._lignes_ajoutees:
            if ex.code_article_erp == art.code_article and (ex.libelle_partie or "") == (lib_partie or ""):
                QMessageBox.information(self, "Doublon article", "Cet article (avec la même partie) est déjà ajouté.")
                return

        raw_gar = self.cmb_garantie_choix.currentData()
        gar_calculee = art.statut_garantie_calcule
        gar_retenue = TypeGarantie(raw_gar) if raw_gar else gar_calculee
        if CONSTAT_HORS_GARANTIE in self._constats_sel and gar_retenue == TypeGarantie.SOUS_GARANTIE:
            gar_retenue = TypeGarantie.HORS_GARANTIE
        est_derog = gar_calculee == TypeGarantie.HORS_GARANTIE and gar_retenue == TypeGarantie.SOUS_GARANTIE
        if est_derog and not self._has_derogation_perm():
            QMessageBox.warning(
                self,
                "Permission requise",
                "Vous n'avez pas le droit 'garantie:derogation' pour passer un article hors garantie sous garantie.",
            )
            return
        motif_derog = self.txt_motif_derog.text().strip() or None
        panne_txt = self._compose_panne_text()
        self._last_auto_panne = panne_txt
        try:
            ligne = SAVReclamationLigne(
                type_ligne=TypeLigne.ARTICLE_ERP,
                code_article_erp=art.code_article,
                designation=art.designation,
                famille=art.famille,
                fournisseur=(
                    self.cmb_fournisseur_erp.currentText().strip()
                    if hasattr(self, "cmb_fournisseur_erp") and self.cmb_fournisseur_erp.currentText().strip()
                    else (art.fournisseur or "")
                ),
                quantite=Decimal(self.spn_qte.value()),
                date_livraison_origine=art.date_livraison_bl,
                date_fin_garantie=art.date_fin_garantie,
                est_partie_libre=est_libre,
                libelle_partie=lib_partie,
                description_panne=panne_txt,
                type_garantie_calcule=gar_calculee,
                type_garantie_retenu=gar_retenue,
                derogation=est_derog,
                motif_derogation=motif_derog if est_derog else None,
                derogation_validee_par=self.utilisateur if est_derog else None,
                date_derogation=datetime.now() if est_derog else None,
            )
        except ValueError as exc:
            QMessageBox.warning(self, "Validation", str(exc))
            return

        self._lignes_ajoutees.append(ligne)
        self._refresh_lignes_widget()
        self._sync_action_panel()

    def _add_external_article(self) -> None:
        des = self.txt_ext_art.text().strip()
        if not des:
            QMessageBox.warning(self, "Validation", "Saisissez la désignation de l'article externe.")
            return
        panne_txt = self._compose_panne_text()
        self._last_auto_panne = panne_txt
        try:
            ligne = SAVReclamationLigne(
                type_ligne=TypeLigne.ARTICLE_EXTERNE,
                designation=des,
                fournisseur=self.txt_ext_marque.text().strip(),
                quantite=Decimal(self.spn_qte.value()),
                est_partie_libre=self.chk_partie_libre.isChecked(),
                libelle_partie=self.txt_libelle_partie.text().strip() or None,
                description_panne=panne_txt,
                type_garantie_calcule=TypeGarantie.EXTERNE_PAYANT,
                type_garantie_retenu=TypeGarantie.EXTERNE_PAYANT,
            )
        except ValueError as exc:
            QMessageBox.warning(self, "Validation", str(exc))
            return

        self._lignes_ajoutees.append(ligne)
        self._refresh_lignes_widget()
        self.txt_ext_art.clear()
        self._sync_action_panel()

    def _remove_selected_ligne(self) -> None:
        idx = self.lst_lignes.currentRow()
        if 0 <= idx < len(self._lignes_ajoutees):
            self._lignes_ajoutees.pop(idx)
            self.lst_lignes.takeItem(idx)
            self._sync_action_panel()

    def _pick_photos(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self,
            "Sélectionner des photos / justificatifs",
            "",
            "Images (*.jpg *.jpeg *.png *.webp *.bmp)",
        )
        for f in files:
            p = Path(f)
            if p not in self._photos_sources:
                self._photos_sources.append(p)
                self.lst_photos.addItem(p.name)

    def _clear_photos(self) -> None:
        self._photos_sources.clear()
        self.lst_photos.clear()

    # =========================================================================
    # CRÉATION FINALE ATOMIQUE & ASYNCHRONE
    # =========================================================================

    def _build_creation_payload(self) -> Optional[SAVReclamation]:
        nom_saisi = self.txt_cli_nom.text().strip()
        tel_saisi = self.txt_cli_tel.text().strip()
        adr_saisie = self.txt_cli_adr.text().strip()
        mf_saisi = self.txt_cli_mf.text().strip() or None
        cin_saisi = self.txt_cli_cin.text().strip() or None

        if self._selected_erp_client:
            client = SAVClient.from_erp_dto(self._selected_erp_client)
            # Préserver les modifications saisies par l'utilisateur sur téléphone/adresse/MF/CIN
            client.telephone = tel_saisi
            client.adresse = adr_saisie
            client.matricule_fiscal = mf_saisi
            client.cin = cin_saisi
            source = SourceOrigine.BC_ERP if self._selected_bc else SourceOrigine.CLIENT_ERP
        else:
            client = SAVClient(
                nom_raison_sociale=nom_saisi,
                est_externe=True,
                telephone=tel_saisi,
                adresse=adr_saisie,
                matricule_fiscal=mf_saisi,
                cin=cin_saisi,
                a_rapprocher_erp=bool(self.erp and self.erp.is_degraded),
            )
            source = SourceOrigine.EXTERNE

        # Contrôle doublons RG-17 (ERP + hors ERP via nom / téléphone)
        for l in self._lignes_ajoutees:
            doublons = self.db.verifier_doublon_ouvert(
                code_client_erp=client.code_client_erp,
                code_article_erp=l.code_article_erp,
                designation=l.designation,
                nom_client=client.nom_raison_sociale,
                telephone=client.telephone,
            )
            if doublons:
                rep = QMessageBox.question(
                    self,
                    "Alerte doublon (RG-17)",
                    f"Un dossier non clôturé existe déjà ({', '.join(doublons)}) pour cet article. Continuer ?",
                )
                if rep != QMessageBox.StandardButton.Yes:
                    return None

        auto = self.chk_auto_transition.isChecked()
        kind = self._resolve_workflow_kind()
        mode_key = self._mode_selection_kind()
        if auto:
            mode = (
                ModeIntervention.RETOUR_USINE
                if kind in ("RETOUR_BR", "RETOUR_BE")
                else ModeIntervention.VISITE_DOMICILE
            )
        else:
            mode = self._mode_intervention_db()

        sans_planif = (mode_key == "VISITE") and (not auto)
        qd_pred = self.dt_date_predictive.date()
        dt_pred = date(qd_pred.year(), qd_pred.month(), qd_pred.day()) if sans_planif else None

        return SAVReclamation(
            numero_dossier="",
            source_origine=source,
            mode_intervention=mode,
            client=client,
            canal_reception=CanalReception(self.cmb_canal.currentData()),
            priorite=Priorite(self.cmb_priorite.currentData()),
            numero_bc_erp=self._selected_bc.numero_bc if self._selected_bc else None,
            date_bc_erp=self._selected_bc.date_bc if self._selected_bc else None,
            magasin_bc_erp=self._selected_bc.depot if self._selected_bc else None,
            adresse_intervention=(
                client.adresse
                if mode_key == "ARTICLE_RECU"
                else (self.txt_adresse_interv.text().strip() or client.adresse)
            ),
            remarques_client=(
                self.txt_remarques_client.toPlainText().strip()
                if mode_key != "ARTICLE_RECU"
                else ""
            ),
            date_visite_predictive=dt_pred,
            id_agent_affecte=(
                self.cmb_agent.currentData()
                if (mode_key == "PRISE_EN_CHARGE_RETOUR" or (mode_key == "VISITE" and not sans_planif))
                else None
            ),
            id_agent_atelier=self.cmb_agent_atelier.currentData() if mode_key == "ARTICLE_RECU" else None,
            lignes=list(self._lignes_ajoutees),
            date_creation=datetime.now(),
        )

    def _collect_workflow_params(self) -> Dict[str, Any]:
        """Capture sur le thread Qt principal tous les paramètres UI nécessaires au worker."""
        article_recu = self._mode_selection_kind() == "ARTICLE_RECU"
        return {
            "auto_transition": self.chk_auto_transition.isChecked(),
            "kind": self._resolve_workflow_kind(),
            "constats": sorted(self._constats_sel),
            "desc_libre": self.txt_desc_panne.toPlainText().strip(),
            "chauffeur": None if article_recu else (self.txt_chauffeur.currentText().strip() or None),
            "camion": None if article_recu else (self.txt_camion.currentText().strip() or None),
            "photos_sources": list(self._photos_sources),
            "dt_slot_debut": datetime.fromtimestamp(self.dt_slot_debut.dateTime().toSecsSinceEpoch()),
            "dt_slot_fin": datetime.fromtimestamp(self.dt_slot_fin.dateTime().toSecsSinceEpoch()),
            "dt_passage_reel": datetime.fromtimestamp(self.dt_passage_reel.dateTime().toSecsSinceEpoch()),
        }

    def _run_workflow_creation(self, rec: SAVReclamation, params: Dict[str, Any]) -> Dict[str, Any]:
        """Exécute la création + le routage métier complet en une seule transaction SQLite atomique."""
        auto = bool(params["auto_transition"])
        is_visite_sans_auto = (not auto) and (rec.mode_intervention == ModeIntervention.VISITE_DOMICILE)
        parcours = str(params["kind"]) if auto else ("PRISE_EN_CHARGE" if is_visite_sans_auto else "OUVERT")
        nom_soc = self.db.get_nom_societe_polysoft()
        entete = self.db.get_entete_polysoft(rec.magasin_bc_erp)
        constats_ref = [c.libelle for c in self.db.lister_constats_rapides(actifs_seulement=True)]
        nom_tech = self._nom_agent_selectionne(rec.id_agent_affecte)

        return self.db.creer_reclamation_parcours_atomique(
            reclamation=rec,
            utilisateur=self.utilisateur,
            role=self.role,
            parcours=parcours,
            photos_sources=list(params["photos_sources"]),
            constats_rapides=list(params["constats"]),
            compte_rendu=str(params["desc_libre"]) or None,
            chauffeur=params["chauffeur"],
            camion=params["camion"],
            dt_rdv_debut=params["dt_slot_debut"],
            dt_rdv_fin=params["dt_slot_fin"],
            dt_passage_reelle=params["dt_passage_reel"],
            emettre_document=auto or is_visite_sans_auto,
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

    def _run_atomic_creation(self, rec: SAVReclamation):
        """Point d'entrée rétrocompatible (tests) retournant `(reclamation, pdf_br)`."""
        res = self._run_workflow_creation(rec, self._collect_workflow_params())
        return res["rec"], res["pdf_br"]

    def _set_creation_busy(self, busy: bool) -> None:
        self._creation_in_progress = busy
        for btn_id in (QWizard.WizardButton.FinishButton, QWizard.WizardButton.BackButton, QWizard.WizardButton.CancelButton):
            btn = self.button(btn_id)
            if btn is not None:
                btn.setEnabled(not busy)

    def _start_async_creation(self) -> None:
        if self._creation_in_progress:
            return
        try:
            rec = self._build_creation_payload()
        except Exception as exc:
            QMessageBox.critical(self, "Validation dossier", str(exc))
            return
        if rec is None:
            return

        params = self._collect_workflow_params()
        self._set_creation_busy(True)
        worker = AsyncWorker(self._run_workflow_creation, rec, params)
        self._active_workers.add(worker)
        worker.signals.finished.connect(self._on_creation_finished)
        worker.signals.error.connect(self._on_creation_error)
        self.pool.start(worker)

    def _apply_creation_result(self, res: Dict[str, Any]) -> None:
        self.reclamation_creee = res["rec"]
        self.pdf_pc_genere = res.get("pdf_pc")
        self.pdf_visite_genere = res["pdf_visite"]
        self.pdf_be_genere = res["pdf_be"]
        self.pdf_br_genere = res["pdf_br"]
        self.pdf_bl_genere = res["pdf_bl"]
        self.ouvrir_devis = bool(res["ouvrir_devis"])

    def _on_creation_finished(self, result: Dict[str, Any]) -> None:
        self._cleanup_finished_workers()
        self._set_creation_busy(False)
        self._apply_creation_result(result)
        self._creation_confirmed = True
        self.accept()

    def _on_creation_error(self, exc: Exception) -> None:
        self._cleanup_finished_workers()
        self._set_creation_busy(False)
        self._creation_confirmed = False
        QMessageBox.critical(
            self,
            "Création annulée (aucune donnée enregistrée)",
            f"La création du dossier SAV a échoué et a été entièrement annulée :\n{exc}",
        )

    def _finalize_creation(self) -> bool:
        """Point d'entrée synchrone (tests) — la création atomique protège contre tout état partiel."""
        try:
            rec = self._build_creation_payload()
            if rec is None:
                return False
            res = self._run_workflow_creation(rec, self._collect_workflow_params())
            self._apply_creation_result(res)
            return True
        except Exception as exc:
            QMessageBox.critical(
                self,
                "Création annulée (aucune donnée enregistrée)",
                f"La création du dossier SAV a échoué et a été entièrement annulée :\n{exc}",
            )
            return False
