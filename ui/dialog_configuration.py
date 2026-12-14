# -*- coding: utf-8 -*-
"""
ui/dialog_configuration.py — Centre de Configuration Unique du Module SAV.

Regroupe en un seul endroit (4 onglets) tous les paramètres :
  1. Connexion ERP Polysoft (lecture seule, DPAPI, test asynchrone).
  2. Périodes de Garantie (défaut global + règles par famille d'articles).
  3. Techniciens (création / liste des agents SAV pour affectation & KPI).
  4. Constats rapides, Seuils d'alertes & Apparence (Thème Clair/Sombre).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from erp_gateway import PolysoftERPGateway
from models import RoleUtilisateur, SAVAgent, SAVUtilisateur
from sav_database import SAVDatabase
from sav_security import DROITS_ACCES_CATALOGUE, droits_par_defaut_role
from ui.dialog_garanties import DialogParametresGarantie
from ui.dialog_polysoft import DialogConnexionPolysoft


class DialogConfigurationSAV(QDialog):
    """Fenêtre unique de configuration regroupant Polysoft, Garanties, Techniciens, Constats & Alertes."""

    def __init__(
        self,
        db: SAVDatabase,
        dark_mode: bool = False,
        on_theme_changed: Optional[Callable[[bool], None]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.db = db
        self.dark_mode = dark_mode
        self._on_theme_changed = on_theme_changed
        self.new_gateway: Optional[PolysoftERPGateway] = None
        self.restored: bool = False

        self.setWindowTitle("⚙ Configuration — Module SAV")
        self.setMinimumSize(860, 660)
        scr = self.screen()
        if scr is not None:
            avail = scr.availableGeometry()
            self.resize(min(960, int(avail.width() * 0.90)), min(740, int(avail.height() * 0.88)))
        else:
            self.resize(940, 720)
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_tab_polysoft(), "Polysoft (ERP)")
        self.tabs.addTab(self._build_tab_garanties(), "Garanties")
        self.tabs.addTab(self._build_tab_techniciens(), "Techniciens")
        self.tabs.addTab(self._build_tab_utilisateurs(), "👤 Utilisateurs")
        self.tabs.addTab(self._build_tab_transport(), "🚚 Chauffeurs & Camions")
        self.tabs.addTab(self._build_tab_alertes(), "🚨 Alertes")
        self.tabs.addTab(self._build_tab_constats_theme(), "Workflow, Constats & Thème")
        self.tabs.addTab(self._build_tab_cloud_turso(), "☁️ Multi-Postes (Tailscale)")
        root.addWidget(self.tabs, 1)

        hl = QHBoxLayout()
        hl.addStretch()
        btn_close = QPushButton("Fermer")
        btn_close.clicked.connect(self.accept)
        hl.addWidget(btn_close)
        root.addLayout(hl)

    # -------------------------------------------------------------------------
    # ONGLET 1 : POLYSOFT
    # -------------------------------------------------------------------------

    def _build_tab_polysoft(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.addWidget(
            QLabel(
                "Configurez la connexion SQL Server <b>lecture seule</b> vers Polysoft "
                "(mot de passe chiffré par Windows DPAPI dans <code>erp_config.json</code>)."
            )
        )
        self.lbl_polysoft_info = QLabel(
            f"Fichier actif : {'erp_config.json (configuré)' if Path('erp_config.json').exists() else 'Non configuré'}"
        )
        lay.addWidget(self.lbl_polysoft_info)

        btn_cfg = QPushButton("Configurer / Tester la connexion Polysoft...")
        btn_cfg.clicked.connect(self._open_polysoft_dialog)
        lay.addWidget(btn_cfg)
        lay.addStretch()
        return w

    def _open_polysoft_dialog(self) -> None:
        dlg = DialogConnexionPolysoft("erp_config.json", "erp_config.example.json", parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.gateway is not None:
            self.new_gateway = dlg.gateway
            self.lbl_polysoft_info.setText("✓ Connexion Polysoft enregistrée et active.")

    # -------------------------------------------------------------------------
    # ONGLET 2 : GARANTIES
    # -------------------------------------------------------------------------

    def _build_tab_garanties(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.addWidget(
            QLabel(
                f"Durée de garantie par défaut actuelle : <b>{self.db.get_duree_garantie_defaut_mois()} mois</b> "
                f"({len(self.db.lister_garanties_familles())} règle(s) par famille)."
            )
        )
        btn_gar = QPushButton("Gérer la durée de garantie et les règles par famille...")
        btn_gar.clicked.connect(lambda: DialogParametresGarantie(self.db, parent=self).exec())
        lay.addWidget(btn_gar)
        lay.addStretch()
        return w

    # -------------------------------------------------------------------------
    # ONGLET 3 : TECHNICIENS
    # -------------------------------------------------------------------------

    def _build_tab_techniciens(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        self._editing_tech_id: Optional[int] = None
        self._techs_cache: List[SAVAgent] = []

        hl_add = QHBoxLayout()
        self.txt_tech_nom = QLineEdit()
        self.txt_tech_nom.setPlaceholderText("Nom complet du technicien *")
        self.cmb_tech_profil = QComboBox()
        self.cmb_tech_profil.addItem("DOMICILE (Visite / Chauffeur)", "DOMICILE")
        self.cmb_tech_profil.addItem("USINE (Atelier après BR-)", "USINE")
        self.cmb_tech_profil.addItem("POLYVALENT (Domicile & Usine)", "POLYVALENT")
        self.txt_tech_spec = QLineEdit()
        self.txt_tech_spec.setPlaceholderText("Spécialité (ex: Salon, Bois)")
        self.btn_save_tech = QPushButton("+ Ajouter")
        self.btn_save_tech.clicked.connect(self._save_technicien)
        self.btn_cancel_tech = QPushButton("Annuler")
        self.btn_cancel_tech.setProperty("secondary", True)
        self.btn_cancel_tech.setVisible(False)
        self.btn_cancel_tech.clicked.connect(self._reset_tech_form)
        hl_add.addWidget(self.txt_tech_nom, 2)
        hl_add.addWidget(self.cmb_tech_profil, 2)
        hl_add.addWidget(self.txt_tech_spec, 2)
        hl_add.addWidget(self.btn_save_tech)
        hl_add.addWidget(self.btn_cancel_tech)
        lay.addLayout(hl_add)

        self.tbl_techs = QTableWidget(0, 5)
        self.tbl_techs.setHorizontalHeaderLabels(["ID", "Nom complet", "Profil", "Spécialité", "Statut"])
        self.tbl_techs.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.tbl_techs.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.tbl_techs.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.tbl_techs.doubleClicked.connect(self._edit_selected_tech)
        lay.addWidget(self.tbl_techs, 1)

        hl_t = QHBoxLayout()
        btn_edit_t = QPushButton("✏️ Modifier")
        btn_edit_t.setProperty("secondary", True)
        btn_edit_t.clicked.connect(self._edit_selected_tech)
        btn_toggle_t = QPushButton("Activer / Désactiver")
        btn_toggle_t.setProperty("secondary", True)
        btn_toggle_t.clicked.connect(self._toggle_tech_actif)
        hl_t.addWidget(btn_edit_t)
        hl_t.addWidget(btn_toggle_t)
        hl_t.addStretch()
        lay.addLayout(hl_t)

        self._load_techniciens()
        return w

    def _load_techniciens(self) -> None:
        agents = self.db.lister_agents(actifs_seulement=False)
        self._techs_cache = agents
        self.tbl_techs.setRowCount(len(agents))
        for i, ag in enumerate(agents):
            self.tbl_techs.setItem(i, 0, QTableWidgetItem(str(ag.id_agent or "")))
            self.tbl_techs.setItem(i, 1, QTableWidgetItem(ag.nom_complet))
            self.tbl_techs.setItem(i, 2, QTableWidgetItem(ag.profil_technicien))
            self.tbl_techs.setItem(i, 3, QTableWidgetItem(ag.specialite))
            self.tbl_techs.setItem(i, 4, QTableWidgetItem("Actif" if ag.actif else "Désactivé"))

    def _reset_tech_form(self) -> None:
        self._editing_tech_id = None
        self.txt_tech_nom.clear()
        self.txt_tech_spec.clear()
        self.cmb_tech_profil.setCurrentIndex(0)
        self.btn_save_tech.setText("+ Ajouter")
        self.btn_cancel_tech.setVisible(False)

    def _edit_selected_tech(self) -> None:
        r = self.tbl_techs.currentRow()
        if r < 0 or r >= len(self._techs_cache):
            return
        ag = self._techs_cache[r]
        if ag.id_agent is None:
            return
        self._editing_tech_id = ag.id_agent
        self.txt_tech_nom.setText(ag.nom_complet)
        self.txt_tech_spec.setText(ag.specialite)
        idx = self.cmb_tech_profil.findData(ag.profil_technicien)
        self.cmb_tech_profil.setCurrentIndex(idx if idx >= 0 else 2)
        self.btn_save_tech.setText("💾 Enregistrer")
        self.btn_cancel_tech.setVisible(True)

    def _toggle_tech_actif(self) -> None:
        r = self.tbl_techs.currentRow()
        if r < 0 or r >= len(self._techs_cache):
            return
        ag = self._techs_cache[r]
        if ag.id_agent is None:
            return
        self.db.modifier_agent(
            id_agent=ag.id_agent,
            nom_complet=ag.nom_complet,
            specialite=ag.specialite,
            profil_technicien=ag.profil_technicien,
            actif=not ag.actif,
        )
        self._load_techniciens()
        if hasattr(self, "cmb_u_agent"):
            self._reload_u_agents()

    def _save_technicien(self) -> None:
        nom = self.txt_tech_nom.text().strip()
        if not nom:
            QMessageBox.warning(self, "Validation", "Le nom du technicien est obligatoire.")
            return
        profil = str(self.cmb_tech_profil.currentData() or "POLYVALENT")
        spec = self.txt_tech_spec.text().strip()
        try:
            if self._editing_tech_id is not None:
                cur_ag = next((a for a in self._techs_cache if a.id_agent == self._editing_tech_id), None)
                self.db.modifier_agent(
                    id_agent=self._editing_tech_id,
                    nom_complet=nom,
                    specialite=spec,
                    profil_technicien=profil,
                    actif=cur_ag.actif if cur_ag else True,
                )
            else:
                self.db.creer_agent(SAVAgent(nom_complet=nom, specialite=spec, profil_technicien=profil))
                if profil in ("DOMICILE", "POLYVALENT"):
                    try:
                        self.db.ajouter_chauffeur(nom, "")
                    except Exception:
                        pass
        except Exception as exc:
            QMessageBox.warning(self, "Validation", str(exc))
            return
        self._reset_tech_form()
        self._load_techniciens()
        if hasattr(self, "cmb_u_agent"):
            self._reload_u_agents()
        if hasattr(self, "tbl_chauffeurs"):
            self._load_transport()

    # -------------------------------------------------------------------------
    # ONGLET 4 : UTILISATEURS & COMPTES TECHNICIENS WEB
    # -------------------------------------------------------------------------

    def _build_tab_utilisateurs(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        self._editing_user_id: Optional[int] = None
        self._users_cache: List[Dict[str, Any]] = []

        form = QFormLayout()
        self.txt_u_login = QLineEdit()
        self.txt_u_login.setPlaceholderText("Identifiant (ex: karim)")
        self.txt_u_nom = QLineEdit()
        self.txt_u_nom.setPlaceholderText("Nom complet")
        self.txt_u_pwd = QLineEdit()
        self.txt_u_pwd.setEchoMode(QLineEdit.EchoMode.Password)
        self.txt_u_pwd.setPlaceholderText("Mot de passe (obligatoire à la création, optionnel en modification)")

        self.cmb_u_role = QComboBox()
        for r in RoleUtilisateur:
            self.cmb_u_role.addItem(r.value, r)
        self.cmb_u_role.setCurrentText(RoleUtilisateur.TECHNICIEN.value)
        self.cmb_u_role.currentIndexChanged.connect(self._apply_default_role_perms)

        self.cmb_u_agent = QComboBox()
        self._reload_u_agents()

        # Droits d'accès granulaires (pré-cochés selon le rôle, personnalisables)
        grp_droits = QGroupBox("Droits d'accès")
        grid_d = QGridLayout(grp_droits)
        self._chk_droits: Dict[str, QCheckBox] = {}
        for idx, (code, label) in enumerate(DROITS_ACCES_CATALOGUE):
            chk = QCheckBox(label.replace("&", "&&"))
            self._chk_droits[code] = chk
            grid_d.addWidget(chk, idx // 2, idx % 2)
        self._apply_default_role_perms()

        hl_btn_u = QHBoxLayout()
        self.btn_save_u = QPushButton("+ Créer l'utilisateur")
        self.btn_save_u.clicked.connect(self._save_utilisateur)
        self.btn_cancel_u = QPushButton("Nouveau / Annuler")
        self.btn_cancel_u.setProperty("secondary", True)
        self.btn_cancel_u.setVisible(False)
        self.btn_cancel_u.clicked.connect(self._reset_user_form)
        hl_btn_u.addWidget(self.btn_save_u)
        hl_btn_u.addWidget(self.btn_cancel_u)

        form.addRow("Identifiant * :", self.txt_u_login)
        form.addRow("Nom complet * :", self.txt_u_nom)
        form.addRow("Mot de passe :", self.txt_u_pwd)
        form.addRow("Rôle RBAC :", self.cmb_u_role)
        form.addRow("Technicien lié (web) :", self.cmb_u_agent)
        lay.addLayout(form)
        lay.addWidget(grp_droits)
        lay.addLayout(hl_btn_u)

        self.tbl_users = QTableWidget(0, 5)
        self.tbl_users.setHorizontalHeaderLabels(["ID", "Login", "Nom", "Rôle", "Technicien / Statut"])
        self.tbl_users.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.tbl_users.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.tbl_users.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.tbl_users.doubleClicked.connect(self._edit_selected_user)
        lay.addWidget(self.tbl_users, 1)

        hl_u = QHBoxLayout()
        btn_edit_u = QPushButton("✏️ Modifier")
        btn_edit_u.setProperty("secondary", True)
        btn_edit_u.clicked.connect(self._edit_selected_user)
        btn_pwd = QPushButton("Changer mot de passe")
        btn_pwd.setProperty("secondary", True)
        btn_pwd.clicked.connect(self._change_user_password)
        btn_toggle = QPushButton("Activer / Désactiver")
        btn_toggle.setProperty("secondary", True)
        btn_toggle.clicked.connect(self._toggle_user_actif)
        hl_u.addWidget(btn_edit_u)
        hl_u.addWidget(btn_pwd)
        hl_u.addWidget(btn_toggle)
        hl_u.addStretch()
        lay.addLayout(hl_u)

        self._load_utilisateurs()
        return w

    def _reload_u_agents(self) -> None:
        self.cmb_u_agent.clear()
        self.cmb_u_agent.addItem("Aucun (compte bureau)", None)
        for ag in self.db.lister_agents(profil="DOMICILE"):
            tag = " [Domicile/Usine]" if ag.profil_technicien == "POLYVALENT" else " [Domicile]"
            spec = f" ({ag.specialite})" if ag.specialite else ""
            self.cmb_u_agent.addItem(f"{ag.nom_complet}{spec}{tag}", ag.id_agent)

    def _load_utilisateurs(self) -> None:
        users = self.db.lister_utilisateurs()
        self._users_cache = users
        self.tbl_users.setRowCount(len(users))
        for i, u in enumerate(users):
            etat = "Actif" if u["actif"] else "Désactivé"
            ag_txt = f"{u['nom_agent']} ({etat})" if u.get("nom_agent") else etat
            self.tbl_users.setItem(i, 0, QTableWidgetItem(str(u["id_utilisateur"])))
            self.tbl_users.setItem(i, 1, QTableWidgetItem(str(u["login"])))
            self.tbl_users.setItem(i, 2, QTableWidgetItem(str(u["nom_complet"])))
            self.tbl_users.setItem(i, 3, QTableWidgetItem(str(u["role"])))
            self.tbl_users.setItem(i, 4, QTableWidgetItem(ag_txt))

    def _apply_default_role_perms(self) -> None:
        if not hasattr(self, "_chk_droits"):
            return
        raw = self.cmb_u_role.currentData()
        if not raw:
            return
        role = RoleUtilisateur(raw)
        defauts = set(droits_par_defaut_role(role))
        for code, chk in self._chk_droits.items():
            chk.setChecked(code in defauts)

    def _selected_permissions(self) -> List[str]:
        return [code for code, chk in self._chk_droits.items() if chk.isChecked()]

    def _reset_user_form(self) -> None:
        self._editing_user_id = None
        self.txt_u_login.clear()
        self.txt_u_nom.clear()
        self.txt_u_pwd.clear()
        self.cmb_u_role.setCurrentText(RoleUtilisateur.TECHNICIEN.value)
        self.cmb_u_agent.setCurrentIndex(0)
        self._apply_default_role_perms()
        self.btn_save_u.setText("+ Créer l'utilisateur")
        self.btn_cancel_u.setVisible(False)

    def _edit_selected_user(self) -> None:
        r = self.tbl_users.currentRow()
        if r < 0 or r >= len(self._users_cache):
            return
        u = self._users_cache[r]
        self._editing_user_id = int(u["id_utilisateur"])
        self.txt_u_login.setText(str(u["login"]))
        self.txt_u_nom.setText(str(u["nom_complet"]))
        self.txt_u_pwd.clear()
        self.cmb_u_role.blockSignals(True)
        self.cmb_u_role.setCurrentText(str(u["role"]))
        self.cmb_u_role.blockSignals(False)
        idx_ag = self.cmb_u_agent.findData(u.get("id_agent"))
        self.cmb_u_agent.setCurrentIndex(idx_ag if idx_ag >= 0 else 0)
        perms = u.get("permissions")
        if perms is None:
            perms = droits_par_defaut_role(RoleUtilisateur(str(u["role"])))
        perms_set = set(perms)
        for code, chk in self._chk_droits.items():
            chk.setChecked("*" in perms_set or code in perms_set)
        self.btn_save_u.setText("💾 Enregistrer modifications")
        self.btn_cancel_u.setVisible(True)

    def _save_utilisateur(self) -> None:
        try:
            role = RoleUtilisateur(self.cmb_u_role.currentData())
            perms = self._selected_permissions()
            if role == RoleUtilisateur.TECHNICIEN and self.cmb_u_agent.currentData() is None:
                QMessageBox.warning(
                    self,
                    "Technicien lié obligatoire",
                    "Pour un compte de rôle TECHNICIEN, sélectionnez un technicien de profil "
                    "DOMICILE ou Domicile/Usine dans « Technicien lié (web) » afin qu'il puisse "
                    "ouvrir ses dossiers sur mobile.",
                )
                return
            if self._editing_user_id is not None:
                self.db.modifier_utilisateur(
                    id_utilisateur=self._editing_user_id,
                    login=self.txt_u_login.text(),
                    nom_complet=self.txt_u_nom.text(),
                    role=role,
                    id_agent=self.cmb_u_agent.currentData(),
                    nouveau_mdp=self.txt_u_pwd.text() or None,
                    permissions=perms,
                )
                login_ok = self.txt_u_login.text().strip().lower()
                self._reset_user_form()
                self._load_utilisateurs()
                QMessageBox.information(self, "Utilisateur modifié", f"Compte '{login_ok}' mis à jour.")
            else:
                user = SAVUtilisateur(
                    login=self.txt_u_login.text(),
                    nom_complet=self.txt_u_nom.text(),
                    role=role,
                    id_agent=self.cmb_u_agent.currentData(),
                    permissions=perms,
                )
                self.db.creer_utilisateur(user, self.txt_u_pwd.text())
                self._reset_user_form()
                self._load_utilisateurs()
                QMessageBox.information(self, "Utilisateur créé", f"Compte '{user.login}' ({user.role.value}) prêt.")
        except Exception as exc:
            QMessageBox.warning(self, "Erreur compte utilisateur", str(exc))

    def _change_user_password(self) -> None:
        r = self.tbl_users.currentRow()
        if r < 0:
            return
        it_id = self.tbl_users.item(r, 0)
        it_login = self.tbl_users.item(r, 1)
        if not it_id or not it_login:
            return
        pwd, ok = QInputDialog.getText(
            self,
            "Changer mot de passe",
            f"Nouveau mot de passe pour '{it_login.text()}' :",
            QLineEdit.EchoMode.Password,
        )
        if not ok or not pwd:
            return
        try:
            self.db.changer_mot_de_passe_utilisateur(int(it_id.text()), pwd)
            QMessageBox.information(self, "Mot de passe mis à jour", f"Mot de passe modifié pour '{it_login.text()}'.")
        except Exception as exc:
            QMessageBox.warning(self, "Erreur", str(exc))

    def _toggle_user_actif(self) -> None:
        r = self.tbl_users.currentRow()
        if r < 0:
            return
        it_id = self.tbl_users.item(r, 0)
        it_etat = self.tbl_users.item(r, 4)
        if not it_id or not it_etat:
            return
        est_actif = "Désactivé" not in it_etat.text()
        self.db.set_utilisateur_actif(int(it_id.text()), not est_actif)
        self._load_utilisateurs()

    # -------------------------------------------------------------------------
    # ONGLET 5 : CHAUFFEURS & CAMIONS
    # -------------------------------------------------------------------------

    def _build_tab_transport(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        self._editing_chauffeur_id: Optional[int] = None
        self._editing_camion_id: Optional[int] = None

        # Chauffeurs
        lay.addWidget(QLabel("<b>Chauffeurs</b> <span style='color:#6B7280;font-size:11px;'>(double-clic ou « Modifier » pour éditer)</span>"))
        hl_ch = QHBoxLayout()
        self.txt_ch_nom = QLineEdit()
        self.txt_ch_nom.setPlaceholderText("Nom complet du chauffeur *")
        self.txt_ch_tel = QLineEdit()
        self.txt_ch_tel.setPlaceholderText("Téléphone")
        self.cmb_ch_camion = QComboBox()
        self.cmb_ch_camion.setToolTip("Camion par défaut du chauffeur (unique par chauffeur)")
        self.btn_add_ch = QPushButton("+ Ajouter")
        self.btn_add_ch.clicked.connect(self._add_chauffeur)
        self.btn_edit_ch = QPushButton("✏️ Modifier")
        self.btn_edit_ch.setProperty("secondary", True)
        self.btn_edit_ch.clicked.connect(self._edit_chauffeur)
        self.btn_cancel_ch = QPushButton("Annuler")
        self.btn_cancel_ch.setProperty("secondary", True)
        self.btn_cancel_ch.setVisible(False)
        self.btn_cancel_ch.clicked.connect(self._cancel_edit_chauffeur)
        btn_del_ch = QPushButton("Retirer")
        btn_del_ch.setProperty("secondary", True)
        btn_del_ch.clicked.connect(self._del_chauffeur)
        hl_ch.addWidget(self.txt_ch_nom, 2)
        hl_ch.addWidget(self.txt_ch_tel, 1)
        hl_ch.addWidget(self.cmb_ch_camion, 2)
        hl_ch.addWidget(self.btn_add_ch)
        hl_ch.addWidget(self.btn_edit_ch)
        hl_ch.addWidget(self.btn_cancel_ch)
        hl_ch.addWidget(btn_del_ch)
        lay.addLayout(hl_ch)

        self.tbl_chauffeurs = QTableWidget(0, 4)
        self.tbl_chauffeurs.setHorizontalHeaderLabels(["ID", "Chauffeur", "Téléphone", "Camion par défaut"])
        self.tbl_chauffeurs.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.tbl_chauffeurs.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.tbl_chauffeurs.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.tbl_chauffeurs.cellDoubleClicked.connect(lambda _r, _c: self._edit_chauffeur())
        lay.addWidget(self.tbl_chauffeurs, 1)

        # Camions
        lay.addWidget(QLabel("<b>Camions / Véhicules</b> <span style='color:#6B7280;font-size:11px;'>(double-clic ou « Modifier » pour éditer)</span>"))
        hl_cam = QHBoxLayout()
        self.txt_cam_mat = QLineEdit()
        self.txt_cam_mat.setPlaceholderText("Matricule (ex: 215 TU 4521) *")
        self.txt_cam_lib = QLineEdit()
        self.txt_cam_lib.setPlaceholderText("Modèle / Libellé (ex: Isuzu NPR)")
        self.btn_add_cam = QPushButton("+ Ajouter")
        self.btn_add_cam.clicked.connect(self._add_camion)
        self.btn_edit_cam = QPushButton("✏️ Modifier")
        self.btn_edit_cam.setProperty("secondary", True)
        self.btn_edit_cam.clicked.connect(self._edit_camion)
        self.btn_cancel_cam = QPushButton("Annuler")
        self.btn_cancel_cam.setProperty("secondary", True)
        self.btn_cancel_cam.setVisible(False)
        self.btn_cancel_cam.clicked.connect(self._cancel_edit_camion)
        btn_del_cam = QPushButton("Retirer")
        btn_del_cam.setProperty("secondary", True)
        btn_del_cam.clicked.connect(self._del_camion)
        hl_cam.addWidget(self.txt_cam_mat, 2)
        hl_cam.addWidget(self.txt_cam_lib, 2)
        hl_cam.addWidget(self.btn_add_cam)
        hl_cam.addWidget(self.btn_edit_cam)
        hl_cam.addWidget(self.btn_cancel_cam)
        hl_cam.addWidget(btn_del_cam)
        lay.addLayout(hl_cam)

        self.tbl_camions = QTableWidget(0, 3)
        self.tbl_camions.setHorizontalHeaderLabels(["ID", "Matricule", "Libellé"])
        self.tbl_camions.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.tbl_camions.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.tbl_camions.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.tbl_camions.cellDoubleClicked.connect(lambda _r, _c: self._edit_camion())
        lay.addWidget(self.tbl_camions, 1)

        self._load_transport()
        return w

    def _load_transport(self) -> None:
        chfs = self.db.lister_chauffeurs()
        cams = self.db.lister_camions()

        cur_cam = self.cmb_ch_camion.currentData() if hasattr(self, "cmb_ch_camion") else None
        if hasattr(self, "cmb_ch_camion"):
            self.cmb_ch_camion.blockSignals(True)
            self.cmb_ch_camion.clear()
            self.cmb_ch_camion.addItem("Aucun camion par défaut", None)
            for cm in cams:
                lbl = f"{cm['matricule']} ({cm['libelle']})" if cm.get("libelle") else str(cm["matricule"])
                self.cmb_ch_camion.addItem(lbl, cm["id_camion"])
            idx_c = self.cmb_ch_camion.findData(cur_cam)
            self.cmb_ch_camion.setCurrentIndex(idx_c if idx_c >= 0 else 0)
            self.cmb_ch_camion.blockSignals(False)

        self.tbl_chauffeurs.setRowCount(len(chfs))
        for i, c in enumerate(chfs):
            it_id = QTableWidgetItem(str(c["id_chauffeur"]))
            it_id.setData(Qt.ItemDataRole.UserRole, c.get("id_camion_defaut"))
            self.tbl_chauffeurs.setItem(i, 0, it_id)
            self.tbl_chauffeurs.setItem(i, 1, QTableWidgetItem(str(c["nom_complet"])))
            self.tbl_chauffeurs.setItem(i, 2, QTableWidgetItem(str(c["telephone"])))
            self.tbl_chauffeurs.setItem(i, 3, QTableWidgetItem(str(c.get("camion_label") or "—")))

        self.tbl_camions.setRowCount(len(cams))
        for i, cm in enumerate(cams):
            self.tbl_camions.setItem(i, 0, QTableWidgetItem(str(cm["id_camion"])))
            self.tbl_camions.setItem(i, 1, QTableWidgetItem(str(cm["matricule"])))
            self.tbl_camions.setItem(i, 2, QTableWidgetItem(str(cm["libelle"])))

    def _edit_chauffeur(self) -> None:
        r = self.tbl_chauffeurs.currentRow()
        if r < 0:
            return
        it_id = self.tbl_chauffeurs.item(r, 0)
        it_nom = self.tbl_chauffeurs.item(r, 1)
        it_tel = self.tbl_chauffeurs.item(r, 2)
        if not it_id or not it_nom:
            return
        self._editing_chauffeur_id = int(it_id.text())
        self.txt_ch_nom.setText(it_nom.text())
        self.txt_ch_tel.setText(it_tel.text() if it_tel else "")
        cam_id = it_id.data(Qt.ItemDataRole.UserRole)
        idx_c = self.cmb_ch_camion.findData(cam_id)
        self.cmb_ch_camion.setCurrentIndex(idx_c if idx_c >= 0 else 0)
        self.btn_add_ch.setText("💾 Enregistrer")
        self.btn_cancel_ch.setVisible(True)
        self.txt_ch_nom.setFocus()

    def _cancel_edit_chauffeur(self) -> None:
        self._editing_chauffeur_id = None
        self.txt_ch_nom.clear()
        self.txt_ch_tel.clear()
        self.cmb_ch_camion.setCurrentIndex(0)
        self.btn_add_ch.setText("+ Ajouter")
        self.btn_cancel_ch.setVisible(False)

    def _add_chauffeur(self) -> None:
        try:
            cam_id = self.cmb_ch_camion.currentData()
            if self._editing_chauffeur_id is not None:
                self.db.modifier_chauffeur(
                    self._editing_chauffeur_id,
                    self.txt_ch_nom.text(),
                    self.txt_ch_tel.text(),
                    id_camion_defaut=cam_id,
                )
                self._cancel_edit_chauffeur()
            else:
                self.db.ajouter_chauffeur(
                    self.txt_ch_nom.text(),
                    self.txt_ch_tel.text(),
                    id_camion_defaut=cam_id,
                )
                self.txt_ch_nom.clear()
                self.txt_ch_tel.clear()
                self.cmb_ch_camion.setCurrentIndex(0)
            self._load_transport()
        except Exception as exc:
            QMessageBox.warning(self, "Erreur", str(exc))

    def _del_chauffeur(self) -> None:
        r = self.tbl_chauffeurs.currentRow()
        if r >= 0:
            it = self.tbl_chauffeurs.item(r, 0)
            if it:
                cid = int(it.text())
                if self._editing_chauffeur_id == cid:
                    self._cancel_edit_chauffeur()
                self.db.supprimer_chauffeur(cid)
                self._load_transport()

    def _edit_camion(self) -> None:
        r = self.tbl_camions.currentRow()
        if r < 0:
            return
        it_id = self.tbl_camions.item(r, 0)
        it_mat = self.tbl_camions.item(r, 1)
        it_lib = self.tbl_camions.item(r, 2)
        if not it_id or not it_mat:
            return
        self._editing_camion_id = int(it_id.text())
        self.txt_cam_mat.setText(it_mat.text())
        self.txt_cam_lib.setText(it_lib.text() if it_lib else "")
        self.btn_add_cam.setText("💾 Enregistrer")
        self.btn_cancel_cam.setVisible(True)
        self.txt_cam_mat.setFocus()

    def _cancel_edit_camion(self) -> None:
        self._editing_camion_id = None
        self.txt_cam_mat.clear()
        self.txt_cam_lib.clear()
        self.btn_add_cam.setText("+ Ajouter")
        self.btn_cancel_cam.setVisible(False)

    def _add_camion(self) -> None:
        try:
            if self._editing_camion_id is not None:
                self.db.modifier_camion(
                    self._editing_camion_id,
                    self.txt_cam_mat.text(),
                    self.txt_cam_lib.text(),
                )
                self._cancel_edit_camion()
            else:
                self.db.ajouter_camion(self.txt_cam_mat.text(), self.txt_cam_lib.text())
                self.txt_cam_mat.clear()
                self.txt_cam_lib.clear()
            self._load_transport()
        except Exception as exc:
            QMessageBox.warning(self, "Erreur", str(exc))

    def _del_camion(self) -> None:
        r = self.tbl_camions.currentRow()
        if r >= 0:
            it = self.tbl_camions.item(r, 0)
            if it:
                cid = int(it.text())
                if self._editing_camion_id == cid:
                    self._cancel_edit_camion()
                self.db.supprimer_camion(cid)
                self._load_transport()

    # -------------------------------------------------------------------------
    # ONGLET 6 : CONFIGURATION COMPLÈTE DES ALERTES
    # -------------------------------------------------------------------------

    def _build_tab_alertes(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        cfg = self.db.get_config_alertes()

        form = QFormLayout()

        self.chk_al_br = QCheckBox("Activer l'alerte Enlèvement / Bon de Retour non effectué ou non réceptionné")
        self.chk_al_br.setChecked(bool(cfg.get("active_br", True)))
        self.spn_br = QSpinBox()
        self.spn_br.setRange(1, 30)
        self.spn_br.setSuffix(" jour(s)")
        self.spn_br.setValue(int(cfg.get("seuil_br_jours", 2)))
        self.spn_br.setEnabled(self.chk_al_br.isChecked())
        self.chk_al_br.toggled.connect(self.spn_br.setEnabled)

        self.chk_al_visite = QCheckBox("Activer l'alerte Visite à domicile dépassée (ou sans créneau)")
        self.chk_al_visite.setChecked(bool(cfg.get("active_visite", True)))

        self.chk_al_devis = QCheckBox("Activer l'alerte Devis en attente d'accord client ou expiré")
        self.chk_al_devis.setChecked(bool(cfg.get("active_devis", True)))
        self.spn_devis = QSpinBox()
        self.spn_devis.setRange(1, 60)
        self.spn_devis.setSuffix(" jour(s)")
        self.spn_devis.setValue(int(cfg.get("seuil_devis_jours", 5)))
        self.spn_devis.setEnabled(self.chk_al_devis.isChecked())
        self.chk_al_devis.toggled.connect(self.spn_devis.setEnabled)

        self.chk_al_rep = QCheckBox("Activer l'alerte Retard de réparation atelier")
        self.chk_al_rep.setChecked(bool(cfg.get("active_reparation", True)))
        self.spn_rep = QSpinBox()
        self.spn_rep.setRange(1, 60)
        self.spn_rep.setSuffix(" jour(s)")
        self.spn_rep.setValue(int(cfg.get("seuil_reparation_jours", 7)))
        self.spn_rep.setEnabled(self.chk_al_rep.isChecked())
        self.chk_al_rep.toggled.connect(self.spn_rep.setEnabled)

        self.chk_al_liv = QCheckBox("Activer l'alerte Retard de livraison / restitution client")
        self.chk_al_liv.setChecked(bool(cfg.get("active_livraison", True)))
        self.spn_liv = QSpinBox()
        self.spn_liv.setRange(1, 30)
        self.spn_liv.setSuffix(" jour(s)")
        self.spn_liv.setValue(int(cfg.get("seuil_livraison_jours", 3)))
        self.spn_liv.setEnabled(self.chk_al_liv.isChecked())
        self.chk_al_liv.toggled.connect(self.spn_liv.setEnabled)

        self.spn_intervalle = QSpinBox()
        self.spn_intervalle.setRange(1, 60)
        self.spn_intervalle.setSuffix(" min")
        self.spn_intervalle.setValue(int(cfg.get("intervalle_min", 5)))

        btn_save_seuils = QPushButton("Enregistrer la configuration des alertes")
        btn_save_seuils.clicked.connect(self._save_seuils)

        form.addRow("", self.chk_al_br)
        form.addRow("Seuil enlèvement / BR :", self.spn_br)
        form.addRow("", self.chk_al_visite)
        form.addRow("", self.chk_al_devis)
        form.addRow("Seuil devis sans réponse :", self.spn_devis)
        form.addRow("", self.chk_al_rep)
        form.addRow("Seuil retard réparation :", self.spn_rep)
        form.addRow("", self.chk_al_liv)
        form.addRow("Seuil retard livraison :", self.spn_liv)
        form.addRow("Fréquence de vérification :", self.spn_intervalle)
        form.addRow("", btn_save_seuils)
        lay.addLayout(form)
        lay.addStretch()
        return w

    def _save_seuils(self) -> None:
        self.db.set_config_alertes(
            {
                "active_br": self.chk_al_br.isChecked(),
                "active_visite": self.chk_al_visite.isChecked(),
                "active_devis": self.chk_al_devis.isChecked(),
                "active_reparation": self.chk_al_rep.isChecked(),
                "active_livraison": self.chk_al_liv.isChecked(),
                "seuil_br_jours": self.spn_br.value(),
                "seuil_devis_jours": self.spn_devis.value(),
                "seuil_reparation_jours": self.spn_rep.value(),
                "seuil_livraison_jours": self.spn_liv.value(),
                "intervalle_min": self.spn_intervalle.value(),
            }
        )
        QMessageBox.information(self, "Enregistré", "Configuration des alertes enregistrée.")

    # -------------------------------------------------------------------------
    # ONGLET 7 : CONSTATS RAPIDES, BACKUP & THÈME
    # -------------------------------------------------------------------------

    def _build_tab_constats_theme(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)

        grp_wf = QGroupBox("⚡ Mode Parcours SAV")
        vl_wf = QVBoxLayout(grp_wf)
        self.chk_parcours_simplifie = QCheckBox("Activer le mode Parcours SAV simplifié")
        self.chk_parcours_simplifie.setChecked(self.db.est_parcours_simplifie())
        self.chk_parcours_simplifie.toggled.connect(self._toggle_parcours_simplifie)
        vl_wf.addWidget(self.chk_parcours_simplifie)
        lbl_wf_info = QLabel(
            "Masque les étapes intermédiaires (Enlèvement, Diagnostic, Attente pièces, Réparation) "
            "dans le wizard : PRISE_EN_CHARGE → BON_RETOUR_EMIS (ou RDV_VISITE_PLANIFIE) → RECU_USINE → CLOTURE_LIVRE, "
            "tout en conservant le verrou de règlement RG-30 et les documents BR- / BL-SAV-."
        )
        lbl_wf_info.setWordWrap(True)
        lbl_wf_info.setStyleSheet("color: #6B7280; font-size: 11px;")
        vl_wf.addWidget(lbl_wf_info)
        lay.addWidget(grp_wf)

        self.chk_dark = QCheckBox("Activer le thème sombre (Windows 11 Dark)")
        self.chk_dark.setChecked(self.dark_mode)
        self.chk_dark.toggled.connect(self._toggle_theme)
        lay.addWidget(self.chk_dark)

        hl_c = QHBoxLayout()
        self.txt_constat = QLineEdit()
        self.txt_constat.setPlaceholderText("Ajouter un constat rapide 1-clic...")
        btn_c = QPushButton("+ Ajouter constat")
        btn_c.setProperty("secondary", True)
        btn_c.clicked.connect(self._add_constat)
        hl_c.addWidget(self.txt_constat, 1)
        hl_c.addWidget(btn_c)
        lay.addLayout(hl_c)

        self.tbl_constats = QTableWidget(0, 3)
        self.tbl_constats.setHorizontalHeaderLabels(["ID", "Libellé du constat rapide", "Statut"])
        self.tbl_constats.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.tbl_constats.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.tbl_constats.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        lay.addWidget(self.tbl_constats, 1)

        hl_c_act = QHBoxLayout()
        btn_toggle_c = QPushButton("Activer / Désactiver constat")
        btn_toggle_c.setProperty("secondary", True)
        btn_toggle_c.clicked.connect(self._toggle_constat_actif)
        hl_c_act.addWidget(btn_toggle_c)
        hl_c_act.addStretch()
        lay.addLayout(hl_c_act)

        grp_bkp = QGroupBox("💾 Sauvegarde complète (Base + Configuration) & Restauration")
        vl_bkp = QVBoxLayout(grp_bkp)
        lbl_bkp_info = QLabel(
            "L'archive .zip contient la base SAV (dossiers, utilisateurs, agents, transport, paramètres, constats) "
            "ainsi que les fichiers de configuration (erp_config.json et secrets locaux)."
        )
        lbl_bkp_info.setWordWrap(True)
        lbl_bkp_info.setStyleSheet("color: #6B7280; font-size: 11px;")
        vl_bkp.addWidget(lbl_bkp_info)

        hl_bkp_dir = QHBoxLayout()
        self.txt_backup_dir = QLineEdit(self.db.get_backup_dir())
        self.txt_backup_dir.setPlaceholderText("Dossier de sauvegarde (ex: D:\\SAV_Backups ou clé USB / NAS)")
        btn_bkp_browse = QPushButton("📁 Choisir...")
        btn_bkp_browse.setProperty("secondary", True)
        btn_bkp_browse.clicked.connect(self._browse_backup_dir)
        hl_bkp_dir.addWidget(self.txt_backup_dir, 1)
        hl_bkp_dir.addWidget(btn_bkp_browse)
        vl_bkp.addLayout(hl_bkp_dir)

        hl_bkp_act = QHBoxLayout()
        self.btn_backup = QPushButton("💾 Sauvegarder maintenant (Base + Config .zip)")
        self.btn_backup.clicked.connect(self._do_backup_now)
        self.btn_restore = QPushButton("♻️ Restaurer une sauvegarde...")
        self.btn_restore.setProperty("secondary", True)
        self.btn_restore.clicked.connect(self._do_restore_backup)
        hl_bkp_act.addWidget(self.btn_backup)
        hl_bkp_act.addWidget(self.btn_restore)
        hl_bkp_act.addStretch()
        vl_bkp.addLayout(hl_bkp_act)
        lay.addWidget(grp_bkp)

        self._load_constats()
        return w

    def _browse_backup_dir(self) -> None:
        folder = QFileDialog.getExistingDirectory(
            self,
            "Choisir le dossier de sauvegarde (disque externe / USB / partage réseau)",
            self.txt_backup_dir.text().strip() or "data/backups",
        )
        if folder:
            self.txt_backup_dir.setText(folder)
            self.db.set_backup_dir(folder)

    def _load_constats(self) -> None:
        constats = self.db.lister_constats_rapides(actifs_seulement=False)
        self.tbl_constats.setRowCount(len(constats))
        for i, c in enumerate(constats):
            self.tbl_constats.setItem(i, 0, QTableWidgetItem(str(c.id_constat or "")))
            self.tbl_constats.setItem(i, 1, QTableWidgetItem(c.libelle))
            self.tbl_constats.setItem(i, 2, QTableWidgetItem("Actif" if c.actif else "Désactivé"))

    def _toggle_constat_actif(self) -> None:
        r = self.tbl_constats.currentRow()
        if r < 0:
            return
        it_id = self.tbl_constats.item(r, 0)
        it_st = self.tbl_constats.item(r, 2)
        if not it_id or not it_st:
            return
        est_actif = it_st.text() == "Actif"
        self.db.maj_constat_rapide(int(it_id.text()), actif=not est_actif)
        self._load_constats()

    def _do_backup_now(self) -> None:
        try:
            target_dir = self.txt_backup_dir.text().strip() or "data/backups"
            self.db.set_backup_dir(target_dir)
            dest = self.db.sauvegarder_complet_zip(target_dir)
            QMessageBox.information(
                self,
                "Sauvegarde complète réussie",
                f"Base SAV + configuration sauvegardées dans :\n{dest}",
            )
        except Exception as exc:
            QMessageBox.critical(self, "Erreur sauvegarde", str(exc))

    def _do_restore_backup(self) -> None:
        start_dir = self.txt_backup_dir.text().strip() or "data/backups"
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "Sélectionner une sauvegarde SAV à restaurer (.zip ou .db)",
            start_dir,
            "Sauvegardes SAV (*.zip *.db);;Tous les fichiers (*.*)",
        )
        if not file_path:
            return
        rep = QMessageBox.warning(
            self,
            "Confirmer la restauration",
            f"Vous allez restaurer la base et la configuration depuis :\n{file_path}\n\n"
            "Les données actuelles seront remplacées (une sauvegarde de sécurité préalable sera créée automatiquement).\n\n"
            "Continuer ?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if rep != QMessageBox.StandardButton.Yes:
            return
        try:
            res = self.db.restaurer_sauvegarde(file_path)
            self.restored = True
            self.chk_parcours_simplifie.blockSignals(True)
            self.chk_parcours_simplifie.setChecked(self.db.est_parcours_simplifie())
            self.chk_parcours_simplifie.blockSignals(False)
            self.txt_backup_dir.setText(self.db.get_backup_dir())
            self._load_constats()
            cfgs = ", ".join(res.get("config_files") or []) or "Base SQLite uniquement"
            safety = res.get("safety_backup") or "—"
            QMessageBox.information(
                self,
                "Restauration réussie",
                f"Base SAV restaurée avec succès.\n"
                f"Configuration restaurée : {cfgs}\n"
                f"Sauvegarde de sécurité : {safety}\n\n"
                "L'interface va se rafraîchir automatiquement.",
            )
        except Exception as exc:
            QMessageBox.critical(self, "Erreur restauration", str(exc))

    def _toggle_parcours_simplifie(self, checked: bool) -> None:
        self.db.set_parcours_simplifie(checked)

    def _toggle_theme(self, checked: bool) -> None:
        self.dark_mode = checked
        if self._on_theme_changed:
            self._on_theme_changed(checked)

    def _add_constat(self) -> None:
        lib = self.txt_constat.text().strip()
        if not lib:
            return
        try:
            self.db.ajouter_constat_rapide(lib)
            self.txt_constat.clear()
            self._load_constats()
            QMessageBox.information(self, "Constat ajouté", f"Puce ajoutée : {lib}")
        except Exception as exc:
            QMessageBox.warning(self, "Erreur", str(exc))

    # -------------------------------------------------------------------------
    # ONGLET 8 : MULTI-POSTES DISTANTS (TURSO CLOUD & SERVEUR MÉDIAS)
    # -------------------------------------------------------------------------

    def _build_tab_cloud_turso(self) -> QWidget:
        from db_backend import load_db_config

        cfg = load_db_config()
        w = QWidget()
        lay = QVBoxLayout(w)

        lbl_intro = QLabel(
            "Configurez ce poste en mode <b>Serveur Principal (100 % local)</b> ou <b>Poste Client Distant</b> "
            "(protocole <b>libSQL / Hrana v2 HTTPS</b> via Tailscale — compatible serveur local intégré, "
            "<code>sqld</code> ou Turso — sans ouverture de port ni partage de dossier)."
        )
        lbl_intro.setWordWrap(True)
        lay.addWidget(lbl_intro)

        # Bloc 1 : Informations à copier depuis le PC Serveur Principal vers les Postes Distants
        grp_srv = QGroupBox("🔑 Accès Serveur Principal (à copier sur les postes distants)")
        fl_srv = QFormLayout(grp_srv)
        self.txt_srv_db_token = QLineEdit(self.db.get_or_create_db_sync_token())
        self.txt_srv_db_token.setReadOnly(True)
        btn_copy_tok = QPushButton("📋 Copier la clé")
        btn_copy_tok.setProperty("secondary", True)
        btn_copy_tok.clicked.connect(self._copy_db_sync_token)
        hl_tok = QHBoxLayout()
        hl_tok.addWidget(self.txt_srv_db_token, 1)
        hl_tok.addWidget(btn_copy_tok)
        lbl_srv_hint = QLabel(
            "URL à saisir sur un poste distant : <code>https://&lt;votre-pc-serveur&gt;.ts.net/api/db</code> "
            "(avec la clé ci-dessus)."
        )
        lbl_srv_hint.setWordWrap(True)
        lbl_srv_hint.setStyleSheet("color: #6B7280; font-size: 11px;")
        fl_srv.addRow("Clé d'accès DB (serveur) :", hl_tok)
        fl_srv.addRow("", lbl_srv_hint)
        lay.addWidget(grp_srv)

        grp = QGroupBox("☁️ Connexion Base SAV & Poste Distant")
        form = QFormLayout(grp)

        self.cmb_mode_poste = QComboBox()
        self.cmb_mode_poste.addItem("Poste Serveur Principal (Desktop + Serveur Mobile/DB/STT)", "SERVEUR")
        self.cmb_mode_poste.addItem("Poste Client Distant (Desktop seul + Tailscale)", "CLIENT_DISTANT")
        idx_mp = self.cmb_mode_poste.findData(cfg.mode_poste)
        if idx_mp >= 0:
            self.cmb_mode_poste.setCurrentIndex(idx_mp)

        self.cmb_db_backend = QComboBox()
        self.cmb_db_backend.addItem("SQLite local (data/sav.db — sur le PC Serveur)", "sqlite")
        self.cmb_db_backend.addItem("Serveur Distant libSQL / Hrana HTTPS (via Tailscale)", "turso")
        idx_bk = self.cmb_db_backend.findData(cfg.backend)
        if idx_bk >= 0:
            self.cmb_db_backend.setCurrentIndex(idx_bk)

        self.txt_turso_url = QLineEdit(cfg.turso_url)
        self.txt_turso_url.setPlaceholderText("https://pc-serveur.ts.net/api/db  (ou libsql://...)")

        self.txt_turso_token = QLineEdit()
        self.txt_turso_token.setEchoMode(QLineEdit.EchoMode.Password)
        self.txt_turso_token.setPlaceholderText(
            "Clé déjà chiffrée DPAPI (laisser vide pour conserver)" if cfg.turso_token_dpapi else "Coller la clé d'accès DB (chiffrée DPAPI)"
        )

        self.txt_media_server_url = QLineEdit(cfg.media_server_url)
        self.txt_media_server_url.setPlaceholderText("https://pc-serveur.ts.net (ou http://127.0.0.1:8000 en local)")

        from app_updater import DEFAULT_UPDATE_REPO_URL

        self.txt_update_url = QLineEdit(cfg.update_repo_url or DEFAULT_UPDATE_REPO_URL)
        self.txt_update_url.setPlaceholderText(f"{DEFAULT_UPDATE_REPO_URL} (mises à jour auto Velopack)")

        from windows_notifications import is_alert_agent_autostart_enabled

        self.chk_alert_agent_autostart = QCheckBox(
            "🔔 Afficher les alertes Windows en arrière-plan au démarrage (app fermée — postes réseau)"
        )
        self.chk_alert_agent_autostart.setChecked(is_alert_agent_autostart_enabled())

        form.addRow("Profil du poste :", self.cmb_mode_poste)
        form.addRow("Moteur base SAV :", self.cmb_db_backend)
        form.addRow("URL Serveur DB (Hrana) :", self.txt_turso_url)
        form.addRow("Clé d'accès DB :", self.txt_turso_token)
        form.addRow("URL Serveur Médias & STT :", self.txt_media_server_url)
        form.addRow("URL Mises à jour (Velopack) :", self.txt_update_url)
        form.addRow("Alertes poste réseau :", self.chk_alert_agent_autostart)
        lay.addWidget(grp)

        hl_act = QHBoxLayout()
        btn_test_turso = QPushButton("🔌 Tester la connexion Turso")
        btn_test_turso.setProperty("secondary", True)
        btn_test_turso.clicked.connect(self._test_turso_conn)
        btn_save_turso = QPushButton("💾 Enregistrer la configuration")
        btn_save_turso.clicked.connect(self._save_turso_config)
        btn_check_upd = QPushButton("🔄 Vérifier les mises à jour")
        btn_check_upd.setProperty("secondary", True)
        btn_check_upd.clicked.connect(self._check_velopack_updates)
        btn_migrate_turso = QPushButton("🚀 Migrer ma base locale vers Turso")
        btn_migrate_turso.setProperty("secondary", True)
        btn_migrate_turso.clicked.connect(self._migrate_local_to_turso)
        hl_act.addWidget(btn_test_turso)
        hl_act.addWidget(btn_save_turso)
        hl_act.addWidget(btn_check_upd)
        hl_act.addWidget(btn_migrate_turso)
        hl_act.addStretch()
        lay.addLayout(hl_act)

        self.lbl_turso_status = QLabel("")
        self.lbl_turso_status.setWordWrap(True)
        lay.addWidget(self.lbl_turso_status)
        lay.addStretch()
        return w

    def _copy_db_sync_token(self) -> None:
        from PySide6.QtWidgets import QApplication

        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(self.txt_srv_db_token.text().strip())
        self.lbl_turso_status.setStyleSheet("color: #15803D; font-weight: 600;")
        self.lbl_turso_status.setText("📋 Clé d'accès DB copiée dans le presse-papiers.")

    def _effective_turso_token(self) -> str:
        from db_backend import load_db_config

        typed = self.txt_turso_token.text().strip()
        if typed:
            return typed
        return load_db_config().get_turso_token()

    def _test_turso_conn(self) -> None:
        from db_backend import test_turso_connection

        url = self.txt_turso_url.text().strip()
        tok = self._effective_turso_token()
        ok, msg = test_turso_connection(url, tok)
        color = "#15803D" if ok else "#DC2626"
        self.lbl_turso_status.setStyleSheet(f"color: {color}; font-weight: 600;")
        self.lbl_turso_status.setText(("✅ " if ok else "❌ ") + msg)

    def _save_turso_config(self) -> None:
        from db_backend import DBConfig, load_db_config, save_db_config

        prev = load_db_config()
        backend = str(self.cmb_db_backend.currentData() or "sqlite")
        url = self.txt_turso_url.text().strip()
        if backend == "turso" and not url:
            QMessageBox.warning(self, "Champ requis", "Renseignez l'URL Turso Cloud avant d'activer le mode Turso.")
            return
        new_cfg = DBConfig(
            backend=backend,
            sqlite_path=prev.sqlite_path,
            turso_url=url,
            turso_token_dpapi=prev.turso_token_dpapi,
            media_server_url=self.txt_media_server_url.text().strip() or "http://127.0.0.1:8000",
            mode_poste=str(self.cmb_mode_poste.currentData() or "SERVEUR"),
            update_repo_url=self.txt_update_url.text().strip(),
        )
        plain_tok = self.txt_turso_token.text().strip() or None
        cfg_path = save_db_config(new_cfg, plain_turso_token=plain_tok)
        self.txt_turso_token.clear()

        from windows_notifications import launch_alert_agent_background, set_alert_agent_autostart

        want_alerts = self.chk_alert_agent_autostart.isChecked()
        ok_al, msg_al = set_alert_agent_autostart(want_alerts, working_dir=Path.cwd())
        if ok_al and want_alerts:
            launch_alert_agent_background(working_dir=Path.cwd())

        self.lbl_turso_status.setStyleSheet("color: #15803D; font-weight: 600;")
        self.lbl_turso_status.setText(
            f"✅ Configuration enregistrée dans {cfg_path}. {msg_al} Redémarrez l'application pour appliquer le changement de base."
        )

    def _check_velopack_updates(self) -> None:
        from app_updater import check_for_updates_sync, download_and_apply_update, update_local_mobile_server

        url = self.txt_update_url.text().strip() or None
        res = check_for_updates_sync(source_url=url)
        status = res.get("status")
        msg = str(res.get("message") or "")
        if res.get("available") and res.get("manager") and res.get("update_info"):
            rep = QMessageBox.question(
                self,
                "Mise à jour disponible",
                f"{msg}\n\nTélécharger et installer cette mise à jour maintenant (l'application va redémarrer) ?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if rep == QMessageBox.StandardButton.Yes:
                try:
                    download_and_apply_update(res["manager"], res["update_info"], source_url=url)
                except Exception as exc:
                    QMessageBox.critical(self, "Erreur mise à jour", str(exc))
            return
        if status == "up_to_date" and res.get("mobile_outdated"):
            cur_v = str(res.get("current_version") or "")
            mob_v = str(res.get("mobile_version") or "inconnue")
            rep_m = QMessageBox.question(
                self,
                "Mise à jour Serveur Mobile requise",
                f"Le client Desktop est en v{cur_v}, mais le Serveur Mobile local est en v{mob_v}.\n\n"
                f"Télécharger et mettre à jour le Serveur Mobile (service SAV_Serveur_Mobile_MCE) en v{cur_v} maintenant ?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if rep_m == QMessageBox.StandardButton.Yes:
                try:
                    upd_res = update_local_mobile_server(cur_v, source_url=url)
                    if upd_res.get("updated"):
                        self.lbl_turso_status.setStyleSheet("color: #15803D; font-weight: 600;")
                        self.lbl_turso_status.setText(f"✅ Serveur Mobile mis à jour et redémarré (v{cur_v}).")
                    else:
                        self.lbl_turso_status.setStyleSheet("color: #B45309; font-weight: 600;")
                        self.lbl_turso_status.setText(
                            f"⚠️ Archive Serveur Mobile v{cur_v} non disponible sur la source de mise à jour."
                        )
                except Exception as exc:
                    QMessageBox.critical(self, "Erreur mise à jour", str(exc))
                return
        color = "#15803D" if status == "up_to_date" else ("#B45309" if status in ("not_installed", "unconfigured") else "#DC2626")
        self.lbl_turso_status.setStyleSheet(f"color: {color}; font-weight: 600;")
        self.lbl_turso_status.setText(msg)

    def _migrate_local_to_turso(self) -> None:
        from migrate_to_turso import migrer_sqlite_vers_turso

        url = self.txt_turso_url.text().strip()
        tok = self._effective_turso_token()
        if not url or not tok:
            QMessageBox.warning(
                self,
                "Champs obligatoires",
                "Renseignez l'URL Turso et le Auth Token avant de lancer la migration.",
            )
            return
        rep = QMessageBox.question(
            self,
            "Confirmation",
            f"Migrer toutes les tables de {self.db.db_path} vers :\n{url}\n\n"
            "Les données existantes sur la cible Turso seront remplacées par celles de cette base locale. Continuer ?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if rep != QMessageBox.StandardButton.Yes:
            return
        try:
            counts = migrer_sqlite_vers_turso(self.db.db_path, url, tok)
            total = sum(counts.values())
            self.lbl_turso_status.setStyleSheet("color: #15803D; font-weight: 600;")
            self.lbl_turso_status.setText(f"✅ Migration vers Turso réussie ({total} lignes transférées).")
            QMessageBox.information(
                self,
                "Migration Turso réussie",
                f"{total} ligne(s) transférées avec succès vers {url}.\n"
                "Vous pouvez maintenant sélectionner « Turso Cloud » et enregistrer.",
            )
        except Exception as exc:
            self.lbl_turso_status.setStyleSheet("color: #DC2626; font-weight: 600;")
            self.lbl_turso_status.setText(f"❌ Erreur migration : {exc}")
            QMessageBox.critical(self, "Erreur", str(exc))
