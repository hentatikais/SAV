# -*- coding: utf-8 -*-
"""
sav_main.py — Point d'entrée & Fenêtre Principale Desktop PySide6 (Windows 10/11).

Respecte les Hard Constraints :
  - Zéro requête SQL ou génération PDF sur le thread principal Qt (`ui/workers.py`).
  - Bandeau d'alerte « Mode dégradé — ERP hors ligne » si Polysoft est injoignable (RG-09).
  - Thème natif Windows 11 Clair/Sombre + barre de titre DWM (`ui/themes.py`, `ui/windows_native.py`).
  - Authentification utilisateur dédiée + contrôle RBAC.
"""

from __future__ import annotations

import csv
import logging
import os
import sys
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from PySide6.QtCore import QDate, QSettings, Qt, QThreadPool, QTimer
from PySide6.QtGui import QColor, QFont, QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from erp_gateway import ERPConfigError, PolysoftERPGateway
from i18n import (
    get_langue,
    install_auto_translator,
    is_rtl,
    set_langue,
    tr,
    tr_mode,
    tr_priorite,
    tr_statut,
    translate_widget_tree,
)
from models import (
    ModeIntervention,
    RoleUtilisateur,
    SAVUtilisateur,
    StatutDossier,
)
from sav_database import SAVDatabase
from sav_logging import setup_logging
from sav_security import utilisateur_a_permission
from ui.dialog_alertes import DialogAlertesSAV
from ui.dialog_configuration import DialogConfigurationSAV
from ui.dialog_devis import DialogDevisReglements
from ui.dialog_pdf_preview import DialogApercuImpressionPDF
from ui.dialog_saisie_rapide import DialogSaisieRapide
from ui.tab_dashboard import DashboardKPITab
from ui.tab_pilotage import PilotageDelaisFournisseursTab
from ui.tab_planning import PlanningTourneesTab
from ui.themes import get_stylesheet
from ui.windows_native import apply_windows_titlebar_theme, detect_windows_dark_mode
from ui.wizard_reclamation import WizardReclamationDialog
from ui.wizard_transition import WizardTransitionStatut
from ui.workers import AsyncWorker


class LoginDialog(QDialog):
    """Dialogue d'authentification applicative (indépendante de Polysoft)."""

    def __init__(self, db: SAVDatabase, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.db = db
        self.user: Optional[SAVUtilisateur] = None
        self.setWindowTitle("Connexion — Module SAV")
        self.setFixedWidth(360)

        lay = QVBoxLayout(self)
        form = QFormLayout()
        self.txt_login = QLineEdit()
        self.txt_login.setPlaceholderText("Identifiant (ex: admin)")
        self.txt_pwd = QLineEdit()
        self.txt_pwd.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow("Identifiant :", self.txt_login)
        form.addRow("Mot de passe :", self.txt_pwd)
        lay.addLayout(form)

        btn_login = QPushButton("Se connecter")
        btn_login.clicked.connect(self._do_login)
        lay.addWidget(btn_login)

    def _do_login(self) -> None:
        user = self.db.authentifier_utilisateur(self.txt_login.text(), self.txt_pwd.text())
        if not user:
            QMessageBox.warning(self, "Échec connexion", "Identifiant ou mot de passe incorrect.")
            return
        self.user = user
        self.accept()


class DialogChangementMdpObligatoire(QDialog):
    """Impose la définition d'un mot de passe personnel lors de la première connexion d'un compte initial."""

    def __init__(self, db: SAVDatabase, user: SAVUtilisateur, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.db = db
        self.user = user
        self.setWindowTitle("Sécurité — Changement de mot de passe requis")
        self.setFixedWidth(420)

        lay = QVBoxLayout(self)
        lbl = QLabel(
            f"Première connexion du compte <b>{user.login}</b>.<br>"
            "Veuillez définir un mot de passe personnel (minimum 8 caractères, différent du mot de passe initial)."
        )
        lbl.setWordWrap(True)
        lay.addWidget(lbl)

        form = QFormLayout()
        self.txt_new = QLineEdit()
        self.txt_new.setEchoMode(QLineEdit.EchoMode.Password)
        self.txt_new.setPlaceholderText("Nouveau mot de passe (min. 8 caractères)")
        self.txt_confirm = QLineEdit()
        self.txt_confirm.setEchoMode(QLineEdit.EchoMode.Password)
        self.txt_confirm.setPlaceholderText("Confirmer le nouveau mot de passe")
        form.addRow("Nouveau mot de passe :", self.txt_new)
        form.addRow("Confirmation :", self.txt_confirm)
        lay.addLayout(form)

        hl = QHBoxLayout()
        hl.addStretch()
        btn_cancel = QPushButton("Quitter")
        btn_cancel.setProperty("secondary", True)
        btn_cancel.clicked.connect(self.reject)
        btn_save = QPushButton("✓ Enregistrer et continuer")
        btn_save.clicked.connect(self._save)
        hl.addWidget(btn_cancel)
        hl.addWidget(btn_save)
        lay.addLayout(hl)

    def _save(self) -> None:
        pwd1 = self.txt_new.text()
        pwd2 = self.txt_confirm.text()
        if len(pwd1) < 8:
            QMessageBox.warning(self, "Mot de passe trop court", "Le mot de passe doit contenir au moins 8 caractères.")
            return
        if pwd1 != pwd2:
            QMessageBox.warning(self, "Confirmation", "Les deux mots de passe ne correspondent pas.")
            return
        if pwd1 == "admin1234":
            QMessageBox.warning(
                self,
                "Mot de passe interdit",
                "Choisissez un mot de passe différent du mot de passe initial par défaut.",
            )
            return
        assert self.user.id_utilisateur is not None
        self.db.changer_mot_de_passe_utilisateur(self.user.id_utilisateur, pwd1, doit_changer_mdp=False)
        self.accept()


class SAVMainWindow(QMainWindow):
    """Fenêtre principale du Module SAV Desktop."""

    def __init__(
        self,
        db: SAVDatabase,
        erp: Optional[PolysoftERPGateway],
        user: SAVUtilisateur,
        dark_mode: bool = False,
    ) -> None:
        super().__init__()
        self.db = db
        self.erp = erp
        self.user = user
        self.dark_mode = dark_mode
        self.pool = QThreadPool.globalInstance()
        self._rows_cache: List[Dict[str, Any]] = []
        self._alertes_cache: List[Dict[str, Any]] = []
        self._alertes_by_id: Dict[int, Dict[str, Any]] = {}
        self._active_workers: Set[AsyncWorker] = set()
        self._page_courante: int = 1
        self._total_dossiers_filtres: int = 0

        self.setWindowTitle(f"Module SAV — {user.nom_complet} ({user.role.value})")
        self.resize(1180, 720)
        self._pending_update: Optional[Dict[str, Any]] = None
        self._desktop_toast: Any = None
        self._desktop_notifier: Any = None
        from windows_notifications import write_active_desktop_session

        write_active_desktop_session(user.login)
        self._build_ui()
        self._restore_window_prefs()
        self._apply_theme(dark_mode)
        set_langue(self.db.get_langue_interface())
        self._apply_language()
        self._check_erp_health_async()
        self._refresh_dossiers_async()
        self._refresh_alertes_async()
        self._mobile_web_url: str = "http://127.0.0.1:8000"
        self._mobile_autostart_attempted: bool = False
        self._check_mobile_server_async(auto_start=True)

        # Vérification silencieuse de mise à jour Velopack (5 s après ouverture, non bloquant)
        QTimer.singleShot(5000, self._check_updates_async)

        # Vérification périodique des alertes (intervalle configurable)
        self._alert_timer = QTimer(self)
        self._alert_timer.timeout.connect(self._refresh_alertes_async)
        interval_min = int(self.db.get_config_alertes().get("intervalle_min", 5))
        self._alert_timer.start(interval_min * 60 * 1000)

        # Vérification périodique du serveur web mobile & Tailscale (30s)
        self._mobile_timer = QTimer(self)
        self._mobile_timer.timeout.connect(self._check_mobile_server_async)
        self._mobile_timer.start(30 * 1000)

        # Synchronisation multi-postes automatique (60 s quand la fenêtre est active)
        self._auto_refresh_timer = QTimer(self)
        self._auto_refresh_timer.timeout.connect(self._on_auto_refresh_tick)
        if self.db.is_turso:
            self._auto_refresh_timer.start(60 * 1000)

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)

        # Bandeau Mode Dégradé ERP (RG-09)
        self.lbl_degraded = QLabel("⚠ Mode dégradé — ERP Polysoft hors ligne (les dossiers existants restent accessibles via snapshots)")
        self.lbl_degraded.setObjectName("degradedBanner")
        self.lbl_degraded.setVisible(False)
        root.addWidget(self.lbl_degraded)

        # Bandeau Résilience Réseau (Poste Client Distant hors ligne)
        self.lbl_net_banner = QLabel("")
        self.lbl_net_banner.setStyleSheet(
            "background-color: #FEF3C7; color: #92400E; border: 1px solid #F59E0B; "
            "border-radius: 6px; padding: 6px 10px; font-weight: 600;"
        )
        self.lbl_net_banner.setWordWrap(True)
        self.lbl_net_banner.setVisible(False)
        root.addWidget(self.lbl_net_banner)

        # Bandeau Mise à jour automatique Velopack
        self.update_bar_widget = QWidget()
        upd_bar = QHBoxLayout(self.update_bar_widget)
        upd_bar.setContentsMargins(8, 5, 8, 5)
        self.update_bar_widget.setStyleSheet(
            "background-color: #DBEAFE; border: 1px solid #3B82F6; border-radius: 6px;"
        )
        self.lbl_update_msg = QLabel("")
        self.lbl_update_msg.setStyleSheet("color: #1E40AF; font-weight: 700; border: none; background: transparent;")
        self.btn_install_update = QPushButton("⬆ Installer & redémarrer")
        self.btn_install_update.setStyleSheet("background-color: #2563EB; color: white; padding: 4px 12px;")
        self.btn_install_update.clicked.connect(self._install_pending_update)
        btn_dismiss_upd = QPushButton("×")
        btn_dismiss_upd.setFixedWidth(28)
        btn_dismiss_upd.setProperty("secondary", True)
        btn_dismiss_upd.clicked.connect(lambda: self.update_bar_widget.setVisible(False))
        upd_bar.addWidget(self.lbl_update_msg, 1)
        upd_bar.addWidget(self.btn_install_update)
        upd_bar.addWidget(btn_dismiss_upd)
        self.update_bar_widget.setVisible(False)
        root.addWidget(self.update_bar_widget)

        # Bandeau Alertes SAV (BR non effectué, retard réparation, retard livraison)
        self.alert_bar_widget = QWidget()
        alert_bar = QHBoxLayout(self.alert_bar_widget)
        alert_bar.setContentsMargins(8, 6, 8, 6)
        self.alert_bar_widget.setStyleSheet(
            "background-color: #FEE2E2; border: 1px solid #EF4444; border-radius: 6px;"
        )
        self.lbl_alertes = QLabel("")
        self.lbl_alertes.setStyleSheet("color: #991B1B; font-weight: 700; border: none; background: transparent;")
        self.btn_voir_alertes = QPushButton("Voir les alertes")
        self.btn_voir_alertes.setStyleSheet("background-color: #DC2626; color: white; padding: 4px 12px;")
        self.btn_voir_alertes.clicked.connect(self._open_alertes_dialog)
        alert_bar.addWidget(self.lbl_alertes, 1)
        alert_bar.addWidget(self.btn_voir_alertes)
        self.alert_bar_widget.setVisible(False)
        root.addWidget(self.alert_bar_widget)

        # Bandeau Entête Dossier téléchargée de Polysoft (ParamMagasin)
        self.lbl_entete_polysoft = QLabel("")
        self.lbl_entete_polysoft.setStyleSheet("padding: 6px 10px; font-size: 9pt; color: #475569;")
        self.lbl_entete_polysoft.setWordWrap(True)
        self.lbl_entete_polysoft.setVisible(False)
        root.addWidget(self.lbl_entete_polysoft)
        self._render_entete_label(self.db.get_entete_polysoft())

        self.main_tabs = QTabWidget()
        tab_dossiers = QWidget()
        dossiers_lay = QVBoxLayout(tab_dossiers)
        self.main_tabs.addTab(tab_dossiers, "Dossiers SAV")

        forced_ag = self.user.id_agent if self.user.role == RoleUtilisateur.TECHNICIEN else None
        self.planning_tab = PlanningTourneesTab(
            self.db,
            self.user.login,
            on_open_dossier=self._open_dossier_by_id,
            forced_agent_id=forced_ag,
            parent=self,
        )
        self.main_tabs.addTab(self.planning_tab, "📅 Planning & Tournées")

        self.dashboard_tab = DashboardKPITab(self.db, parent=self)
        self.pilotage_tab = PilotageDelaisFournisseursTab(self.db, parent=self)
        if utilisateur_a_permission(self.user, "kpi:read") or utilisateur_a_permission(self.user, "export:comptable"):
            self.main_tabs.addTab(self.dashboard_tab, "Tableau de Bord KPI")
            self.main_tabs.addTab(self.pilotage_tab, "📈 Délais & Fournisseurs")
        self.main_tabs.currentChanged.connect(self._on_main_tab_changed)
        root.addWidget(self.main_tabs, 1)

        # Barre d'actions supérieure (Ligne 1 : Recherche + Statut + Boutons principaux)
        bar = QHBoxLayout()
        self.txt_search = QLineEdit()
        self.txt_search.setPlaceholderText("Rechercher (n° dossier / scan QR, n° BC, client, téléphone)...")
        self.txt_search.returnPressed.connect(self._on_search_return_pressed)

        self.cmb_statut_filter = QComboBox()
        self.cmb_statut_filter.addItem("Tous les statuts", None)
        for st in StatutDossier:
            if st == StatutDossier.OUVERT:
                continue  # Fusionné dans PRISE_EN_CHARGE
            self.cmb_statut_filter.addItem(st.value, st)
        self.cmb_statut_filter.currentIndexChanged.connect(self._on_filters_changed)

        can_create = utilisateur_a_permission(self.user, "reclamation:create")
        can_config = utilisateur_a_permission(self.user, "config:admin")

        self.btn_fast = QPushButton("⚡ Saisie rapide")
        self.btn_fast.clicked.connect(self._open_saisie_rapide)
        self.btn_fast.setVisible(can_create)
        if can_create:
            QShortcut(QKeySequence("Ctrl+N"), self, self._open_saisie_rapide)

        self.btn_new = QPushButton("+ Nouvelle réclamation")
        self.btn_new.setProperty("secondary", True)
        self.btn_new.clicked.connect(self._open_new_reclamation)
        self.btn_new.setVisible(can_create)

        self.btn_alertes_badge = QPushButton("🔔 Alertes (0)")
        self.btn_alertes_badge.setProperty("secondary", True)
        self.btn_alertes_badge.setToolTip("Afficher les alertes SAV actives")
        self.btn_alertes_badge.clicked.connect(self._open_alertes_dialog)

        self.btn_config = QPushButton("⚙ Configuration")
        self.btn_config.setProperty("secondary", True)
        self.btn_config.clicked.connect(self._open_configuration)
        self.btn_config.setVisible(can_config)

        self.btn_lang = QPushButton("عربي / FR")
        self.btn_lang.setProperty("secondary", True)
        self.btn_lang.setToolTip("Basculer la langue Français / Arabe (RTL)")
        self.btn_lang.clicked.connect(self._toggle_language)

        # Raccourcis clavier productivité (Ctrl+F recherche, F5 actualiser)
        QShortcut(QKeySequence("Ctrl+F"), self, self._focus_search)
        QShortcut(QKeySequence("F5"), self, self._force_refresh_all)

        bar.addWidget(self.txt_search, 2)
        bar.addWidget(self.cmb_statut_filter, 1)
        bar.addWidget(self.btn_fast)
        bar.addWidget(self.btn_new)
        bar.addWidget(self.btn_alertes_badge)
        bar.addWidget(self.btn_config)
        bar.addWidget(self.btn_lang)
        dossiers_lay.addLayout(bar)

        # Barre de filtres avancés (Ligne 2 : Technicien, Mode, Garantie, Période, Réinitialiser, Export)
        bar2 = QHBoxLayout()
        self.cmb_agent_filter = QComboBox()
        self._reload_agent_filter_combo()
        self.cmb_agent_filter.currentIndexChanged.connect(self._on_filters_changed)

        self.cmb_mode_filter = QComboBox()
        self.cmb_mode_filter.addItem("Tous modes", None)
        self.cmb_mode_filter.addItem("Retour usine", ModeIntervention.RETOUR_USINE)
        self.cmb_mode_filter.addItem("Visite domicile", ModeIntervention.VISITE_DOMICILE)
        self.cmb_mode_filter.currentIndexChanged.connect(self._on_filters_changed)

        self.cmb_garantie_filter = QComboBox()
        self.cmb_garantie_filter.addItem("Toutes garanties", None)
        self.cmb_garantie_filter.addItem("Sous garantie", "SOUS_GARANTIE")
        self.cmb_garantie_filter.addItem("Payant (HG / Externe)", "PAYANT")
        self.cmb_garantie_filter.currentIndexChanged.connect(self._on_filters_changed)

        self.chk_date_filter = QCheckBox("Période :")
        self.chk_date_filter.toggled.connect(self._on_date_filter_toggled)
        self.dt_filter_debut = QDateEdit(QDate.currentDate().addDays(-30))
        self.dt_filter_debut.setDisplayFormat("dd/MM/yyyy")
        self.dt_filter_debut.setCalendarPopup(True)
        self.dt_filter_debut.setEnabled(False)
        self.dt_filter_debut.dateChanged.connect(self._on_filters_changed)
        self.dt_filter_fin = QDateEdit(QDate.currentDate())
        self.dt_filter_fin.setDisplayFormat("dd/MM/yyyy")
        self.dt_filter_fin.setCalendarPopup(True)
        self.dt_filter_fin.setEnabled(False)
        self.dt_filter_fin.dateChanged.connect(self._on_filters_changed)

        self.btn_reset_filters = QPushButton("↺")
        self.btn_reset_filters.setProperty("secondary", True)
        self.btn_reset_filters.setProperty("compact", True)
        self.btn_reset_filters.setToolTip(tr("filter.reset_tooltip"))
        self.btn_reset_filters.setFixedWidth(36)
        self.btn_reset_filters.clicked.connect(self._reset_filters)

        self.btn_export = QPushButton(tr("btn.export_excel"))
        self.btn_export.setProperty("secondary", True)
        self.btn_export.clicked.connect(self._export_dossiers_async)

        bar2.addWidget(self.cmb_agent_filter, 1)
        bar2.addWidget(self.cmb_mode_filter, 1)
        bar2.addWidget(self.cmb_garantie_filter, 1)
        bar2.addWidget(self.chk_date_filter)
        bar2.addWidget(self.dt_filter_debut)
        bar2.addWidget(QLabel("→"))
        bar2.addWidget(self.dt_filter_fin)
        bar2.addWidget(self.btn_reset_filters)
        bar2.addWidget(self.btn_export)
        dossiers_lay.addLayout(bar2)

        # Tableau des dossiers SAV (double-clic -> Wizard complet du dossier)
        self.table = QTableWidget(0, 10)
        self.table.setHorizontalHeaderLabels(
            ["N° Dossier", "N° BC", "Date", "Client", "Téléphone", "Technicien", "Mode", "Garantie", "Statut", "Priorité"]
        )
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.itemDoubleClicked.connect(self._open_transition_wizard)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._on_table_context_menu)
        QShortcut(QKeySequence(Qt.Key.Key_Return), self.table, self._open_transition_wizard)
        dossiers_lay.addWidget(self.table, 1)

        # Pied de tableau : Wizard + Pagination complète
        act = QHBoxLayout()
        self.btn_wizard_statut = QPushButton("➡ Ouvrir le Wizard du dossier (Statut, Technicien, RDV, Devis, PDF)")
        self.btn_wizard_statut.clicked.connect(self._open_transition_wizard)
        act.addWidget(self.btn_wizard_statut)
        act.addStretch()

        self.cmb_page_size = QComboBox()
        self.cmb_page_size.addItem("50 / page", 50)
        self.cmb_page_size.addItem("100 / page", 100)
        self.cmb_page_size.addItem("250 / page", 250)
        self.cmb_page_size.setCurrentIndex(1)
        self.cmb_page_size.currentIndexChanged.connect(self._on_filters_changed)

        self.btn_page_prev = QPushButton("◀ Préc.")
        self.btn_page_prev.setProperty("secondary", True)
        self.btn_page_prev.clicked.connect(lambda: self._change_page(-1))

        self.lbl_pagination = QLabel("0 dossier")
        self.lbl_pagination.setStyleSheet("font-weight: 600; padding: 0 8px;")

        self.btn_page_next = QPushButton("Suiv. ▶")
        self.btn_page_next.setProperty("secondary", True)
        self.btn_page_next.clicked.connect(lambda: self._change_page(1))

        act.addWidget(self.cmb_page_size)
        act.addWidget(self.btn_page_prev)
        act.addWidget(self.lbl_pagination)
        act.addWidget(self.btn_page_next)
        dossiers_lay.addLayout(act)

        # Voyant en direct Serveur Mobile (127.0.0.1:8000) + Tailscale dans la barre d'état
        self.lbl_mobile_status = QLabel("⚪ Serveur Mobile : vérification...")
        self.lbl_mobile_status.setStyleSheet("padding: 2px 8px; font-weight: 600;")
        self.btn_start_mobile_server = QPushButton("▶ Démarrer serveur")
        self.btn_start_mobile_server.setProperty("secondary", True)
        self.btn_start_mobile_server.setStyleSheet("padding: 2px 10px;")
        self.btn_start_mobile_server.setVisible(False)
        self.btn_start_mobile_server.clicked.connect(self._start_mobile_server_clicked)
        self.btn_copy_mobile_url = QPushButton("📋 Copier lien Web Techniciens")
        self.btn_copy_mobile_url.setProperty("secondary", True)
        self.btn_copy_mobile_url.setStyleSheet("padding: 2px 10px;")
        self.btn_copy_mobile_url.clicked.connect(self._copy_mobile_url)
        from app_updater import get_current_app_version

        mode_lbl = "Client Distant" if self.db.is_turso else "Serveur Local"
        self.lbl_app_version = QLabel(f"v{get_current_app_version()} · {mode_lbl}")
        self.lbl_app_version.setStyleSheet("padding: 2px 8px; color: #64748B; font-size: 8.5pt;")
        sb = self.statusBar()
        if sb is not None:
            sb.addPermanentWidget(self.lbl_app_version)
            sb.addPermanentWidget(self.lbl_mobile_status)
            sb.addPermanentWidget(self.btn_start_mobile_server)
            sb.addPermanentWidget(self.btn_copy_mobile_url)

    def _apply_theme(self, dark_mode: bool) -> None:
        self.dark_mode = dark_mode
        app = QApplication.instance()
        if isinstance(app, QApplication):
            app.setStyleSheet(get_stylesheet(dark_mode))
        apply_windows_titlebar_theme(self, dark_mode)
        if getattr(self, "_rows_cache", None):
            self._populate_table(self._rows_cache)

    def _toggle_theme(self) -> None:
        self._apply_theme(not self.dark_mode)

    def _toggle_language(self) -> None:
        nouvelle = "ar" if get_langue() == "fr" else "fr"
        set_langue(nouvelle)
        self.db.set_langue_interface(nouvelle)
        self._apply_language()
        self._on_alertes_loaded(self._alertes_cache, notify_screen=False)

    def _apply_language(self) -> None:
        lang = get_langue()
        direction = Qt.LayoutDirection.RightToLeft if is_rtl(lang) else Qt.LayoutDirection.LeftToRight
        app = QApplication.instance()
        if isinstance(app, QApplication):
            app.setLayoutDirection(direction)
        self.setLayoutDirection(direction)
        self.setWindowTitle(
            f"{tr('app.title', lang)} — {self.user.nom_complet} ({self.user.role.value})"
        )
        self.main_tabs.setTabText(0, tr("tab.dossiers", lang))
        if self.main_tabs.count() > 1:
            self.main_tabs.setTabText(1, f"📅 {tr('tab.planning', lang)}")
        if self.main_tabs.count() > 2:
            self.main_tabs.setTabText(2, tr("tab.kpi", lang))
        if self.main_tabs.count() > 3:
            self.main_tabs.setTabText(3, f"📈 {tr('tab.pilotage', lang)}")
        self.txt_search.setPlaceholderText(tr("search.placeholder", lang))
        self.btn_fast.setText(tr("btn.fast", lang))
        self.btn_new.setText(tr("btn.new", lang))
        self.btn_config.setText(tr("btn.config", lang))
        self.btn_lang.setText(tr("btn.lang", lang))
        self.btn_wizard_statut.setText(tr("btn.wizard", lang))
        self.btn_voir_alertes.setText(tr("btn.voir_alertes", lang))
        self.btn_reset_filters.setToolTip(tr("filter.reset_tooltip", lang))
        self.btn_export.setText(tr("btn.export_excel", lang))
        self.chk_date_filter.setText(tr("filter.period", lang))
        self.btn_page_prev.setText(tr("page.prev", lang))
        self.btn_page_next.setText(tr("page.next", lang))
        self.btn_start_mobile_server.setText(tr("mobile.btn_start", lang))
        self.btn_copy_mobile_url.setText(tr("mobile.btn_copy", lang))

        self.cmb_agent_filter.blockSignals(True)
        if self.cmb_agent_filter.count() > 0:
            self.cmb_agent_filter.setItemText(0, tr("filter.all_techs", lang))
        self.cmb_agent_filter.blockSignals(False)

        self.cmb_mode_filter.blockSignals(True)
        if self.cmb_mode_filter.count() >= 3:
            self.cmb_mode_filter.setItemText(0, tr("filter.all_modes", lang))
            self.cmb_mode_filter.setItemText(1, tr("filter.mode_usine", lang))
            self.cmb_mode_filter.setItemText(2, tr("filter.mode_domicile", lang))
        self.cmb_mode_filter.blockSignals(False)

        self.cmb_garantie_filter.blockSignals(True)
        if self.cmb_garantie_filter.count() >= 3:
            self.cmb_garantie_filter.setItemText(0, tr("filter.all_garanties", lang))
            self.cmb_garantie_filter.setItemText(1, tr("filter.gar_sous", lang))
            self.cmb_garantie_filter.setItemText(2, tr("filter.gar_payant", lang))
        self.cmb_garantie_filter.blockSignals(False)

        self.cmb_page_size.blockSignals(True)
        for idx in range(self.cmb_page_size.count()):
            n = self.cmb_page_size.itemData(idx)
            if n is not None:
                self.cmb_page_size.setItemText(idx, tr("page.per_page", lang, n=n))
        self.cmb_page_size.blockSignals(False)

        self.table.setHorizontalHeaderLabels(
            [
                tr("col.dossier", lang),
                tr("col.bc", lang),
                tr("col.date", lang),
                tr("col.client", lang),
                tr("col.tel", lang),
                tr("col.tech", lang),
                tr("col.mode", lang),
                tr("col.garantie", lang),
                tr("col.statut", lang),
                tr("col.priorite", lang),
            ]
        )
        self.cmb_statut_filter.blockSignals(True)
        self.cmb_statut_filter.setItemText(0, tr("filter.all_status", lang))
        for idx in range(1, self.cmb_statut_filter.count()):
            st = self.cmb_statut_filter.itemData(idx)
            if st is not None:
                st_val = st.value if isinstance(st, StatutDossier) else str(st)
                self.cmb_statut_filter.setItemText(idx, tr_statut(st_val, lang))
        self.cmb_statut_filter.blockSignals(False)

        if self._total_dossiers_filtres == 0:
            self.lbl_pagination.setText(tr("page.zero", lang))
        if hasattr(self, "lbl_app_version"):
            from app_updater import get_current_app_version

            if lang == "ar":
                mode_lbl = "عميل بعيد" if self.db.is_turso else "خادم محلي"
            else:
                mode_lbl = "Client Distant" if self.db.is_turso else "Serveur Local"
            self.lbl_app_version.setText(f"v{get_current_app_version()} · {mode_lbl}")
        if getattr(self, "_rows_cache", None):
            self._populate_table(self._rows_cache)
        if getattr(self, "_last_mobile_probe", None) is not None:
            self._on_mobile_status_done(self._last_mobile_probe)
        for tab_widget in (self.planning_tab, self.dashboard_tab, self.pilotage_tab):
            translate_widget_tree(tab_widget, lang)

    # -------------------------------------------------------------------------
    # OPÉRATIONS ASYNCHRONES (Hard Constraint #4)
    # -------------------------------------------------------------------------

    def _render_entete_label(self, lignes: List[str], nom_societe: Optional[str] = None) -> None:
        nom = nom_societe or self.db.get_nom_societe_polysoft("")
        if nom:
            self.setWindowTitle(f"{nom} — Module SAV ({self.user.nom_complet} · {self.user.role.value})")
        if lignes or nom:
            prefix = f"<b>{nom}</b> — " if nom else ""
            self.lbl_entete_polysoft.setText(prefix + " | ".join(lignes[:3]))
            self.lbl_entete_polysoft.setVisible(True)

    def _check_erp_health_async(self) -> None:
        if not self.erp:
            self.lbl_degraded.setVisible(True)
            return

        def _health_and_sync() -> Dict[str, Any]:
            assert self.erp is not None
            res = self.erp.check_health()
            if res.get("status") == "ONLINE":
                try:
                    info = self.erp.get_info_dossier()
                    if info:
                        self.db.sauvegarder_info_dossier_polysoft(info)
                        res["nom_societe"] = info.get("nom_societe")
                except Exception:
                    pass
                try:
                    entetes = self.erp.lister_entetes_magasins()
                    if entetes:
                        self.db.sauvegarder_entetes_polysoft(entetes)
                        res["entete_lignes"] = self.db.get_entete_polysoft()
                except Exception:
                    pass
            return res

        worker = AsyncWorker(_health_and_sync)
        worker.signals.finished.connect(self._on_erp_health_done)
        worker.signals.error.connect(lambda _: self.lbl_degraded.setVisible(True))
        self.pool.start(worker)

    def _on_erp_health_done(self, res: Dict[str, Any]) -> None:
        self.lbl_degraded.setVisible(res.get("status") != "ONLINE")
        if res.get("entete_lignes") or res.get("nom_societe"):
            self._render_entete_label(res.get("entete_lignes") or self.db.get_entete_polysoft(), res.get("nom_societe"))

    def _resolve_server_launch_cmd(self) -> tuple[List[str], Path]:
        """Résout la commande de lancement du serveur mobile (mode compilé Nuitka ou Python)."""
        is_compiled = "__compiled__" in globals() or bool(getattr(sys, "frozen", False))
        if is_compiled:
            exe_dir = Path(sys.executable).resolve().parent
            candidates = [
                (exe_dir / "SAV_Serveur_Mobile.exe", exe_dir),
                (exe_dir / "SAV_Serveur.exe", exe_dir),
                # Velopack (%LOCALAPPDATA%\...) -> workdir (C:\Program Files\MeublesCinqEtoiles\SAV)
                (Path.cwd() / "mobile" / "mobile_api.dist" / "SAV_Serveur_Mobile.exe", Path.cwd()),
                # Nuitka standalone : <app>\desktop\sav_main.dist\SAV_Desktop.exe -> <app>\mobile\mobile_api.dist\
                (exe_dir.parent.parent / "mobile" / "mobile_api.dist" / "SAV_Serveur_Mobile.exe", exe_dir.parent.parent),
                # Nuitka onefile : <app>\desktop\SAV_Desktop.exe -> <app>\mobile\
                (exe_dir.parent / "mobile" / "SAV_Serveur_Mobile.exe", exe_dir.parent),
            ]
            for exe_srv, app_root in candidates:
                if exe_srv.exists():
                    return [str(exe_srv)], app_root
            return [], exe_dir
        base_dir = Path(__file__).resolve().parent
        script_srv = base_dir / "mobile_api.py"
        return [sys.executable, str(script_srv)], base_dir

    def start_mobile_server_detached(self) -> bool:
        """
        Démarre le serveur mobile (`mobile_api.py` / `SAV_Serveur_Mobile.exe`) en processus détaché
        (continue en arrière-plan même après fermeture de l'app Desktop pour les notifications Windows & PWA).
        """
        import os
        import subprocess

        if os.environ.get("SAV_DISABLE_AUTO_START_SERVER", "").strip() == "1":
            return False
        cmd, cwd = self._resolve_server_launch_cmd()
        if not cmd:
            return False
        flags = (
            getattr(subprocess, "CREATE_NO_WINDOW", 0)
            | getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        )
        try:
            subprocess.Popen(
                cmd,
                cwd=str(cwd),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
                creationflags=flags,
                close_fds=True,
            )
            logging.getLogger("sav.desktop").info("Serveur mobile lancé en arrière-plan : %s (cwd=%s)", cmd, cwd)
            return True
        except Exception:
            logging.getLogger("sav.desktop").exception("Échec du lancement détaché du serveur mobile : %s", cmd)
            return False

    def _start_mobile_server_clicked(self) -> None:
        self.btn_start_mobile_server.setEnabled(False)
        self.lbl_mobile_status.setText("🟡 Démarrage du Serveur Mobile...")
        self.lbl_mobile_status.setStyleSheet("padding: 2px 8px; font-weight: 600; color: #B45309;")
        started = self.start_mobile_server_detached()
        if started:
            QTimer.singleShot(2500, self._check_mobile_server_async)
        else:
            self.btn_start_mobile_server.setEnabled(True)
            self._check_mobile_server_async()

    def _check_mobile_server_async(self, auto_start: bool = False) -> None:
        def _probe() -> Dict[str, Any]:
            import re
            import subprocess
            import urllib.request

            from db_backend import load_db_config

            cfg = load_db_config()
            remote_url = (cfg.media_server_url or "").strip().rstrip("/")
            is_remote_client = (
                cfg.mode_poste == "CLIENT_DISTANT"
                and bool(remote_url)
                and "127.0.0.1" not in remote_url
                and "localhost" not in remote_url
            )
            if is_remote_client:
                online = False
                srv_ver = ""
                try:
                    import json

                    with urllib.request.urlopen(f"{remote_url}/api/health", timeout=3.0) as resp:
                        online = resp.status == 200
                        if online:
                            payload_h = json.loads(resp.read().decode("utf-8"))
                            srv_ver = str(payload_h.get("version") or "").strip().lstrip("v")
                except Exception:
                    online = False
                return {
                    "online": online,
                    "server_version": srv_ver,
                    "tailscale_url": remote_url,
                    "auto_start": False,
                    "is_remote_client": True,
                }

            online = False
            srv_ver = ""
            try:
                import json

                with urllib.request.urlopen("http://127.0.0.1:8000/api/health", timeout=1.5) as resp:
                    online = resp.status == 200
                    if online:
                        payload_h = json.loads(resp.read().decode("utf-8"))
                        srv_ver = str(payload_h.get("version") or "").strip().lstrip("v")
            except Exception:
                online = False

            ts_url = ""
            try:
                proc = subprocess.run(
                    ["tailscale", "serve", "status"],
                    capture_output=True,
                    text=True,
                    timeout=2.0,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                m = re.search(r"https://[^\s]+", proc.stdout or "")
                if m:
                    ts_url = m.group(0).rstrip("/")
            except Exception:
                pass
            return {
                "online": online,
                "server_version": srv_ver,
                "tailscale_url": ts_url,
                "auto_start": auto_start,
                "is_remote_client": False,
            }

        worker = AsyncWorker(_probe)
        worker.signals.finished.connect(self._on_mobile_status_done)
        self.pool.start(worker)

    def _on_mobile_status_done(self, res: Dict[str, Any]) -> None:
        self._last_mobile_probe = dict(res)
        lang = get_langue()
        online = bool(res.get("online"))
        ts_url = str(res.get("tailscale_url") or "")
        is_remote_client = bool(res.get("is_remote_client"))
        self._mobile_web_url = ts_url or "http://127.0.0.1:8000"
        if not is_remote_client and not online and res.get("auto_start") and not self._mobile_autostart_attempted:
            self._mobile_autostart_attempted = True
            if self.start_mobile_server_detached():
                self.lbl_mobile_status.setText(tr("mobile.auto_starting", lang))
                self.lbl_mobile_status.setStyleSheet("padding: 2px 8px; font-weight: 600; color: #B45309;")
                self.btn_start_mobile_server.setVisible(False)
                QTimer.singleShot(2500, self._check_mobile_server_async)
                return

        self.btn_start_mobile_server.setVisible((not online) and (not is_remote_client))
        self.btn_start_mobile_server.setEnabled(True)
        srv_ver = str(res.get("server_version") or "").strip().lstrip("v")
        from app_updater import get_current_app_version

        desk_ver = get_current_app_version()
        ver_mismatch = bool(online and srv_ver and srv_ver != desk_ver)
        if online and ts_url:
            base_txt = tr("mobile.ok_ts", lang, url=ts_url)
            self.lbl_mobile_status.setText(f"{base_txt} (v{srv_ver} ≠ v{desk_ver})" if ver_mismatch else base_txt)
            self.lbl_mobile_status.setStyleSheet(
                f"padding: 2px 8px; font-weight: 600; color: {'#B45309' if ver_mismatch else '#15803D'};"
            )
        elif online:
            base_txt = tr("mobile.ok_local", lang)
            self.lbl_mobile_status.setText(f"{base_txt} (v{srv_ver} ≠ v{desk_ver})" if ver_mismatch else base_txt)
            self.lbl_mobile_status.setStyleSheet(
                f"padding: 2px 8px; font-weight: 600; color: {'#B45309' if ver_mismatch else '#15803D'};"
            )
        else:
            self.lbl_mobile_status.setText(tr("mobile.stopped", lang))
            self.lbl_mobile_status.setStyleSheet("padding: 2px 8px; font-weight: 600; color: #DC2626;")

    def _copy_mobile_url(self) -> None:
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(self._mobile_web_url)
        sb = self.statusBar()
        if sb is not None:
            sb.showMessage(tr("mobile.copied", get_langue(), url=self._mobile_web_url), 4000)

    def _on_main_tab_changed(self, idx: int) -> None:
        w = self.main_tabs.widget(idx)
        if w is self.planning_tab:
            self.planning_tab.refresh_async()
        elif w is self.dashboard_tab:
            self.dashboard_tab.refresh_async()
        elif w is self.pilotage_tab:
            self.pilotage_tab.refresh_async()

    def _open_dossier_by_id(self, id_reclamation: int) -> None:
        rec = self.db.get_reclamation(id_reclamation)
        if rec is None:
            QMessageBox.warning(self, "Dossier", "Dossier SAV introuvable.")
            return
        self._open_transition_wizard_for_reclamation(rec)
        if self.main_tabs.currentWidget() is self.planning_tab:
            self.planning_tab.refresh_async()

    def _reload_agent_filter_combo(self) -> None:
        cur = self.cmb_agent_filter.currentData() if self.cmb_agent_filter.count() > 0 else None
        self.cmb_agent_filter.blockSignals(True)
        self.cmb_agent_filter.clear()
        self.cmb_agent_filter.addItem(tr("filter.all_techs", get_langue()), None)
        for ag in self.db.lister_agents():
            self.cmb_agent_filter.addItem(f"{ag.nom_complet} [{ag.profil_technicien}]", ag.id_agent)
        if self.user.role == RoleUtilisateur.TECHNICIEN and self.user.id_agent is not None:
            idx = self.cmb_agent_filter.findData(self.user.id_agent)
            if idx >= 0:
                self.cmb_agent_filter.setCurrentIndex(idx)
            self.cmb_agent_filter.setEnabled(False)
        elif cur is not None:
            idx = self.cmb_agent_filter.findData(cur)
            if idx >= 0:
                self.cmb_agent_filter.setCurrentIndex(idx)
        self.cmb_agent_filter.blockSignals(False)

    def _on_date_filter_toggled(self, checked: bool) -> None:
        self.dt_filter_debut.setEnabled(checked)
        self.dt_filter_fin.setEnabled(checked)
        self._on_filters_changed()

    def _on_filters_changed(self) -> None:
        self._page_courante = 1
        self._refresh_dossiers_async()

    def _reset_filters(self) -> None:
        self.txt_search.clear()
        self.cmb_statut_filter.setCurrentIndex(0)
        if self.cmb_agent_filter.isEnabled():
            self.cmb_agent_filter.setCurrentIndex(0)
        self.cmb_mode_filter.setCurrentIndex(0)
        self.cmb_garantie_filter.setCurrentIndex(0)
        self.chk_date_filter.setChecked(False)
        self._page_courante = 1
        self._refresh_dossiers_async()

    def _change_page(self, delta: int) -> None:
        page_size = int(self.cmb_page_size.currentData() or 100)
        total_pages = max(1, (self._total_dossiers_filtres + page_size - 1) // page_size)
        new_page = max(1, min(total_pages, self._page_courante + delta))
        if new_page != self._page_courante:
            self._page_courante = new_page
            self._refresh_dossiers_async()

    def _current_filter_kwargs(self) -> Dict[str, Any]:
        raw_statut = self.cmb_statut_filter.currentData()
        statut = StatutDossier(raw_statut) if raw_statut else None
        query = self.txt_search.text().strip() or None
        id_agent = (
            self.user.id_agent
            if self.user.role == RoleUtilisateur.TECHNICIEN
            else self.cmb_agent_filter.currentData()
        )
        raw_mode = self.cmb_mode_filter.currentData()
        mode = ModeIntervention(raw_mode) if raw_mode else None
        garantie = self.cmb_garantie_filter.currentData()
        d1 = d2 = None
        if self.chk_date_filter.isChecked():
            q1, q2 = self.dt_filter_debut.date(), self.dt_filter_fin.date()
            d1 = date(q1.year(), q1.month(), q1.day())
            d2 = date(q2.year(), q2.month(), q2.day())
        return {
            "statut": statut,
            "id_agent_affecte": id_agent,
            "recherche": query,
            "mode_intervention": mode,
            "garantie_filtre": garantie,
            "date_debut": d1,
            "date_fin": d2,
        }

    def _on_db_error(self, exc: Exception) -> None:
        if len(self._active_workers) > 20:
            self._active_workers.clear()
        msg = str(exc)
        low = msg.lower()
        if self.db.is_turso and any(
            k in low for k in ("turso", "timed out", "timeout", "502", "503", "504", "urlopen", "getaddrinfo", "connection")
        ):
            self.lbl_net_banner.setText(
                f"⚠ Serveur SAV distant temporairement injoignable — reconnexion automatique... ({msg[:110]})"
            )
            self.lbl_net_banner.setVisible(True)
            return
        QMessageBox.critical(self, "Erreur DB", msg)

    def _refresh_dossiers_async(self) -> None:
        flt = self._current_filter_kwargs()
        page_size = int(self.cmb_page_size.currentData() or 100)
        page = max(1, self._page_courante)

        def _fetch_page() -> Dict[str, Any]:
            offset = (page - 1) * page_size
            rows, total = self.db.lister_reclamations_paginees(limit=page_size, offset=offset, **flt)
            total_pages = max(1, (total + page_size - 1) // page_size)
            eff_page = min(page, total_pages)
            if eff_page != page and total > 0:
                rows, total = self.db.lister_reclamations_paginees(
                    limit=page_size, offset=(eff_page - 1) * page_size, **flt
                )
            return {"rows": rows, "total": total, "page": eff_page, "page_size": page_size, "total_pages": total_pages}

        worker = AsyncWorker(_fetch_page)
        self._active_workers.add(worker)
        worker.signals.finished.connect(self._on_dossiers_page_loaded)
        worker.signals.error.connect(self._on_db_error)
        self.pool.start(worker)

    def _on_dossiers_page_loaded(self, payload: Dict[str, Any]) -> None:
        if len(self._active_workers) > 20:
            self._active_workers.clear()
        if self.lbl_net_banner.isVisible():
            self.lbl_net_banner.setVisible(False)
        self._page_courante = int(payload["page"])
        self._total_dossiers_filtres = int(payload["total"])
        total_pages = int(payload["total_pages"])
        page_size = int(payload["page_size"])
        rows = payload["rows"]
        self._populate_table(rows)
        lang = get_langue()
        if self._total_dossiers_filtres == 0:
            self.lbl_pagination.setText(tr("page.zero", lang))
        else:
            start_idx = (self._page_courante - 1) * page_size + 1
            end_idx = start_idx + len(rows) - 1
            self.lbl_pagination.setText(
                tr(
                    "page.range",
                    lang,
                    start=start_idx,
                    end=end_idx,
                    total=self._total_dossiers_filtres,
                    page=self._page_courante,
                    pages=total_pages,
                )
            )
        self.btn_page_prev.setEnabled(self._page_courante > 1)
        self.btn_page_next.setEnabled(self._page_courante < total_pages)

    def _export_dossiers_async(self) -> None:
        fname, _ = QFileDialog.getSaveFileName(
            self,
            "Exporter les dossiers SAV filtrés",
            f"Dossiers_SAV_{date.today().isoformat()}.xlsx",
            "Excel (*.xlsx);;CSV Excel (*.csv)",
        )
        if not fname:
            return
        flt = self._current_filter_kwargs()
        out_path = Path(fname)

        def _do_export() -> Path:
            rows = self.db.lister_reclamations(limit=100000, offset=0, **flt)
            headers = [
                "N° Dossier", "N° BC", "Date création", "Client", "Téléphone",
                "Adresse", "Tech. Domicile", "Tech. Atelier", "Mode", "Garantie",
                "Fournisseurs", "Statut", "Priorité",
            ]
            data_rows = [
                [
                    r["numero_dossier"],
                    r.get("numero_bc_erp") or "",
                    str(r["date_creation"])[:16],
                    r["nom_raison_sociale"],
                    r.get("telephone") or "",
                    r.get("adresse_intervention") or "",
                    r.get("nom_agent") or "",
                    r.get("nom_agent_atelier") or "",
                    r["mode_intervention"],
                    "Payant" if r.get("est_payant") else "Sous garantie",
                    r.get("fournisseurs") or "",
                    r["statut_global"],
                    r["priorite"],
                ]
                for r in rows
            ]
            dest = out_path
            if dest.suffix.lower() == ".xlsx":
                try:
                    import openpyxl  # type: ignore
                    from openpyxl.styles import Font, PatternFill  # type: ignore
                    from openpyxl.utils import get_column_letter  # type: ignore

                    wb = openpyxl.Workbook()
                    ws = wb.active
                    if ws is None:
                        ws = wb.create_sheet("Dossiers_SAV")
                    ws.title = "Dossiers_SAV"
                    ws.append(headers)
                    fill = PatternFill("solid", fgColor="1E3A5F")
                    font = Font(bold=True, color="FFFFFF")
                    for c_idx in range(1, len(headers) + 1):
                        ws.cell(1, c_idx).fill = fill
                        ws.cell(1, c_idx).font = font
                    for dr in data_rows:
                        ws.append(dr)
                    for col_idx, col in enumerate(ws.columns, start=1):
                        w = max(len(str(c.value or "")) for c in col)
                        ws.column_dimensions[get_column_letter(col_idx)].width = min(w + 4, 42)
                    wb.save(dest)
                    return dest
                except ImportError:
                    dest = dest.with_suffix(".csv")
            with dest.open("w", encoding="utf-8-sig", newline="") as fp:
                w = csv.writer(fp, delimiter=";")
                w.writerow(headers)
                for dr in data_rows:
                    w.writerow(dr)
            return dest

        worker = AsyncWorker(_do_export)
        self._active_workers.add(worker)
        worker.signals.finished.connect(self._on_export_finished)
        worker.signals.error.connect(self._on_db_error)
        self.pool.start(worker)

    def _on_export_finished(self, saved_path: Path) -> None:
        if len(self._active_workers) > 20:
            self._active_workers.clear()
        QMessageBox.information(self, "Export réussi", f"Export enregistré avec succès :\n{saved_path}")

    def _refresh_alertes_async(self) -> None:
        worker = AsyncWorker(self.db.detecter_alertes)
        self._active_workers.add(worker)
        worker.signals.finished.connect(self._on_alertes_loaded)
        self.pool.start(worker)

    def _notify_screen_alert(self, title: str, message: str, *, is_critical: bool = False, timeout_ms: int = 8000) -> bool:
        from ui.tray_alert_agent import AlertToastBanner
        from windows_notifications import send_windows_notification

        send_windows_notification(title, message, is_critical=is_critical, timeout_ms=timeout_ms)
        if self._desktop_toast is None:
            self._desktop_toast = AlertToastBanner(on_click=self._open_alertes_dialog)
        self._desktop_toast.show_alert(title, message, is_critical=is_critical, timeout_ms=max(10000, timeout_ms))
        return True

    def _on_alertes_loaded(self, alertes: List[Dict[str, Any]], *, notify_screen: bool = True) -> None:
        self._alertes_cache = alertes
        self._alertes_by_id = {int(a["id_reclamation"]): a for a in alertes}
        lang = get_langue()
        n_al = len(alertes)
        self.btn_alertes_badge.setText(f"🔔 التنبيهات ({n_al})" if lang == "ar" else f"🔔 Alertes ({n_al})")
        if n_al > 0:
            self.btn_alertes_badge.setStyleSheet(
                "background-color: #FEE2E2; color: #991B1B; border: 1px solid #EF4444; font-weight: 700;"
            )
        else:
            self.btn_alertes_badge.setStyleSheet("")
        if not alertes:
            self.alert_bar_widget.setVisible(False)
        else:
            n_br = sum(1 for a in alertes if a["type_alerte"] == "BR_NON_EFFECTUE")
            n_rep = sum(1 for a in alertes if a["type_alerte"] == "RETARD_REPARATION")
            n_liv = sum(1 for a in alertes if a["type_alerte"] == "RETARD_LIVRAISON")
            n_vis = sum(1 for a in alertes if a["type_alerte"] == "VISITE_DEPASSEE")
            n_dev = sum(1 for a in alertes if a["type_alerte"] == "DEVIS_EN_ATTENTE")
            parts = []
            if lang == "ar":
                if n_br:
                    parts.append(f"{n_br} رفع/إرجاع متأخر")
                if n_vis:
                    parts.append(f"{n_vis} زيارة متجاوزة")
                if n_dev:
                    parts.append(f"{n_dev} عرض بانتظار الموافقة")
                if n_rep:
                    parts.append(f"{n_rep} تأخر إصلاح")
                if n_liv:
                    parts.append(f"{n_liv} تأخر تسليم")
                self.lbl_alertes.setText(f"🚨 {len(alertes)} تنبيه(ات) صيانة : " + "  ·  ".join(parts))
            else:
                if n_br:
                    parts.append(f"{n_br} enlèvement/BR en retard")
                if n_vis:
                    parts.append(f"{n_vis} visite(s) dépassée(s)")
                if n_dev:
                    parts.append(f"{n_dev} devis en attente")
                if n_rep:
                    parts.append(f"{n_rep} retard(s) réparation")
                if n_liv:
                    parts.append(f"{n_liv} retard(s) livraison")
                self.lbl_alertes.setText(f"🚨 {len(alertes)} alerte(s) SAV : " + "  ·  ".join(parts))
            self.alert_bar_widget.setVisible(True)
            if notify_screen:
                from windows_notifications import ServerAlertNotifier, is_alert_agent_running

                if not is_alert_agent_running():
                    if self._desktop_notifier is None:
                        self._desktop_notifier = ServerAlertNotifier(
                            self.db,
                            notify_fn=self._notify_screen_alert,
                            cooldown_minutes=60,
                        )
                    self._desktop_notifier.check_once()
        if self._rows_cache:
            self._populate_table(self._rows_cache)

    def _open_alertes_dialog(self) -> None:
        from ui.tray_alert_agent import TrayAlertPopupDialog

        dlg = TrayAlertPopupDialog(
            lambda: self.db,
            on_open_main_app=self.activateWindow,
            parent=self,
            initial_user=self.user,
            on_changed=lambda: (self._refresh_dossiers_async(), self._refresh_alertes_async()),
            embedded_in_desktop=True,
        )
        dlg.set_alertes(self._alertes_cache)
        dlg.exec()
        self._refresh_dossiers_async()
        self._refresh_alertes_async()

    _STATUT_ROW_COLORS_LIGHT: Dict[str, Tuple[str, str]] = {
        StatutDossier.OUVERT.value: ("#F0F9FF", "#0C4A6E"),
        StatutDossier.PRISE_EN_CHARGE.value: ("#E0F2FE", "#075985"),
        StatutDossier.RDV_VISITE_PLANIFIE.value: ("#EEF2FF", "#312E81"),
        StatutDossier.VISITE_EFFECTUEE.value: ("#E0E7FF", "#3730A3"),
        StatutDossier.ENLEVEMENT_PLANIFIE.value: ("#F5F3FF", "#5B21B6"),
        StatutDossier.BON_RETOUR_EMIS.value: ("#EDE9FE", "#4C1D95"),
        StatutDossier.RECU_USINE.value: ("#FAF5FF", "#6B21A8"),
        StatutDossier.EN_DIAGNOSTIC.value: ("#ECFEFF", "#155E75"),
        StatutDossier.ATTENTE_ACCORD_DEVIS.value: ("#FFFBEB", "#92400E"),
        StatutDossier.EN_REPARATION.value: ("#FFF7ED", "#9A3412"),
        StatutDossier.ATTENTE_PIECES.value: ("#FEFCE8", "#854D0E"),
        StatutDossier.REPARE.value: ("#F0FDFA", "#115E59"),
        StatutDossier.RDV_LIVRAISON_PLANIFIE.value: ("#ECFDF5", "#065F46"),
        StatutDossier.RESTITUTION_SANS_REPARATION.value: ("#FFF1F2", "#9F1239"),
        StatutDossier.IRREPARABLE.value: ("#FEF2F2", "#991B1B"),
        StatutDossier.CLOTURE_LIVRE.value: ("#DCFCE7", "#166534"),
        StatutDossier.ANNULE.value: ("#F1F5F9", "#64748B"),
    }

    _STATUT_ROW_COLORS_DARK: Dict[str, Tuple[str, str]] = {
        StatutDossier.OUVERT.value: ("#0C2D48", "#BAE6FD"),
        StatutDossier.PRISE_EN_CHARGE.value: ("#0A3656", "#7DD3FC"),
        StatutDossier.RDV_VISITE_PLANIFIE.value: ("#1E1B4B", "#C7D2FE"),
        StatutDossier.VISITE_EFFECTUEE.value: ("#272262", "#A5B4FC"),
        StatutDossier.ENLEVEMENT_PLANIFIE.value: ("#2E1065", "#DDD6FE"),
        StatutDossier.BON_RETOUR_EMIS.value: ("#3B0764", "#E9D5FF"),
        StatutDossier.RECU_USINE.value: ("#4A1D6B", "#F3E8FF"),
        StatutDossier.EN_DIAGNOSTIC.value: ("#083344", "#A5F3FC"),
        StatutDossier.ATTENTE_ACCORD_DEVIS.value: ("#451A03", "#FDE68A"),
        StatutDossier.EN_REPARATION.value: ("#431407", "#FED7AA"),
        StatutDossier.ATTENTE_PIECES.value: ("#422006", "#FEF08A"),
        StatutDossier.REPARE.value: ("#042F2E", "#99F6E4"),
        StatutDossier.RDV_LIVRAISON_PLANIFIE.value: ("#064E3B", "#A7F3D0"),
        StatutDossier.RESTITUTION_SANS_REPARATION.value: ("#4C0519", "#FECDD3"),
        StatutDossier.IRREPARABLE.value: ("#450A0A", "#FCA5A5"),
        StatutDossier.CLOTURE_LIVRE.value: ("#052E16", "#86EFAC"),
        StatutDossier.ANNULE.value: ("#1E293B", "#94A3B8"),
    }

    def _row_colors_for_statut(self, statut_val: str) -> Optional[Tuple[QColor, QColor]]:
        palette = self._STATUT_ROW_COLORS_DARK if self.dark_mode else self._STATUT_ROW_COLORS_LIGHT
        pair = palette.get(statut_val)
        if not pair:
            return None
        return QColor(pair[0]), QColor(pair[1])

    def _populate_table(self, rows: List[Dict[str, Any]]) -> None:
        self._rows_cache = rows
        self.table.setRowCount(len(rows))
        lang = get_langue()
        bold_font = QFont()
        bold_font.setBold(True)
        dom_pfx = tr("cell.dom_prefix", lang)
        us_pfx = tr("cell.usine_prefix", lang)
        unassigned = tr("cell.unassigned", lang)
        for i, r in enumerate(rows):
            alerte = self._alertes_by_id.get(int(r["id_reclamation"]))
            tech_dom = r.get("nom_agent")
            tech_us = r.get("nom_agent_atelier")
            if tech_dom and tech_us:
                tech_label = f"{dom_pfx}: {tech_dom} | {us_pfx}: {tech_us}"
            elif tech_us:
                tech_label = f"{us_pfx}: {tech_us}"
            else:
                tech_label = tech_dom or unassigned
            gar_label = tr("cell.payant", lang) if r.get("est_payant") else tr("cell.garantie", lang)
            statut_val = str(r["statut_global"])
            vals = [
                r["numero_dossier"],
                r.get("numero_bc_erp") or "-",
                str(r["date_creation"])[:16],
                r["nom_raison_sociale"],
                r["telephone"],
                tech_label,
                tr_mode(str(r["mode_intervention"]), lang),
                gar_label,
                tr_statut(statut_val, lang),
                tr_priorite(str(r["priorite"]), lang),
            ]
            st_colors = self._row_colors_for_statut(statut_val)
            for j, v in enumerate(vals):
                item = QTableWidgetItem(str(v))
                if j == 0:
                    item.setData(Qt.ItemDataRole.UserRole, r)
                if j == 8:
                    item.setFont(bold_font)
                if alerte:
                    if self.dark_mode:
                        bg = QColor("#450A0A") if alerte["gravite"] == "CRITIQUE" else QColor("#451A03")
                        fg = QColor("#FCA5A5") if alerte["gravite"] == "CRITIQUE" else QColor("#FDE68A")
                    else:
                        bg = QColor("#FEE2E2") if alerte["gravite"] == "CRITIQUE" else QColor("#FEF3C7")
                        fg = QColor("#991B1B") if alerte["gravite"] == "CRITIQUE" else QColor("#92400E")
                    item.setBackground(bg)
                    item.setForeground(fg)
                    item.setToolTip(alerte["message"])
                elif st_colors is not None:
                    item.setBackground(st_colors[0])
                    item.setForeground(st_colors[1])
                self.table.setItem(i, j, item)

    def _current_selected_row(self) -> Optional[Dict[str, Any]]:
        row_idx = self.table.currentRow()
        if row_idx < 0 or row_idx >= len(self._rows_cache):
            return None
        return self._rows_cache[row_idx]

    def _on_search_return_pressed(self) -> None:
        """Si l'utilisateur scanne un QR Code SAV-YYYY-NNNN (douchette USB), ouvre directement le dossier."""
        q = self.txt_search.text().strip()
        if q.upper().startswith("SAV-"):
            rec = self.db.get_reclamation_by_numero(q)
            if rec is not None:
                self._refresh_dossiers_async()
                self._open_transition_wizard_for_reclamation(rec)
                return
        self._refresh_dossiers_async()

    def _open_transition_wizard(self) -> None:
        row = self._current_selected_row()
        if not row:
            QMessageBox.information(self, "Sélection", "Sélectionnez un dossier SAV pour changer son statut.")
            return
        rec = self.db.get_reclamation(row["id_reclamation"])
        if not rec:
            return
        self._open_transition_wizard_for_reclamation(rec)

    def _open_transition_wizard_for_reclamation(self, rec: Any) -> None:
        wiz = WizardTransitionStatut(
            self.db, rec, self.user.login, self.user.role, parent=self, user=self.user
        )
        if wiz.exec() == QDialog.DialogCode.Accepted:
            self._refresh_dossiers_async()
            self._refresh_alertes_async()
            if wiz.demander_nouveau_sav_bc:
                dlg = WizardReclamationDialog(
                    self.db, self.erp, self.user.login, self.user.role, parent=self, user=self.user
                )
                if rec.numero_bc_erp:
                    dlg.txt_erp_search.setText(rec.numero_bc_erp)
                    dlg._search_erp_bc()
                elif rec.client.nom_raison_sociale:
                    dlg.txt_cli_nom.setText(rec.client.nom_raison_sociale)
                    dlg.txt_cli_tel.setText(rec.client.telephone)
                    dlg.txt_cli_adr.setText(rec.client.adresse)
                if dlg.exec() == QDialog.DialogCode.Accepted:
                    self._handle_creation_dialog_outputs(dlg)
                return
            self._handle_creation_dialog_outputs(wiz)

    def _open_configuration(self) -> None:
        dlg = DialogConfigurationSAV(
            self.db,
            dark_mode=self.dark_mode,
            on_theme_changed=self._apply_theme,
            parent=self,
        )
        dlg.exec()
        self.db.invalider_cache_referentiels()
        if dlg.new_gateway is not None:
            self.erp = dlg.new_gateway
            self._check_erp_health_async()
        elif dlg.restored:
            try:
                if Path("erp_config.json").is_file():
                    from ui.dialog_polysoft import repair_erp_config_if_legacy

                    repair_erp_config_if_legacy(Path("erp_config.json"))
                    self.erp = PolysoftERPGateway("erp_config.json")
                    self._check_erp_health_async()
            except Exception as exc:
                logging.getLogger("sav.desktop").warning(
                    "Rechargement Polysoft après restauration échoué : %s", exc
                )
        interval_min = int(self.db.get_config_alertes().get("intervalle_min", 5))
        self._alert_timer.setInterval(interval_min * 60 * 1000)
        self._reload_agent_filter_combo()
        self.planning_tab._reload_filter_combos()
        self.planning_tab._reload_camion_combo()
        self._refresh_alertes_async()
        self._refresh_dossiers_async()

    def _handle_creation_dialog_outputs(self, dlg: Any) -> None:
        """Ouvre automatiquement les PDF générés et/ou le Devis après Saisie Rapide ou Assistant Réclamation."""
        self._refresh_dossiers_async()
        self._refresh_alertes_async()
        if getattr(dlg, "pdf_pc_genere", None):
            DialogApercuImpressionPDF(
                dlg.pdf_pc_genere,
                titre="Accusé de Prise en Charge SAV (PC-SAV-)",
                parent=self,
            ).exec()
        if getattr(dlg, "pdf_visite_genere", None):
            DialogApercuImpressionPDF(
                dlg.pdf_visite_genere,
                titre="Fiche de Visite à Domicile SAV",
                parent=self,
            ).exec()
        if getattr(dlg, "pdf_be_genere", None):
            DialogApercuImpressionPDF(
                dlg.pdf_be_genere,
                titre="Bon d'Enlèvement SAV (BE-)",
                parent=self,
            ).exec()
        if getattr(dlg, "pdf_br_genere", None):
            DialogApercuImpressionPDF(
                dlg.pdf_br_genere,
                titre="Bon de Retour pour Réparation",
                parent=self,
            ).exec()
        if getattr(dlg, "pdf_bl_genere", None):
            DialogApercuImpressionPDF(
                dlg.pdf_bl_genere,
                titre="Bon de Livraison de Réparation (BL-SAV-)",
                parent=self,
            ).exec()
        if getattr(dlg, "ouvrir_devis", False) and getattr(dlg, "reclamation_creee", None) is not None:
            if utilisateur_a_permission(self.user, "document:devis"):
                DialogDevisReglements(
                    self.db,
                    dlg.reclamation_creee,
                    self.user.login,
                    parent=self,
                ).exec()
                self._refresh_dossiers_async()
                self._refresh_alertes_async()
            else:
                QMessageBox.information(
                    self,
                    "Devis requis",
                    f"Le dossier {dlg.reclamation_creee.numero_dossier} est prêt pour l'établissement du devis "
                    "(accès réservé aux profils Caisse / Responsable SAV).",
                )

    def _open_saisie_rapide(self) -> None:
        dlg = DialogSaisieRapide(self.db, self.erp, self.user.login, self.user.role, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._handle_creation_dialog_outputs(dlg)

    def _open_new_reclamation(self) -> None:
        dlg = WizardReclamationDialog(
            self.db, self.erp, self.user.login, self.user.role, parent=self, user=self.user
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._handle_creation_dialog_outputs(dlg)


    def _restore_window_prefs(self) -> None:
        try:
            st = QSettings("MeublesCinqEtoiles", "ModuleSAV")
            geom = st.value("main_window/geometry")
            if geom is not None:
                self.restoreGeometry(geom)
        except Exception:
            pass

    def closeEvent(self, event: Any) -> None:
        try:
            st = QSettings("MeublesCinqEtoiles", "ModuleSAV")
            st.setValue("main_window/geometry", self.saveGeometry())
        except Exception:
            pass
        try:
            from windows_notifications import clear_active_desktop_session

            clear_active_desktop_session()
        except Exception:
            pass
        super().closeEvent(event)

    def _focus_search(self) -> None:
        self.main_tabs.setCurrentIndex(0)
        self.txt_search.setFocus()
        self.txt_search.selectAll()

    def _force_refresh_all(self) -> None:
        self.db.invalider_cache_referentiels()
        self._reload_agent_filter_combo()
        self._refresh_dossiers_async()
        self._refresh_alertes_async()

    def _on_auto_refresh_tick(self) -> None:
        if not self.isVisible() or not self.isActiveWindow():
            return
        if QApplication.activeModalWidget() is not None:
            return
        if self.main_tabs.currentIndex() == 0:
            self._refresh_dossiers_async()

    def _check_updates_async(self) -> None:
        def _probe() -> Dict[str, Any]:
            from app_updater import check_for_updates_sync

            return check_for_updates_sync()

        worker = AsyncWorker(_probe)
        self._active_workers.add(worker)
        worker.signals.finished.connect(self._on_updates_checked)
        self.pool.start(worker)

    def _on_updates_checked(self, res: Dict[str, Any]) -> None:
        if res.get("available") and res.get("manager") and res.get("update_info"):
            self._pending_update = res
            self.lbl_update_msg.setText(f"⬆️ {res.get('message') or 'Nouvelle mise à jour disponible.'}")
            self.update_bar_widget.setVisible(True)

    def _install_pending_update(self) -> None:
        if not self._pending_update:
            return
        from app_updater import download_and_apply_update, get_update_source_url

        self.btn_install_update.setEnabled(False)
        self.btn_install_update.setText("Téléchargement...")
        try:
            download_and_apply_update(
                self._pending_update["manager"],
                self._pending_update["update_info"],
                source_url=get_update_source_url(),
            )
        except Exception as exc:
            self.btn_install_update.setEnabled(True)
            self.btn_install_update.setText("⬆ Installer & redémarrer")
            QMessageBox.critical(self, "Erreur mise à jour", str(exc))

    def _on_table_context_menu(self, pos: Any) -> None:
        idx = self.table.indexAt(pos)
        if not idx.isValid():
            return
        row_i = idx.row()
        if row_i < 0 or row_i >= len(self._rows_cache):
            return
        self.table.selectRow(row_i)
        row_data = self._rows_cache[row_i]
        rec_id = int(row_data["id_reclamation"])
        num_dossier = str(row_data.get("numero_dossier") or "")
        tel = str(row_data.get("telephone") or "").strip()
        statut_val = str(row_data.get("statut_global") or "")

        from ui.tray_alert_agent import execute_quick_alert_action, generer_pdf_dossier_rapide, get_quick_action_spec
        from ui.dialog_pdf_preview import DialogApercuImpressionPDF

        menu = QMenu(self)
        act_wiz = menu.addAction("➡ Ouvrir le Wizard du dossier")
        spec = get_quick_action_spec(statut_val)
        act_quick = menu.addAction(spec.label) if spec.kind == "transition" else None
        act_pdf = menu.addAction("🖨 Aperçu / Imprimer PDF du dossier")
        menu.addSeparator()
        act_copy_num = menu.addAction(f"📋 Copier N° {num_dossier}")
        act_copy_tel = menu.addAction(f"📞 Copier Tél ({tel})") if tel else None

        chosen = menu.exec(self.table.viewport().mapToGlobal(pos))
        if chosen is None:
            return
        if chosen == act_wiz:
            self._open_transition_wizard()
        elif act_quick is not None and chosen == act_quick:
            try:
                res = execute_quick_alert_action(self.db, rec_id, self.user, generate_pdf=False)
                sb = self.statusBar()
                if sb is not None:
                    sb.showMessage(f"✅ {res['message']}", 4000)
                self._refresh_dossiers_async()
                self._refresh_alertes_async()
            except Exception as exc:
                QMessageBox.warning(self, "Action rapide", str(exc))
        elif chosen == act_pdf:
            try:
                rec = self.db.get_reclamation(rec_id)
                if rec is not None:
                    pdf_p, title = generer_pdf_dossier_rapide(
                        self.db, rec, utilisateur=self.user.login, doc_kind=spec.doc_kind
                    )
                    DialogApercuImpressionPDF(pdf_p, titre=title, parent=self).exec()
            except Exception as exc:
                QMessageBox.critical(self, "Erreur impression PDF", str(exc))
        elif chosen == act_copy_num:
            cb = QApplication.clipboard()
            if cb is not None:
                cb.setText(num_dossier)
        elif act_copy_tel is not None and chosen == act_copy_tel:
            cb = QApplication.clipboard()
            if cb is not None:
                cb.setText(tel)


def _velopack_workdir_marker() -> Optional[Path]:
    """Chemin persistant (hors dossier `current/` écrasé par Velopack) mémorisant le dossier de données."""
    local_app = os.environ.get("LOCALAPPDATA", "").strip()
    if not local_app:
        return None
    return Path(local_app) / "MeublesCinqEtoiles.SAV" / "workdir.txt"


def _apply_cli_workdir(argv: List[str]) -> None:
    """
    Applique `--workdir <dossier>` si fourni et le mémorise dans `%LOCALAPPDATA%\\MeublesCinqEtoiles.SAV\\workdir.txt`.
    Si l'app est relancée sans `--workdir` (ex. redémarrage automatique après mise à jour Velopack),
    restaure automatiquement le dossier de travail mémorisé pour ne jamais perdre `data/`, `erp_config.json` ni `db_config.json`.
    """
    explicit: Optional[Path] = None
    for idx, arg in enumerate(argv):
        if arg == "--workdir" and idx + 1 < len(argv):
            explicit = Path(argv[idx + 1]).expanduser()
            break
        if arg.startswith("--workdir="):
            explicit = Path(arg.split("=", 1)[1]).expanduser()
            break

    marker = _velopack_workdir_marker()
    if explicit is not None and explicit.is_dir():
        resolved = explicit.resolve()
        os.chdir(resolved)
        if marker is not None:
            try:
                marker.parent.mkdir(parents=True, exist_ok=True)
                marker.write_text(str(resolved), encoding="utf-8")
            except Exception:
                pass
        return

    # Aucun --workdir explicite : si l'exécutable tourne dans un dossier Velopack (`...\current\`),
    # restaurer automatiquement le workdir mémorisé (ou le dossier d'installation Inno Setup par défaut).
    exe_path = Path(sys.executable).resolve()
    in_velopack = (exe_path.parent.parent / "Update.exe").is_file() or (
        exe_path.parent.name.lower() == "current" and "meublescinqetoiles.sav" in str(exe_path).lower()
    )
    if not in_velopack:
        return

    if marker is not None and marker.is_file():
        try:
            saved = Path(marker.read_text(encoding="utf-8").strip())
            if saved.is_dir():
                os.chdir(saved)
                return
        except Exception:
            pass

    for default_dir in (
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "MeublesCinqEtoiles" / "SAV",
        Path(r"C:\SAV"),
    ):
        if (default_dir / "data").is_dir() or (default_dir / "db_config.json").is_file():
            os.chdir(default_dir)
            return


def main() -> int:
    # Bootstrap Velopack (doit s'exécuter avant QApplication pour gérer install/update/uninstall)
    from app_updater import init_velopack_bootstrap

    init_velopack_bootstrap()
    _apply_cli_workdir(sys.argv[1:])

    # Mode agent d'alertes pour postes réseau (icône System Tray interactive avec actions rapides & impression)
    if "--agent-alertes" in sys.argv[1:]:
        setup_logging("sav_alert_agent")
        if "--headless" in sys.argv[1:]:
            from windows_notifications import run_client_alert_agent

            return run_client_alert_agent()
        from ui.tray_alert_agent import run_tray_alert_agent

        return run_tray_alert_agent()

    log_path = setup_logging("sav_desktop")
    logger = logging.getLogger("sav.desktop")
    logger.info("Démarrage SAV Desktop (log=%s)", log_path)

    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
                "MeublesCinqEtoiles.ModuleSAV.Desktop"
            )
        except Exception:
            pass

    app = QApplication(sys.argv)
    for _ico_cand in (
        Path(__file__).resolve().parent / "assets" / "sav_icon.ico",
        Path("assets/sav_icon.ico"),
    ):
        if _ico_cand.is_file():
            app.setWindowIcon(QIcon(str(_ico_cand)))
            break
    dark = detect_windows_dark_mode()
    app.setStyleSheet(get_stylesheet(dark))

    try:
        db = SAVDatabase.from_config()
    except Exception as exc:
        logger.exception("Impossible de se connecter à la base SAV au démarrage.")
        QMessageBox.critical(
            None,
            "Serveur SAV inaccessible",
            f"Impossible de joindre la base SAV configurée :\n{exc}\n\n"
            "Vérifiez que Tailscale est connecté et que le service SAV_Serveur_Mobile_MCE "
            "tourne sur le PC Serveur, puis relancez l'application.",
        )
        return 1
    set_langue(db.get_langue_interface())
    install_auto_translator(app)
    # Sauvegarde quotidienne automatique à chaud (WAL-safe) dans data/backups/ (SQLite local uniquement)
    if not db.is_turso:
        try:
            db.sauvegarder_base_sqlite()
        except Exception:
            logger.warning("Échec de la sauvegarde SQLite automatique au démarrage.", exc_info=True)
    # Crée un compte admin initial uniquement si la base ne contient aucun utilisateur
    if db.compter_utilisateurs() == 0:
        db.creer_utilisateur(
            SAVUtilisateur(login="admin", nom_complet="Administrateur SAV", role=RoleUtilisateur.ADMIN),
            "admin1234",
            doit_changer_mdp=True,
        )

    erp: Optional[PolysoftERPGateway] = None
    try:
        from ui.dialog_polysoft import repair_erp_config_if_legacy

        if repair_erp_config_if_legacy(Path("erp_config.json")):
            logger.info("erp_config.json migré automatiquement vers le schéma Polysoft à jour.")
        erp = PolysoftERPGateway("erp_config.json")
        logger.info("Passerelle Polysoft chargée depuis erp_config.json.")
    except ERPConfigError as exc:
        logger.warning("Polysoft non configuré ou indisponible (%s) — mode autonome.", exc)
        erp = None

    login = LoginDialog(db)
    if login.exec() != QDialog.DialogCode.Accepted or not login.user:
        logger.info("Connexion annulée par l'utilisateur.")
        return 0

    if db.utilisateur_doit_changer_mdp(login.user.id_utilisateur):
        chg = DialogChangementMdpObligatoire(db, login.user)
        if chg.exec() != QDialog.DialogCode.Accepted:
            logger.info("Changement de mot de passe obligatoire annulé (%s).", login.user.login)
            return 0

    logger.info("Session ouverte : utilisateur=%s role=%s", login.user.login, login.user.role.value)
    win = SAVMainWindow(db=db, erp=erp, user=login.user, dark_mode=dark)
    win.show()
    code = app.exec()
    logger.info("Fermeture SAV Desktop (code=%s)", code)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
