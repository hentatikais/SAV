# -*- coding: utf-8 -*-
"""
ui/wizard_transition.py — Wizard guidé de changement de statut SAV (2 étapes).

Point de passage unique sur desktop pour faire évoluer le statut d'un dossier SAV :
  - Affiche uniquement les transitions autorisées (`RG-22`, `RG-24`, `RG-25`).
  - Demande les informations contextuelles nécessaires selon le statut cible :
      * Motif obligatoire pour `ANNULE` ou réouverture `OUVERT`.
      * Délai prévisionnel + émission PDF `BR-` lors du passage à `BON_RETOUR_EMIS`.
      * Technicien + créneau RDV lors du passage à `RDV_VISITE_PLANIFIE` / `ENLEVEMENT_PLANIFIE` / `RDV_LIVRAISON_PLANIFIE`.
      * Vérification du verrou de remise `RG-30` (et dérogation Responsable/Admin) avant `CLOTURE_LIVRE`.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QDateTime
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateTimeEdit,
    QDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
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
    generer_document_pdf,
    generer_etiquette_qr_pdf,
    generer_fiche_prise_en_charge_pdf,
    generer_fiche_visite_pdf,
)
from models import (
    ModeIntervention,
    ROLES_DEROGATION,
    ROLES_REOUVERTURE,
    RoleUtilisateur,
    SAVAgent,
    SAVDocument,
    SAVReclamation,
    SAVRendezVous,
    SAVUtilisateur,
    STATUTS_DOCUMENT_INACTIFS,
    STATUTS_FINAUX,
    STATUTS_MASQUES_PARCOURS_SIMPLIFIE,
    StatutDocument,
    StatutDossier,
    TRANSITIONS_AUTORISEES,
    TypeDocument,
    TypeGarantie,
    TypeLigne,
    TypeRdv,
    format_tnd,
    verifier_creation_document,
)
from sav_database import OptimisticLockError, SAVDatabase, ScheduleConflictError, WorkflowError
from sav_security import utilisateur_a_permission, verifier_permission
from ui.dialog_devis import DialogDevisReglements
from ui.dialog_historique import DialogHistoriqueClientBC
from ui.dialog_pdf_preview import DialogApercuImpressionPDF
from ui.dialog_pieces_photos import IMAGE_TYPES, DialogGaleriePhotos, DialogPiecesAtelier
from ui.dialog_quick_add import DialogQuickAddAgent, DialogQuickAddCamion, DialogQuickAddChauffeur
from ui.dialog_rdv import DialogRDV


def _statut_suivant_par_defaut(rec: SAVReclamation, parcours_simplifie: bool = False) -> Optional[StatutDossier]:
    """Détermine l'étape suivante logique par défaut selon le statut, le mode et la garantie."""
    cur = rec.statut_global
    if cur in (StatutDossier.PRISE_EN_CHARGE, StatutDossier.OUVERT):
        return (
            StatutDossier.BON_RETOUR_EMIS
            if rec.mode_intervention == ModeIntervention.RETOUR_USINE
            else StatutDossier.RDV_VISITE_PLANIFIE
        )
    if parcours_simplifie:
        if cur == StatutDossier.RDV_VISITE_PLANIFIE:
            if rec.mode_intervention == ModeIntervention.RETOUR_USINE:
                return StatutDossier.BON_RETOUR_EMIS
            return StatutDossier.ATTENTE_ACCORD_DEVIS if rec.contient_lignes_payantes else StatutDossier.CLOTURE_LIVRE
        if cur == StatutDossier.RECU_USINE:
            return StatutDossier.ATTENTE_ACCORD_DEVIS if rec.contient_lignes_payantes else StatutDossier.CLOTURE_LIVRE
        if cur in (StatutDossier.ATTENTE_ACCORD_DEVIS, StatutDossier.REPARE):
            return StatutDossier.CLOTURE_LIVRE
    if cur == StatutDossier.EN_DIAGNOSTIC:
        return StatutDossier.ATTENTE_ACCORD_DEVIS if rec.contient_lignes_payantes else StatutDossier.EN_REPARATION
    if cur == StatutDossier.EN_REPARATION:
        return StatutDossier.REPARE
    if cur == StatutDossier.VISITE_EFFECTUEE:
        return (
            StatutDossier.BON_RETOUR_EMIS
            if rec.mode_intervention == ModeIntervention.RETOUR_USINE
            else StatutDossier.CLOTURE_LIVRE
        )
    suivants = TRANSITIONS_AUTORISEES.get(cur, [])
    return suivants[0] if suivants else None


class DialogRegularisationSAV(QDialog):
    """Dialogue de complément / régularisation tracée des saisies manquantes d'un dossier SAV."""

    def __init__(
        self,
        db: SAVDatabase,
        reclamation: SAVReclamation,
        utilisateur: str,
        role: RoleUtilisateur,
        user: Optional[SAVUtilisateur] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.db = db
        self.reclamation = reclamation
        self.utilisateur = utilisateur
        self.role = role
        self.user = user
        self.reclamation_maj: Optional[SAVReclamation] = None

        self.setWindowTitle(f"Compléter / Régulariser — {reclamation.numero_dossier}")
        self.resize(640, 600)

        locks = (
            db.statut_verrou_techniciens(reclamation.id_reclamation, reclamation=reclamation)
            if reclamation.id_reclamation is not None
            else {
                "domicile_verrouille": False,
                "domicile_rattrapage": False,
                "atelier_verrouille": False,
                "atelier_rattrapage": False,
                "motif_domicile": "",
                "motif_atelier": "",
            }
        )
        self._locks = locks
        self._can_override = (
            (
                utilisateur_a_permission(user, "remise:derogation")
                or utilisateur_a_permission(user, "reclamation:reouvrir")
                or utilisateur_a_permission(user, "reclamation:annuler")
            )
            if user is not None
            else (role in ROLES_DEROGATION)
        )

        root = QVBoxLayout(self)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        container = QWidget()
        lay = QVBoxLayout(container)

        # 1. Panne, Fournisseur & Diagnostic par ligne d'article
        grp_lignes = QGroupBox("1. Description de la panne, fournisseur & diagnostic technique")
        vl_lig = QVBoxLayout(grp_lignes)
        fournisseurs_connus = db.lister_fournisseurs_connus()
        self._ligne_editors: list[tuple[int, QTextEdit, QTextEdit, Optional[QComboBox], QComboBox]] = []
        for idx, lig in enumerate(reclamation.lignes, start=1):
            if lig.id_ligne is None:
                continue
            titre = f"Article {idx} : {lig.designation}"
            if lig.est_partie_libre and lig.libelle_partie:
                titre += f" [{lig.libelle_partie}]"
            lbl = QLabel(f"<b>{titre}</b>")
            vl_lig.addWidget(lbl)
            f_l = QFormLayout()
            cmb_gar: Optional[QComboBox] = None
            if lig.type_ligne == TypeLigne.ARTICLE_ERP:
                cmb_gar = QComboBox()
                cmb_gar.addItem("SOUS_GARANTIE (Gratuit)", TypeGarantie.SOUS_GARANTIE)
                cmb_gar.addItem("HORS_GARANTIE (Payant — autorise un Devis SAV)", TypeGarantie.HORS_GARANTIE)
                idx_g = cmb_gar.findData(lig.type_garantie_retenu)
                if idx_g >= 0:
                    cmb_gar.setCurrentIndex(idx_g)
                f_l.addRow("Prise en charge :", cmb_gar)
            else:
                f_l.addRow("Prise en charge :", QLabel("EXTERNE_PAYANT (verrouillé — article hors ERP)"))
            cmb_fourn = QComboBox()
            cmb_fourn.setEditable(True)
            cmb_fourn.addItem("")
            for f_nom in fournisseurs_connus:
                cmb_fourn.addItem(f_nom)
            cmb_fourn.setCurrentText(lig.fournisseur or "")
            le_f = cmb_fourn.lineEdit()
            if le_f is not None:
                le_f.setPlaceholderText("Saisir ou choisir un fournisseur (si absent de Polysoft)...")
            f_l.addRow("Fournisseur :", cmb_fourn)
            txt_panne = QTextEdit()
            txt_panne.setMaximumHeight(65)
            txt_panne.setPlaceholderText("Décrivez la panne ou le défaut constaté...")
            txt_panne.setPlainText(lig.description_panne or "")
            txt_diag = QTextEdit()
            txt_diag.setMaximumHeight(55)
            txt_diag.setPlaceholderText("Diagnostic technique / observations atelier (optionnel)...")
            txt_diag.setPlainText(lig.diagnostic_technique or "")
            f_l.addRow("Panne signalée :", txt_panne)
            f_l.addRow("Diagnostic :", txt_diag)
            vl_lig.addLayout(f_l)
            self._ligne_editors.append((lig.id_ligne, txt_panne, txt_diag, cmb_gar, cmb_fourn))
        lay.addWidget(grp_lignes)

        # 2. Transport sur document actif (BE- / BR-)
        self._doc_transport: Optional[SAVDocument] = None
        if reclamation.id_reclamation is not None:
            self._doc_transport = (
                db.get_document_actif(reclamation.id_reclamation, TypeDocument.BL_REPARATION)
                or db.get_document_actif(reclamation.id_reclamation, TypeDocument.BON_RETOUR)
                or db.get_document_actif(reclamation.id_reclamation, TypeDocument.BON_ENLEVEMENT)
                or db.get_dernier_document_historique(reclamation.id_reclamation, TypeDocument.BON_RETOUR)
            )
        self.cmb_chauf: Optional[QComboBox] = None
        self.cmb_cam: Optional[QComboBox] = None
        if self._doc_transport is not None:
            grp_tr = QGroupBox(f"2. Transport sur document actif ({self._doc_transport.numero_document})")
            f_tr = QFormLayout(grp_tr)
            self.cmb_chauf = QComboBox()
            self.cmb_chauf.setEditable(True)
            self.cmb_chauf.addItem("")
            vus_c: set[str] = set()
            for ch in db.lister_chauffeurs():
                nom = str(ch["nom_complet"]).strip()
                if nom and nom.lower() not in vus_c:
                    self.cmb_chauf.addItem(nom)
                    vus_c.add(nom.lower())
            for ag in db.lister_agents(profil="DOMICILE"):
                nom = ag.nom_complet.strip()
                if nom and nom.lower() not in vus_c:
                    self.cmb_chauf.addItem(nom)
                    vus_c.add(nom.lower())
            if self._doc_transport.chauffeur:
                self.cmb_chauf.setCurrentText(self._doc_transport.chauffeur)

            self.cmb_cam = QComboBox()
            self.cmb_cam.setEditable(True)
            self.cmb_cam.addItem("")
            for cm in db.lister_camions():
                lbl_c = f"{cm['matricule']} ({cm['libelle']})" if cm.get("libelle") else str(cm["matricule"])
                self.cmb_cam.addItem(lbl_c)
            if self._doc_transport.camion:
                self.cmb_cam.setCurrentText(self._doc_transport.camion)

            f_tr.addRow("Chauffeur :", self.cmb_chauf)
            f_tr.addRow("Camion / Matricule :", self.cmb_cam)
            lay.addWidget(grp_tr)

        # 3. Techniciens (complément si vide ou déblocage Responsable SAV / Admin)
        grp_tech = QGroupBox("3. Techniciens (complément si manquant ou déblocage Responsable SAV)")
        f_t = QFormLayout(grp_tech)
        self.cmb_dom = QComboBox()
        self.cmb_dom.addItem("Non affecté", None)
        for ag in db.lister_agents(profil="DOMICILE"):
            tag = "Domicile/Usine" if ag.profil_technicien == "POLYVALENT" else "Domicile"
            self.cmb_dom.addItem(f"{ag.nom_complet} [{tag}]", ag.id_agent)
        self._select_agent(self.cmb_dom, reclamation.id_agent_affecte)

        self.cmb_us = QComboBox()
        self.cmb_us.addItem("Non affecté", None)
        for ag in db.lister_agents(profil="USINE"):
            tag = "Domicile/Usine" if ag.profil_technicien == "POLYVALENT" else "Usine"
            self.cmb_us.addItem(f"{ag.nom_complet} [{tag}]", ag.id_agent)
        self._select_agent(self.cmb_us, reclamation.id_agent_atelier)

        dom_tag = (
            "🔒 Verrouillé"
            if locks["domicile_verrouille"]
            else ("⚠ Manquant — rattrapage unique" if locks["domicile_rattrapage"] else "Modifiable")
        )
        at_tag = (
            "🔒 Verrouillé"
            if locks["atelier_verrouille"]
            else ("⚠ Manquant — rattrapage unique" if locks["atelier_rattrapage"] else "Modifiable")
        )
        f_t.addRow(f"Visite domicile ({dom_tag}) :", self.cmb_dom)
        f_t.addRow(f"Usine / atelier ({at_tag}) :", self.cmb_us)

        self.chk_debloquer = QCheckBox(
            "Débloquer exceptionnellement un technicien verrouillé (Responsable SAV / Admin — motif obligatoire)"
        )
        has_any_lock = bool(locks["domicile_verrouille"] or locks["atelier_verrouille"])
        self.chk_debloquer.setVisible(has_any_lock and self._can_override)
        self.chk_debloquer.toggled.connect(self._sync_tech_enabled)
        f_t.addRow("", self.chk_debloquer)
        lay.addWidget(grp_tech)

        # 3b. Date réelle de passage du technicien (visite à domicile)
        rdv_vis_existant = next(
            (r for r in reversed(reclamation.rendez_vous) if r.type_rdv == TypeRdv.VISITE),
            None,
        )
        dt_reelle_actuelle = getattr(rdv_vis_existant, "date_passage_reelle", None) if rdv_vis_existant else None
        visite_concernee = (
            rdv_vis_existant is not None
            or reclamation.mode_intervention == ModeIntervention.VISITE_DOMICILE
            or bool(locks["domicile_verrouille"] or locks["domicile_rattrapage"])
        )
        self.chk_maj_date_visite: Optional[QCheckBox] = None
        self.dt_visite_reelle_reg: Optional[QDateTimeEdit] = None
        if visite_concernee:
            grp_vis_dt = QGroupBox("3b. Date / heure réelle de passage du technicien (visite à domicile)")
            f_vdt = QFormLayout(grp_vis_dt)
            self.chk_maj_date_visite = QCheckBox(
                "Corriger la date réelle de passage"
                if dt_reelle_actuelle is not None
                else "Renseigner la date réelle de passage (manquante)"
            )
            self.chk_maj_date_visite.setChecked(False)
            self.dt_visite_reelle_reg = QDateTimeEdit(
                QDateTime.fromSecsSinceEpoch(int(dt_reelle_actuelle.timestamp()))
                if dt_reelle_actuelle is not None
                else QDateTime.currentDateTime()
            )
            self.dt_visite_reelle_reg.setDisplayFormat("dd/MM/yyyy HH:mm")
            self.dt_visite_reelle_reg.setCalendarPopup(True)
            self.dt_visite_reelle_reg.setEnabled(False)
            self.chk_maj_date_visite.toggled.connect(self.dt_visite_reelle_reg.setEnabled)
            if dt_reelle_actuelle is not None:
                lbl_cur_dt = QLabel(f"Actuelle : {dt_reelle_actuelle.strftime('%d/%m/%Y à %H:%M')}")
                f_vdt.addRow("Enregistrée :", lbl_cur_dt)
            f_vdt.addRow("", self.chk_maj_date_visite)
            f_vdt.addRow("Date / heure réelle :", self.dt_visite_reelle_reg)
            lay.addWidget(grp_vis_dt)

        # 4. Motif de régularisation
        f_m = QFormLayout()
        self.txt_motif = QLineEdit()
        self.txt_motif.setPlaceholderText(
            "Motif obligatoire (dossier déjà clôturé/livré — ex : erreur chauffeur/camion BL-SAV-)"
            if reclamation.statut_global == StatutDossier.CLOTURE_LIVRE
            else "Motif (obligatoire en cas de déblocage d'un champ verrouillé)"
        )
        f_m.addRow("Motif :", self.txt_motif)
        lay.addLayout(f_m)

        lay.addStretch()
        scroll.setWidget(container)
        root.addWidget(scroll, 1)

        btns = QHBoxLayout()
        btns.addStretch()
        btn_cancel = QPushButton("Annuler")
        btn_cancel.setProperty("secondary", True)
        btn_cancel.clicked.connect(self.reject)
        btn_save = QPushButton("✓ Enregistrer la régularisation")
        btn_save.clicked.connect(self._save)
        btns.addWidget(btn_cancel)
        btns.addWidget(btn_save)
        root.addLayout(btns)

        self._sync_tech_enabled()

    def _select_agent(self, combo: QComboBox, agent_id: Optional[int]) -> None:
        if agent_id is None:
            return
        idx = combo.findData(agent_id)
        if idx < 0:
            for ag in self.db.lister_agents(actifs_seulement=False):
                if ag.id_agent == agent_id:
                    combo.addItem(f"{ag.nom_complet} (archivé)", ag.id_agent)
                    idx = combo.findData(agent_id)
                    break
        if idx >= 0:
            combo.setCurrentIndex(idx)

    def _sync_tech_enabled(self) -> None:
        override = self.chk_debloquer.isChecked() and self._can_override
        self.cmb_dom.setEnabled((not self._locks["domicile_verrouille"]) or override)
        self.cmb_us.setEnabled((not self._locks["atelier_verrouille"]) or override)

    def _save(self) -> None:
        if self.reclamation.id_reclamation is None:
            return
        lignes_maj = []
        for lid, txt_p, txt_d, cmb_g, cmb_f in self._ligne_editors:
            entry: dict = {
                "id_ligne": lid,
                "description_panne": txt_p.toPlainText().strip(),
                "diagnostic_technique": txt_d.toPlainText().strip(),
                "fournisseur": cmb_f.currentText().strip(),
            }
            if cmb_g is not None:
                entry["type_garantie_retenu"] = cmb_g.currentData()
            lignes_maj.append(entry)
        doc_tr = None
        if self._doc_transport is not None and self._doc_transport.id_document is not None:
            doc_tr = {
                "id_document": self._doc_transport.id_document,
                "chauffeur": self.cmb_chauf.currentText().strip() if self.cmb_chauf else "",
                "camion": self.cmb_cam.currentText().strip() if self.cmb_cam else "",
            }
        id_dom = self.cmb_dom.currentData() if self.cmb_dom.isEnabled() else None
        id_us = self.cmb_us.currentData() if self.cmb_us.isEnabled() else None
        dt_passage_maj: Optional[datetime] = None
        if (
            self.chk_maj_date_visite is not None
            and self.dt_visite_reelle_reg is not None
            and self.chk_maj_date_visite.isChecked()
        ):
            dt_passage_maj = datetime.fromtimestamp(self.dt_visite_reelle_reg.dateTime().toSecsSinceEpoch())
        try:
            self.reclamation_maj = self.db.regulariser_dossier(
                id_reclamation=self.reclamation.id_reclamation,
                utilisateur=self.utilisateur,
                role=self.role,
                row_version=self.reclamation.row_version,
                motif=self.txt_motif.text().strip() or None,
                lignes_maj=lignes_maj,
                doc_transport_maj=doc_tr,
                id_agent_affecte=id_dom,
                id_agent_atelier=id_us,
                debloquer_techniciens=self.chk_debloquer.isChecked(),
                date_passage_reelle=dt_passage_maj,
            )
            self.accept()
        except (OptimisticLockError, WorkflowError, ValueError) as exc:
            QMessageBox.warning(self, "Régularisation refusée", str(exc))


class _DialogClotureRapideBL(QDialog):
    """Dialogue de confirmation et saisie Chauffeur / Camion pour la clôture rapide."""

    cmb_chauffeur: QComboBox
    cmb_camion: QComboBox
    txt_motif_derog: QLineEdit
    txt_comment: QLineEdit


class WizardTransitionStatut(QWizard):
    """Assistant 2 étapes pour faire évoluer le statut d'un dossier SAV en toute sécurité."""

    def __init__(
        self,
        db: SAVDatabase,
        reclamation: SAVReclamation,
        utilisateur: str,
        role: RoleUtilisateur,
        parent: Optional[QWidget] = None,
        user: Optional[SAVUtilisateur] = None,
    ) -> None:
        super().__init__(parent)
        self.db = db
        self.reclamation = reclamation
        self.utilisateur = utilisateur
        self.role = role
        self.user = user
        self.reclamation_maj: Optional[SAVReclamation] = None
        self.pdf_pc_genere: Optional[Path] = None
        self.pdf_visite_genere: Optional[Path] = None
        self.pdf_be_genere: Optional[Path] = None
        self.pdf_br_genere: Optional[Path] = None
        self.pdf_bl_genere: Optional[Path] = None
        self.demander_nouveau_sav_bc: bool = False
        self._domicile_verrouille: bool = False
        self._domicile_rattrapage: bool = False
        self._atelier_verrouille: bool = False
        self._atelier_rattrapage: bool = False
        self._parcours_simplifie: bool = self.db.est_parcours_simplifie()

        titre_suffix = " [Parcours simplifié]" if self._parcours_simplifie else ""
        self.setWindowTitle(f"Transition de Statut — {reclamation.numero_dossier}{titre_suffix}")
        self.setWizardStyle(QWizard.WizardStyle.ModernStyle)
        self.setOption(QWizard.WizardOption.NoBackButtonOnStartPage, True)
        self.setButtonText(QWizard.WizardButton.BackButton, "← Précédent")
        self.setButtonText(QWizard.WizardButton.NextButton, "Suivant →")
        self.setButtonText(QWizard.WizardButton.FinishButton, "✓ Appliquer la transition")
        self.setButtonText(QWizard.WizardButton.CancelButton, "Annuler")
        self.resize(780, 640)

        self.addPage(self._build_page_1())
        self.addPage(self._build_page_2())
        self.currentIdChanged.connect(lambda pid: self._render_recap() if pid == 1 else None)

    def _has_perm(self, action: str) -> bool:
        if self.user is not None:
            return utilisateur_a_permission(self.user, action)
        return verifier_permission(self.role, action)

    def _build_page_1(self) -> QWizardPage:
        page = QWizardPage()
        page.setTitle(f"Étape 1/2 — Dossier {self.reclamation.numero_dossier}")
        page.setSubTitle(
            f"Client : {self.reclamation.client.nom_raison_sociale}  |  Statut actuel : {self.reclamation.statut_global.value}"
        )
        lay = QVBoxLayout(page)

        form = QFormLayout()
        self.cmb_cible = QComboBox()
        self._populate_cmb_cible()

        self.cmb_cible.currentIndexChanged.connect(self._update_contextual_fields)
        form.addRow("Nouveau statut * :", self.cmb_cible)

        self.lbl_agent_domicile = QLabel("Technicien visite domicile :")
        hl_ag = QHBoxLayout()
        self.cmb_agent = QComboBox()
        self.btn_new_ag = QPushButton("+ Nouveau")
        self.btn_new_ag.setProperty("secondary", True)
        self.btn_new_ag.clicked.connect(lambda: self._quick_add_agent("DOMICILE"))
        hl_ag.addWidget(self.cmb_agent, 1)
        hl_ag.addWidget(self.btn_new_ag)
        form.addRow(self.lbl_agent_domicile, hl_ag)

        self.lbl_agent_atelier = QLabel("Technicien usine / atelier :")
        self.w_agent_atelier = QWidget()
        hl_at = QHBoxLayout(self.w_agent_atelier)
        hl_at.setContentsMargins(0, 0, 0, 0)
        self.cmb_agent_atelier = QComboBox()
        self.btn_new_at = QPushButton("+ Nouveau")
        self.btn_new_at.setProperty("secondary", True)
        self.btn_new_at.clicked.connect(lambda: self._quick_add_agent("USINE"))
        hl_at.addWidget(self.cmb_agent_atelier, 1)
        hl_at.addWidget(self.btn_new_at)
        form.addRow(self.lbl_agent_atelier, self.w_agent_atelier)

        self._refresh_agents_lock_state(reload_combos=True)
        self.cmb_agent.currentIndexChanged.connect(self._sync_chauffeur_from_domicile_tech)
        self.cmb_agent.currentIndexChanged.connect(self._ajuster_creneau_libre)
        lay.addLayout(form)

        # Barre d'actions intégrées dans le Wizard (2 lignes propres : Opérations + Documents)
        grp_ops = QGroupBox("Opérations & Documents du dossier")
        vl_ops = QVBoxLayout(grp_ops)
        hl_ops1 = QHBoxLayout()
        hl_ops2 = QHBoxLayout()

        btn_rdv = QPushButton("RDV & Audio")
        btn_rdv.setProperty("secondary", True)
        btn_rdv.clicked.connect(self._open_rdv)
        hl_ops1.addWidget(btn_rdv)

        btn_hist = QPushButton("📜 Historique")
        btn_hist.setProperty("secondary", True)
        btn_hist.clicked.connect(lambda: DialogHistoriqueClientBC(self.db, self.reclamation, parent=self).exec())
        hl_ops1.addWidget(btn_hist)

        nb_photos = sum(1 for p in self.reclamation.pieces_jointes if p.type_piece in IMAGE_TYPES)
        self.btn_photos = QPushButton(f"🖼 Photos ({nb_photos})")
        self.btn_photos.setProperty("secondary", True)
        self.btn_photos.clicked.connect(self._open_photos)
        hl_ops1.addWidget(self.btn_photos)

        btn_pieces = QPushButton("🔩 Pièces atelier")
        btn_pieces.setProperty("secondary", True)
        btn_pieces.clicked.connect(lambda: DialogPiecesAtelier(self.db, self.reclamation, parent=self).exec())
        hl_ops1.addWidget(btn_pieces)

        btn_wa = QPushButton("💬 WhatsApp")
        btn_wa.setProperty("secondary", True)
        btn_wa.clicked.connect(self._open_whatsapp_client)
        hl_ops1.addWidget(btn_wa)

        self.btn_regulariser = QPushButton("✎ Compléter / Régulariser")
        self.btn_regulariser.setProperty("secondary", True)
        self.btn_regulariser.clicked.connect(self._open_regularisation)
        peut_reg_cloture = (
            self._has_perm("reclamation:reouvrir")
            or self._has_perm("reclamation:annuler")
            or self._has_perm("remise:derogation")
            or self.role in ROLES_DEROGATION
        )
        if self.reclamation.statut_global == StatutDossier.ANNULE:
            self.btn_regulariser.setEnabled(False)
            self.btn_regulariser.setToolTip("Impossible de régulariser un dossier annulé.")
        elif self.reclamation.statut_global == StatutDossier.CLOTURE_LIVRE and not peut_reg_cloture:
            self.btn_regulariser.setEnabled(False)
            self.btn_regulariser.setToolTip(
                "Seul un Responsable SAV ou Administrateur peut régulariser un dossier déjà clôturé/livré."
            )
        elif self.reclamation.statut_global == StatutDossier.CLOTURE_LIVRE:
            self.btn_regulariser.setToolTip(
                "Régulariser / corriger le dossier livré (chauffeur, camion BL-SAV-, remarques — motif obligatoire)."
            )
        hl_ops1.addWidget(self.btn_regulariser)

        self.btn_cloture_rapide = QPushButton("⚡ Clôturer & BL-SAV-")
        self.btn_cloture_rapide.setToolTip(
            "Clôture rapide 1-clic (Option C) : enchaîne les étapes techniques jusqu'à CLOTURE_LIVRE "
            "et génère le Bon de Livraison BL-SAV- (verrou RG-30 vérifié)."
        )
        self.btn_cloture_rapide.clicked.connect(self._executer_cloture_rapide)
        if self.reclamation.statut_global in STATUTS_FINAUX or not self._has_perm("document:bl_reparation"):
            self.btn_cloture_rapide.setEnabled(False)
        hl_ops1.addWidget(self.btn_cloture_rapide)

        self.lbl_garantie_badge = QLabel("")
        hl_ops1.addWidget(self.lbl_garantie_badge)
        hl_ops1.addStretch()

        self.btn_pc_pdf = QPushButton("📋 Accusé PC-SAV-")
        self.btn_pc_pdf.setProperty("secondary", True)
        self.btn_pc_pdf.clicked.connect(lambda: self._emit_and_preview_pdf(TypeDocument.FICHE_PRISE_EN_CHARGE))
        hl_ops2.addWidget(self.btn_pc_pdf)

        self.btn_vis_pdf = QPushButton("🏠 Fiche Visite")
        self.btn_vis_pdf.setProperty("secondary", True)
        self.btn_vis_pdf.clicked.connect(self._preview_fiche_visite)
        hl_ops2.addWidget(self.btn_vis_pdf)

        self.btn_devis = QPushButton("📄 Devis & Règlements")
        self.btn_devis.setProperty("secondary", True)
        self.btn_devis.clicked.connect(self._open_devis)
        hl_ops2.addWidget(self.btn_devis)

        self.btn_be_pdf: Optional[QPushButton] = None
        self.btn_br_pdf: Optional[QPushButton] = None
        self.btn_bl_pdf: Optional[QPushButton] = None

        if self._has_perm("document:bon_retour"):
            self.btn_be_pdf = QPushButton("🚚 PDF BE-")
            self.btn_be_pdf.setProperty("secondary", True)
            self.btn_be_pdf.clicked.connect(lambda: self._emit_and_preview_pdf(TypeDocument.BON_ENLEVEMENT))
            hl_ops2.addWidget(self.btn_be_pdf)

            self.btn_br_pdf = QPushButton("PDF BR-")
            self.btn_br_pdf.setProperty("secondary", True)
            self.btn_br_pdf.clicked.connect(lambda: self._emit_and_preview_pdf(TypeDocument.BON_RETOUR))
            hl_ops2.addWidget(self.btn_br_pdf)

        if self._has_perm("document:bl_reparation") or self._has_perm("document:bon_retour"):
            self.btn_bl_pdf = QPushButton("✅ PDF BL-SAV-")
            self.btn_bl_pdf.setProperty("secondary", True)
            self.btn_bl_pdf.clicked.connect(lambda: self._emit_and_preview_pdf(TypeDocument.BL_REPARATION))
            hl_ops2.addWidget(self.btn_bl_pdf)

        btn_qr_pdf = QPushButton("Étiquette QR")
        btn_qr_pdf.setProperty("secondary", True)
        btn_qr_pdf.clicked.connect(self._preview_qr)
        hl_ops2.addWidget(btn_qr_pdf)

        if self.reclamation.statut_global == StatutDossier.CLOTURE_LIVRE:
            btn_new_sav = QPushButton("🔁 Nouveau SAV (même BC)")
            btn_new_sav.setProperty("secondary", True)
            btn_new_sav.clicked.connect(self._trigger_nouveau_sav_bc)
            hl_ops2.addWidget(btn_new_sav)

        hl_ops2.addStretch()
        vl_ops.addLayout(hl_ops1)
        vl_ops.addLayout(hl_ops2)
        lay.addWidget(grp_ops)

        # Panneau contextuel RDV
        self.grp_rdv = QGroupBox("Planification du rendez-vous (optionnel)")
        f_rdv = QFormLayout(self.grp_rdv)
        self.chk_create_rdv = QCheckBox("Enregistrer ce créneau dans l'agenda (contrôle conflit RG-26)")
        self.chk_create_rdv.setChecked(True)
        self.chk_print_fiche_visite = QCheckBox("Générer & ouvrir l'aperçu PDF de la Fiche de Visite à Domicile")
        self.chk_print_fiche_visite.setChecked(True)
        now_qt = QDateTime.currentDateTime()
        self.dt_rdv_debut = QDateTimeEdit(now_qt.addSecs(2 * 3600))
        self.dt_rdv_fin = QDateTimeEdit(now_qt.addSecs(4 * 3600))
        f_rdv.addRow("", self.chk_create_rdv)
        f_rdv.addRow("", self.chk_print_fiche_visite)
        f_rdv.addRow("Début :", self.dt_rdv_debut)
        f_rdv.addRow("Fin :", self.dt_rdv_fin)
        self.txt_liv_rdv_chauffeur = self._make_chauffeur_combo()
        self.txt_liv_rdv_camion = self._make_camion_combo()
        self.w_liv_rdv_transport = QWidget()
        hl_liv_tr = self._make_transport_row(self.txt_liv_rdv_chauffeur, self.txt_liv_rdv_camion)
        hl_liv_tr.setContentsMargins(0, 0, 0, 0)
        self.w_liv_rdv_transport.setLayout(hl_liv_tr)
        self.lbl_liv_rdv_transport = QLabel("Chauffeur / Camion (Livraison) :")
        f_rdv.addRow(self.lbl_liv_rdv_transport, self.w_liv_rdv_transport)
        self.lbl_liv_rdv_transport.setVisible(False)
        self.w_liv_rdv_transport.setVisible(False)
        lay.addWidget(self.grp_rdv)

        # Panneau contextuel Issue immédiate de la visite client (avant fermeture du Wizard)
        self.grp_visite_issue = QGroupBox("Visite effectuée — Date réelle de passage & issue immédiate")
        f_vis = QFormLayout(self.grp_visite_issue)
        rdv_vis_cur = next(
            (r for r in reversed(self.reclamation.rendez_vous) if r.type_rdv == TypeRdv.VISITE),
            None,
        )
        dt_vis_init = getattr(rdv_vis_cur, "date_passage_reelle", None) if rdv_vis_cur else None
        self.dt_visite_reelle = QDateTimeEdit(
            QDateTime.fromSecsSinceEpoch(int(dt_vis_init.timestamp()))
            if dt_vis_init is not None
            else QDateTime.currentDateTime()
        )
        self.dt_visite_reelle.setDisplayFormat("dd/MM/yyyy HH:mm")
        self.dt_visite_reelle.setCalendarPopup(True)
        f_vis.addRow("Date / heure réelle de passage * :", self.dt_visite_reelle)

        self.cmb_visite_issue = QComboBox()
        self._populate_visite_issue()
        self.cmb_visite_issue.currentIndexChanged.connect(self._update_contextual_fields)
        f_vis.addRow("Action immédiate * :", self.cmb_visite_issue)
        lay.addWidget(self.grp_visite_issue)

        # Panneau contextuel Devis SAV & Décision Client (Création / Révision / Acceptation / Refus)
        self.grp_devis = QGroupBox("Devis SAV & Accord Client (DEV-SAV-)")
        vl_dev = QVBoxLayout(self.grp_devis)
        self.lbl_devis_info = QLabel("")
        self.lbl_devis_info.setWordWrap(True)
        vl_dev.addWidget(self.lbl_devis_info)
        hl_dev_act = QHBoxLayout()
        self.btn_devis_panel_open = QPushButton("📄 Créer / Ouvrir le Devis")
        self.btn_devis_panel_open.clicked.connect(self._open_devis)
        hl_dev_act.addWidget(self.btn_devis_panel_open)

        self.btn_devis_pdf = QPushButton("🖨️ PDF Devis")
        self.btn_devis_pdf.setProperty("secondary", True)
        self.btn_devis_pdf.clicked.connect(self._preview_devis_actif)
        hl_dev_act.addWidget(self.btn_devis_pdf)

        self.btn_devis_accepter = QPushButton("✅ Accepter le devis")
        self.btn_devis_accepter.clicked.connect(lambda: self._decider_devis(StatutDocument.ACCEPTE))
        hl_dev_act.addWidget(self.btn_devis_accepter)

        self.btn_devis_refuser = QPushButton("❌ Refuser le devis")
        self.btn_devis_refuser.setProperty("secondary", True)
        self.btn_devis_refuser.clicked.connect(lambda: self._decider_devis(StatutDocument.REFUSE))
        hl_dev_act.addWidget(self.btn_devis_refuser)

        hl_dev_act.addStretch()
        vl_dev.addLayout(hl_dev_act)
        lay.addWidget(self.grp_devis)

        # Panneau contextuel Bon d'Enlèvement (BE-)
        self.grp_be = QGroupBox("Bon d'Enlèvement SAV (BE-)")
        f_be = QFormLayout(self.grp_be)
        self.chk_emit_be = QCheckBox("Générer & ouvrir l'aperçu PDF du Bon d'Enlèvement (BE-)")
        self.chk_emit_be.setChecked(True)
        f_be.addRow("", self.chk_emit_be)
        self.txt_be_chauffeur = self._make_chauffeur_combo()
        self.txt_be_camion = self._make_camion_combo()
        hl_tr_be = self._make_transport_row(self.txt_be_chauffeur, self.txt_be_camion)
        f_be.addRow("Chauffeur / Camion :", hl_tr_be)
        lay.addWidget(self.grp_be)

        # Panneau contextuel Bon de Retour (pas de date de retour prévisionnelle à l'émission du BR-)
        self.grp_br = QGroupBox("Bon de Retour pour Réparation (BR-)")
        f_br = QFormLayout(self.grp_br)
        self.chk_emit_br = QCheckBox("Générer & ouvrir l'aperçu PDF du Bon de Retour (BR-)")
        self.chk_emit_br.setChecked(True)
        f_br.addRow("", self.chk_emit_br)
        self.txt_br_chauffeur = self._make_chauffeur_combo()
        self.txt_br_camion = self._make_camion_combo()
        hl_tr_br = self._make_transport_row(self.txt_br_chauffeur, self.txt_br_camion)
        f_br.addRow("Chauffeur / Camion :", hl_tr_br)
        lay.addWidget(self.grp_br)

        # Panneau contextuel Clôture / RG-30 & Bon de Livraison (BL-SAV-)
        self.grp_cloture = QGroupBox("Clôture & Bon de Livraison de Réparation (BL-SAV-)")
        vl_cl = QVBoxLayout(self.grp_cloture)
        ok_rem, msg_rem = self.reclamation.peut_remettre_article()
        self.lbl_rg30 = QLabel(("✅ " if ok_rem else "⚠ ") + msg_rem)
        self.lbl_rg30.setWordWrap(True)
        vl_cl.addWidget(self.lbl_rg30)
        self.chk_derog_remise = QCheckBox("Accorder une dérogation de remise Responsable SAV (RG-30)")
        self.chk_derog_remise.setVisible(not ok_rem and self._has_perm("remise:derogation"))
        vl_cl.addWidget(self.chk_derog_remise)
        self.chk_emit_bl = QCheckBox("Émettre & ouvrir l'aperçu PDF du Bon de Livraison (BL-SAV-)")
        self.chk_emit_bl.setChecked(True)
        vl_cl.addWidget(self.chk_emit_bl)
        vl_cl.addWidget(QLabel("Chauffeur / Camion (BL-SAV-) :"))
        self.txt_bl_chauffeur = self._make_chauffeur_combo()
        self.txt_bl_camion = self._make_camion_combo()
        hl_tr_bl = self._make_transport_row(self.txt_bl_chauffeur, self.txt_bl_camion)
        vl_cl.addLayout(hl_tr_bl)
        self._prefill_livraison_transport()
        lay.addWidget(self.grp_cloture)

        # Motif & Commentaire
        f_com = QFormLayout()
        self.txt_motif = QLineEdit()
        self.txt_motif.setPlaceholderText("Obligatoire pour Annulation (RG-25), Réouverture (RG-24) ou Retour usine depuis EN_REPARATION")
        self.txt_comment = QTextEdit()
        self.txt_comment.setMaximumHeight(85)
        self.txt_comment.setPlaceholderText("Commentaire technique / note de suivi (journalisé dans l'historique)...")
        f_com.addRow("Motif :", self.txt_motif)
        f_com.addRow("Commentaire :", self.txt_comment)
        lay.addLayout(f_com)

        self._refresh_devis_ui()
        self._update_contextual_fields()
        self._refresh_pdf_buttons_state()
        return page

    def _build_page_2(self) -> QWizardPage:
        page = QWizardPage()
        page.setTitle("Étape 2/2 — Confirmation de la Transition")
        page.setSubTitle("Vérifiez l'opération avant validation définitive.")
        lay = QVBoxLayout(page)
        self.txt_recap = QTextEdit()
        self.txt_recap.setReadOnly(True)
        lay.addWidget(self.txt_recap, 1)
        return page

    def _nom_agent_domicile_selectionne(self) -> str:
        ag_id = self.cmb_agent.currentData() if hasattr(self, "cmb_agent") else self.reclamation.id_agent_affecte
        if ag_id is None:
            return ""
        for ag in self.db.lister_agents(actifs_seulement=False):
            if ag.id_agent == ag_id:
                return ag.nom_complet
        return ""

    def _set_transport_combo_value(self, cmb: QComboBox, value: Optional[str]) -> None:
        val = (value or "").strip()
        if not val:
            return
        idx = cmb.findText(val)
        if idx >= 0:
            cmb.setCurrentIndex(idx)
        else:
            cmb.addItem(val)
            cmb.setCurrentIndex(cmb.count() - 1)
            cmb.setCurrentText(val)

    def _prefill_livraison_transport(self) -> None:
        rdvs = list(self.reclamation.rendez_vous or [])
        chauffeur = ""
        camion = ""
        for wanted_type in (TypeRdv.LIVRAISON, TypeRdv.ENLEVEMENT):
            for rdv in reversed(rdvs):
                if rdv.type_rdv != wanted_type:
                    continue
                if not chauffeur and rdv.chauffeur:
                    chauffeur = rdv.chauffeur.strip()
                if not camion and rdv.camion:
                    camion = rdv.camion.strip()
                if chauffeur and camion:
                    break
            if chauffeur and camion:
                break
        if chauffeur:
            self._set_transport_combo_value(self.txt_liv_rdv_chauffeur, chauffeur)
            self._set_transport_combo_value(self.txt_bl_chauffeur, chauffeur)
        if camion:
            self._set_transport_combo_value(self.txt_liv_rdv_camion, camion)
            self._set_transport_combo_value(self.txt_bl_camion, camion)

    def _sync_chauffeur_from_domicile_tech(self) -> None:
        nom = self._nom_agent_domicile_selectionne()
        if not nom:
            return
        for attr in ("txt_be_chauffeur", "txt_br_chauffeur", "txt_liv_rdv_chauffeur", "txt_bl_chauffeur"):
            cmb: Optional[QComboBox] = getattr(self, attr, None)
            if cmb is None:
                continue
            if cmb.findText(nom) < 0:
                cmb.addItem(nom)
            # Pré-remplir par défaut si vide ou si c'était le précédent technicien domicile
            cur = cmb.currentText().strip()
            if not cur or cur == getattr(self, "_last_auto_chauffeur", ""):
                cmb.setCurrentText(nom)
        self._last_auto_chauffeur = nom

    def _make_chauffeur_combo(self) -> QComboBox:
        cmb = QComboBox()
        cmb.setEditable(True)
        cmb.addItem("")
        vus: set[str] = set()
        for c in self.db.lister_chauffeurs():
            nom = str(c["nom_complet"]).strip()
            if nom and nom.lower() not in vus:
                cmb.addItem(nom)
                vus.add(nom.lower())
        for ag in self.db.lister_agents(profil="DOMICILE"):
            nom = ag.nom_complet.strip()
            if nom and nom.lower() not in vus:
                cmb.addItem(nom)
                vus.add(nom.lower())
        nom_defaut = self._nom_agent_domicile_selectionne()
        if nom_defaut:
            if nom_defaut.lower() not in vus:
                cmb.addItem(nom_defaut)
            cmb.setCurrentText(nom_defaut)
            self._last_auto_chauffeur = nom_defaut
        le = cmb.lineEdit()
        if le:
            le.setPlaceholderText("Chauffeur (par défaut : technicien domicile)")
        return cmb

    def _make_camion_combo(self) -> QComboBox:
        cmb = QComboBox()
        cmb.setEditable(True)
        cmb.addItem("")
        for cm in self.db.lister_camions():
            lbl = f"{cm['matricule']} ({cm['libelle']})" if cm.get("libelle") else str(cm["matricule"])
            cmb.addItem(lbl)
        le = cmb.lineEdit()
        if le:
            le.setPlaceholderText("Camion / Matricule (choisir ou saisir)")
        return cmb

    def _sync_camion_from_chauffeur(self, nom_chauffeur: str, cmb_cam: QComboBox) -> None:
        cam_def = self.db.get_camion_defaut_chauffeur(nom_chauffeur)
        if cam_def:
            if cmb_cam.findText(cam_def) < 0:
                cmb_cam.addItem(cam_def)
            cmb_cam.setCurrentText(cam_def)

    def _make_transport_row(self, cmb_chauf: QComboBox, cmb_cam: QComboBox) -> QHBoxLayout:
        cmb_chauf.currentTextChanged.connect(lambda txt, cm=cmb_cam: self._sync_camion_from_chauffeur(txt, cm))
        if cmb_chauf.currentText().strip() and not cmb_cam.currentText().strip():
            self._sync_camion_from_chauffeur(cmb_chauf.currentText(), cmb_cam)
        hl = QHBoxLayout()
        hl.addWidget(cmb_chauf, 1)
        btn_add_ch = QPushButton("+")
        btn_add_ch.setProperty("secondary", True)
        btn_add_ch.setProperty("compact", True)
        btn_add_ch.setFixedWidth(32)
        btn_add_ch.setToolTip("Ajouter un nouveau chauffeur dans le référentiel")
        btn_add_ch.clicked.connect(lambda: self._quick_add_chauffeur(cmb_chauf))
        hl.addWidget(btn_add_ch)
        hl.addWidget(cmb_cam, 1)
        btn_add_cm = QPushButton("+")
        btn_add_cm.setProperty("secondary", True)
        btn_add_cm.setProperty("compact", True)
        btn_add_cm.setFixedWidth(32)
        btn_add_cm.setToolTip("Ajouter un nouveau camion / matricule dans le référentiel")
        btn_add_cm.clicked.connect(lambda: self._quick_add_camion(cmb_cam))
        hl.addWidget(btn_add_cm)
        return hl

    def _quick_add_chauffeur(self, target: QComboBox) -> None:
        dlg = DialogQuickAddChauffeur(self.db, parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted or not dlg.chauffeur_nom:
            return
        nom_clean = dlg.chauffeur_nom
        for attr in ("txt_be_chauffeur", "txt_br_chauffeur", "txt_liv_rdv_chauffeur", "txt_bl_chauffeur"):
            cmb: Optional[QComboBox] = getattr(self, attr, None)
            if cmb is not None and cmb.findText(nom_clean) < 0:
                cmb.addItem(nom_clean)
        target.setCurrentText(nom_clean)
        if dlg.agent_cree is not None:
            self._reload_agents_combo(select_id=self.cmb_agent.currentData())

    def _quick_add_camion(self, target: QComboBox) -> None:
        dlg = DialogQuickAddCamion(self.db, parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted or not dlg.camion_label:
            return
        mat_clean = dlg.camion_label
        for attr in ("txt_be_camion", "txt_br_camion", "txt_liv_rdv_camion", "txt_bl_camion"):
            cmb: Optional[QComboBox] = getattr(self, attr, None)
            if cmb is not None and cmb.findText(mat_clean) < 0:
                cmb.addItem(mat_clean)
        target.setCurrentText(mat_clean)

    def _refresh_agents_lock_state(self, reload_combos: bool = False) -> None:
        """Verrouille la modification du technicien domicile après son passage et du technicien usine après réparation (avec rattrapage unique si champ resté vide)."""
        if self.reclamation.id_reclamation is not None:
            locks = self.db.statut_verrou_techniciens(self.reclamation.id_reclamation, reclamation=self.reclamation)
        else:
            locks = {
                "domicile_verrouille": False,
                "domicile_rattrapage": False,
                "atelier_verrouille": False,
                "atelier_rattrapage": False,
                "motif_domicile": "",
                "motif_atelier": "",
            }
        self._domicile_verrouille = bool(locks["domicile_verrouille"])
        self._domicile_rattrapage = bool(locks.get("domicile_rattrapage"))
        self._atelier_verrouille = bool(locks["atelier_verrouille"])
        self._atelier_rattrapage = bool(locks.get("atelier_rattrapage"))

        if reload_combos:
            self._reload_agents_combo()

        self.cmb_agent.setEnabled(not self._domicile_verrouille)
        self.btn_new_ag.setEnabled(not self._domicile_verrouille)
        if self._domicile_verrouille:
            self.lbl_agent_domicile.setText("🔒 Technicien visite domicile :")
            self.lbl_agent_domicile.setStyleSheet("")
        elif self._domicile_rattrapage:
            self.lbl_agent_domicile.setText("⚠ Technicien domicile (à compléter) :")
            self.lbl_agent_domicile.setStyleSheet("color: #B45309; font-weight: 600;")
        else:
            self.lbl_agent_domicile.setText("Technicien visite domicile :")
            self.lbl_agent_domicile.setStyleSheet("")
        motif_dom = str(locks["motif_domicile"])
        self.cmb_agent.setToolTip(motif_dom)
        self.btn_new_ag.setToolTip(motif_dom)

        self.cmb_agent_atelier.setEnabled(not self._atelier_verrouille)
        self.btn_new_at.setEnabled(not self._atelier_verrouille)
        if self._atelier_verrouille:
            self.lbl_agent_atelier.setText("🔒 Technicien usine / atelier :")
            self.lbl_agent_atelier.setStyleSheet("")
        elif self._atelier_rattrapage:
            self.lbl_agent_atelier.setText("⚠ Technicien usine (à compléter) :")
            self.lbl_agent_atelier.setStyleSheet("color: #B45309; font-weight: 600;")
        else:
            self.lbl_agent_atelier.setText("Technicien usine / atelier :")
            self.lbl_agent_atelier.setStyleSheet("")
        motif_at = str(locks["motif_atelier"])
        self.cmb_agent_atelier.setToolTip(motif_at)
        self.btn_new_at.setToolTip(motif_at)

    def _ensure_agent_in_combo(self, combo: QComboBox, agent_id: Optional[int]) -> None:
        if agent_id is None:
            return
        idx = combo.findData(agent_id)
        if idx < 0:
            for ag in self.db.lister_agents(actifs_seulement=False):
                if ag.id_agent == agent_id:
                    combo.addItem(f"{ag.nom_complet} (archivé)", ag.id_agent)
                    idx = combo.findData(agent_id)
                    break
        if idx >= 0:
            combo.setCurrentIndex(idx)

    def _reload_agents_combo(
        self,
        select_id: Optional[int] = None,
        select_atelier_id: Optional[int] = None,
    ) -> None:
        self.cmb_agent.clear()
        self.cmb_agent.addItem("Non affecté / Conserver", None)
        for ag in self.db.lister_agents(profil="DOMICILE"):
            tag = " [Domicile/Usine]" if ag.profil_technicien == "POLYVALENT" else " [Domicile]"
            spec = f" ({ag.specialite})" if ag.specialite else ""
            self.cmb_agent.addItem(f"{ag.nom_complet}{spec}{tag}", ag.id_agent)
        target = (
            self.reclamation.id_agent_affecte
            if self._domicile_verrouille
            else (select_id if select_id is not None else self.reclamation.id_agent_affecte)
        )
        self._ensure_agent_in_combo(self.cmb_agent, target)

        self.cmb_agent_atelier.clear()
        self.cmb_agent_atelier.addItem("(Auto usine / Non affecté)", None)
        agents_usine = self.db.lister_agents(profil="USINE")
        first_usine_id: Optional[int] = None
        for ag in agents_usine:
            tag = " [Domicile/Usine]" if ag.profil_technicien == "POLYVALENT" else " [Usine]"
            spec = f" ({ag.specialite})" if ag.specialite else ""
            self.cmb_agent_atelier.addItem(f"{ag.nom_complet}{spec}{tag}", ag.id_agent)
            if first_usine_id is None and ag.profil_technicien == "USINE":
                first_usine_id = ag.id_agent
        if self._atelier_verrouille:
            target_at = self.reclamation.id_agent_atelier
        elif self._atelier_rattrapage:
            target_at = select_atelier_id if select_atelier_id is not None else None
        else:
            target_at = (
                select_atelier_id
                if select_atelier_id is not None
                else (self.reclamation.id_agent_atelier or first_usine_id)
            )
        self._ensure_agent_in_combo(self.cmb_agent_atelier, target_at)

    def _quick_add_agent(self, profil_defaut: str = "POLYVALENT") -> None:
        dlg = DialogQuickAddAgent(self.db, profil_defaut=profil_defaut, parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted or dlg.agent_cree is None:
            return
        ag = dlg.agent_cree
        if ag.profil_technicien == "USINE":
            self._reload_agents_combo(select_atelier_id=ag.id_agent)
        else:
            self._reload_agents_combo(select_id=ag.id_agent)
        if dlg.chauffeur_ajoute:
            for attr in ("txt_be_chauffeur", "txt_br_chauffeur", "txt_liv_rdv_chauffeur", "txt_bl_chauffeur"):
                cmb: Optional[QComboBox] = getattr(self, attr, None)
                if cmb is not None and cmb.findText(dlg.chauffeur_ajoute) < 0:
                    cmb.addItem(dlg.chauffeur_ajoute)

    def _populate_cmb_cible(self, preserve_current: bool = False) -> None:
        prev_st = self.cmb_cible.currentData() if preserve_current else None
        self.cmb_cible.blockSignals(True)
        self.cmb_cible.clear()
        cur = self.reclamation.statut_global
        est_payant = self.reclamation.contient_lignes_payantes
        deja_br_actif = self._doc_actif_local(TypeDocument.BON_RETOUR) is not None
        filtrer_simplifie = self._parcours_simplifie and cur not in (
            StatutDossier.EN_DIAGNOSTIC,
            StatutDossier.EN_REPARATION,
            StatutDossier.ATTENTE_PIECES,
        )
        for nxt in TRANSITIONS_AUTORISEES.get(cur, []):
            if filtrer_simplifie and nxt in STATUTS_MASQUES_PARCOURS_SIMPLIFIE:
                continue
            if nxt == StatutDossier.ATTENTE_ACCORD_DEVIS and not est_payant:
                continue
            if nxt == StatutDossier.ANNULE and not self._has_perm("reclamation:annuler"):
                continue
            if (
                cur in (StatutDossier.EN_REPARATION, StatutDossier.ATTENTE_ACCORD_DEVIS)
                and nxt in (StatutDossier.ENLEVEMENT_PLANIFIE, StatutDossier.BON_RETOUR_EMIS)
                and deja_br_actif
            ):
                continue
            if cur == StatutDossier.RDV_VISITE_PLANIFIE and nxt == StatutDossier.VISITE_EFFECTUEE:
                label = "VISITE_EFFECTUEE (Visite client effectuée)"
            elif cur == StatutDossier.RDV_VISITE_PLANIFIE and nxt == StatutDossier.BON_RETOUR_EMIS:
                label = "BON_RETOUR_EMIS (Retour atelier direct — Créer Bon de Retour BR-)"
            elif cur == StatutDossier.RDV_VISITE_PLANIFIE and nxt == StatutDossier.CLOTURE_LIVRE:
                label = "CLOTURE_LIVRE (Réparé sur place — Clôturer & émettre BL-SAV-)"
            elif cur == StatutDossier.VISITE_EFFECTUEE and nxt == StatutDossier.CLOTURE_LIVRE:
                label = "CLOTURE_LIVRE (Réparé sur place — Clôturer le dossier)"
            elif cur == StatutDossier.VISITE_EFFECTUEE and nxt == StatutDossier.BON_RETOUR_EMIS:
                label = "BON_RETOUR_EMIS (Retour atelier — Créer Bon de Retour BR-)"
            elif cur == StatutDossier.VISITE_EFFECTUEE and nxt == StatutDossier.ENLEVEMENT_PLANIFIE:
                label = "ENLEVEMENT_PLANIFIE (Retour atelier — Enlèvement par camion)"
            elif nxt == StatutDossier.ATTENTE_ACCORD_DEVIS:
                label = "ATTENTE_ACCORD_DEVIS (Émettre un devis et attendre l'accord client)"
            elif cur == StatutDossier.ATTENTE_ACCORD_DEVIS and nxt == StatutDossier.EN_REPARATION:
                label = "EN_REPARATION (Devis accepté par le client → Lancer la réparation)"
            elif cur == StatutDossier.ATTENTE_ACCORD_DEVIS and nxt == StatutDossier.ENLEVEMENT_PLANIFIE:
                label = "ENLEVEMENT_PLANIFIE (Devis accepté → Enlèvement camion vers usine BE-)"
            elif cur == StatutDossier.ATTENTE_ACCORD_DEVIS and nxt == StatutDossier.BON_RETOUR_EMIS:
                label = "BON_RETOUR_EMIS (Devis accepté → Retour usine immédiat BR-)"
            elif cur == StatutDossier.ATTENTE_ACCORD_DEVIS and nxt == StatutDossier.RDV_LIVRAISON_PLANIFIE:
                label = "RDV_LIVRAISON_PLANIFIE (Devis accepté → Planifier la livraison)"
            elif cur == StatutDossier.ATTENTE_ACCORD_DEVIS and nxt == StatutDossier.CLOTURE_LIVRE:
                label = "CLOTURE_LIVRE (Devis accepté & soldé → Clôturer & émettre BL-SAV-)"
            elif cur == StatutDossier.ATTENTE_ACCORD_DEVIS and nxt == StatutDossier.RESTITUTION_SANS_REPARATION:
                label = "RESTITUTION_SANS_REPARATION (Devis refusé / expiré → Restituer en l'état)"
            elif cur == StatutDossier.EN_REPARATION and nxt == StatutDossier.ENLEVEMENT_PLANIFIE:
                label = "ENLEVEMENT_PLANIFIE (Non-conformité sur place → Enlèvement camion usine BE-)"
            elif cur == StatutDossier.EN_REPARATION and nxt == StatutDossier.BON_RETOUR_EMIS:
                label = "BON_RETOUR_EMIS (Non-conformité sur place → Retour usine immédiat BR-)"
            elif cur == StatutDossier.RECU_USINE and nxt == StatutDossier.REPARE:
                label = "REPARE (Réparation rapide usine — Marquer Réparé)"
            elif cur == StatutDossier.RECU_USINE and nxt == StatutDossier.RDV_LIVRAISON_PLANIFIE:
                label = "RDV_LIVRAISON_PLANIFIE (Planifier directement la livraison client)"
            elif cur == StatutDossier.RECU_USINE and nxt == StatutDossier.CLOTURE_LIVRE:
                label = "CLOTURE_LIVRE (Livraison / Clôture directe — Émettre BL-SAV-)"
            elif cur == StatutDossier.REPARE and nxt == StatutDossier.CLOTURE_LIVRE:
                label = "CLOTURE_LIVRE (Remise directe / comptoir — Émettre BL-SAV-)"
            elif cur == StatutDossier.RDV_LIVRAISON_PLANIFIE and nxt == StatutDossier.RDV_LIVRAISON_PLANIFIE:
                label = "RDV_LIVRAISON_PLANIFIE (Client absent — Changer date livraison)"
            elif cur == StatutDossier.RDV_LIVRAISON_PLANIFIE and nxt == StatutDossier.OUVERT:
                continue  # Fusionné dans PRISE_EN_CHARGE
            elif cur == StatutDossier.RDV_LIVRAISON_PLANIFIE and nxt == StatutDossier.PRISE_EN_CHARGE:
                label = "PRISE_EN_CHARGE (Livraison non conforme — Redémarrer le circuit SAV)"
            else:
                label = nxt.value
            self.cmb_cible.addItem(label, nxt)
        if cur == StatutDossier.CLOTURE_LIVRE and self.role in ROLES_REOUVERTURE:
            self.cmb_cible.addItem("PRISE_EN_CHARGE (Réouverture RG-24)", StatutDossier.PRISE_EN_CHARGE)

        target_st = prev_st if prev_st is not None else _statut_suivant_par_defaut(
            self.reclamation, parcours_simplifie=self._parcours_simplifie
        )
        if target_st is not None:
            idx_def = self.cmb_cible.findData(target_st)
            if idx_def >= 0:
                self.cmb_cible.setCurrentIndex(idx_def)
        self.cmb_cible.blockSignals(False)

    def _populate_visite_issue(self, preserve_current: bool = False) -> None:
        prev = self.cmb_visite_issue.currentData() if preserve_current else None
        self.cmb_visite_issue.blockSignals(True)
        self.cmb_visite_issue.clear()
        self.cmb_visite_issue.addItem("✅ Réparé sur place → Clôturer le dossier (CLOTURE_LIVRE + BL-SAV-)", StatutDossier.CLOTURE_LIVRE)
        self.cmb_visite_issue.addItem("📦 Retour atelier → Créer Bon de Retour (BON_RETOUR_EMIS + BR-)", StatutDossier.BON_RETOUR_EMIS)
        self.cmb_visite_issue.addItem("🚚 Retour atelier → Enlèvement par camion (ENLEVEMENT_PLANIFIE + BE-)", StatutDossier.ENLEVEMENT_PLANIFIE)
        if self.reclamation.contient_lignes_payantes:
            self.cmb_visite_issue.addItem("📄 Devis préalable requis (ATTENTE_ACCORD_DEVIS)", StatutDossier.ATTENTE_ACCORD_DEVIS)
        if prev is not None:
            idx = self.cmb_visite_issue.findData(prev)
            if idx >= 0:
                self.cmb_visite_issue.setCurrentIndex(idx)
        self.cmb_visite_issue.blockSignals(False)

    def _doc_actif_local(self, doc_type: TypeDocument) -> Optional[SAVDocument]:
        """Résout le document actif du cycle courant depuis `self.reclamation.documents` (0 RTT réseau)."""
        cycle = self.reclamation.nb_reouvertures
        cands = [
            d
            for d in self.reclamation.documents
            if d.type_document == doc_type
            and d.cycle_reouverture == cycle
            and d.statut_document not in STATUTS_DOCUMENT_INACTIFS
        ]
        if not cands:
            return None
        return max(cands, key=lambda d: d.id_document or 0)

    def _dernier_doc_historique_local(self, doc_type: TypeDocument) -> Optional[SAVDocument]:
        """Résout le dernier document non annulé (tous cycles) depuis `self.reclamation.documents` (0 RTT)."""
        cands = [
            d
            for d in self.reclamation.documents
            if d.type_document == doc_type and d.statut_document not in STATUTS_DOCUMENT_INACTIFS
        ]
        if not cands:
            return None
        return max(cands, key=lambda d: d.id_document or 0)

    def _peut_creer_doc_local(self, doc_type: TypeDocument) -> tuple[bool, str]:
        """Contrôle pré-vol UI 100 % en mémoire depuis `self.reclamation` (0 RTT réseau)."""
        cycle = self.reclamation.nb_reouvertures
        actifs = [
            d
            for d in self.reclamation.documents
            if d.type_document == doc_type
            and d.cycle_reouverture == cycle
            and d.statut_document not in STATUTS_DOCUMENT_INACTIFS
        ]
        actifs.sort(key=lambda d: d.id_document or 0)
        return verifier_creation_document(
            doc_type,
            self.reclamation.statut_global,
            nb_documents_actifs=len(actifs),
            numero_actif=actifs[0].numero_document if actifs else None,
            dossier_payant=self.reclamation.contient_lignes_payantes,
        )

    def _get_devis_actif(self) -> Optional[SAVDocument]:
        if self.reclamation.id_reclamation is None:
            return None
        return self._doc_actif_local(TypeDocument.DEVIS_SAV)

    def _refresh_devis_ui(self) -> None:
        """Synchronise le bouton Devis, le badge garantie, le panneau Devis & Accord et le verrou RG-30."""
        est_payant = self.reclamation.contient_lignes_payantes
        can_devis = self._has_perm("document:devis")
        devis_actif = self._get_devis_actif()

        if est_payant:
            self.lbl_garantie_badge.setText("💳 Payant")
            self.lbl_garantie_badge.setStyleSheet("color: #B45309; font-weight: 600;")
        else:
            self.lbl_garantie_badge.setText("✓ Sous garantie")
            self.lbl_garantie_badge.setStyleSheet("color: #15803D; font-weight: 600;")

        if not est_payant:
            self.btn_devis.setEnabled(False)
            self.btn_devis.setText("📄 Devis & Règlements")
            self.btn_devis.setToolTip(
                "Dossier 100 % sous garantie : aucun devis requis. "
                "Si la panne est hors garantie, requalifiez la ligne en HORS_GARANTIE via « ✎ Compléter / Régulariser »."
            )
        elif not can_devis:
            self.btn_devis.setEnabled(False)
            self.btn_devis.setText("📄 Devis & Règlements")
            self.btn_devis.setToolTip("Votre profil n'a pas la permission de gérer les devis (document:devis).")
        else:
            if devis_actif is not None:
                self.btn_devis.setEnabled(True)
                self.btn_devis.setText(f"📄 Devis ({devis_actif.numero_document})")
                self.btn_devis.setToolTip(
                    f"Ouvrir le devis {devis_actif.numero_document} ({devis_actif.statut_document.value} · {format_tnd(devis_actif.montant_ttc)}) et ses règlements."
                )
            else:
                ok_dev, msg_dev = (
                    self._peut_creer_doc_local(TypeDocument.DEVIS_SAV)
                    if self.reclamation.id_reclamation is not None
                    else (False, "Dossier non enregistré.")
                )
                self.btn_devis.setEnabled(ok_dev)
                self.btn_devis.setText("📄 Devis & Règlements")
                self.btn_devis.setToolTip(
                    "Créer un devis SAV, réviser une version ou encaisser un règlement." if ok_dev else msg_dev
                )

        # Panneau contextuel Devis & Accord
        if not est_payant:
            self.lbl_devis_info.setText(
                "✓ Dossier 100 % sous garantie : aucun devis requis."
            )
            self.btn_devis_panel_open.setEnabled(False)
            self.btn_devis_pdf.setVisible(False)
            self.btn_devis_accepter.setVisible(False)
            self.btn_devis_refuser.setVisible(False)
        elif devis_actif is None:
            self.lbl_devis_info.setText(
                "⚠ Aucun devis actif émis pour ce dossier payant. Cliquez sur « Créer / Ouvrir le Devis » pour chiffrer la réparation."
            )
            self.btn_devis_panel_open.setText("📄 Créer le Devis SAV")
            self.btn_devis_panel_open.setEnabled(can_devis)
            self.btn_devis_pdf.setVisible(False)
            self.btn_devis_accepter.setVisible(False)
            self.btn_devis_refuser.setVisible(False)
        else:
            st_doc = devis_actif.statut_document
            icon = "✅" if st_doc == StatutDocument.ACCEPTE else "⏳"
            self.lbl_devis_info.setText(
                f"{icon} Devis actif : <b>{devis_actif.numero_document}</b> (v{devis_actif.version}) — "
                f"<b>{format_tnd(devis_actif.montant_ttc)}</b> — "
                f"Statut devis : <b>{st_doc.value}</b> | Règlement : <b>{devis_actif.statut_reglement.value}</b>"
            )
            self.btn_devis_panel_open.setText("📄 Ouvrir / Réviser / Règlements")
            self.btn_devis_panel_open.setEnabled(can_devis)
            self.btn_devis_pdf.setVisible(True)
            en_attente = st_doc == StatutDocument.EMIS and self.reclamation.statut_global not in STATUTS_FINAUX
            self.btn_devis_accepter.setVisible(en_attente)
            self.btn_devis_accepter.setEnabled(en_attente and can_devis)
            self.btn_devis_refuser.setVisible(en_attente)
            self.btn_devis_refuser.setEnabled(en_attente and can_devis)

        # Rafraîchir aussi le statut RG-30 dans le panneau clôture
        if hasattr(self, "lbl_rg30"):
            ok_rem, msg_rem = self.reclamation.peut_remettre_article()
            self.lbl_rg30.setText(("✅ " if ok_rem else "⚠ ") + msg_rem)
            self.chk_derog_remise.setVisible(not ok_rem and self._has_perm("remise:derogation"))

    def _decider_devis(self, decision: StatutDocument) -> None:
        devis_actif = self._get_devis_actif()
        if devis_actif is None or devis_actif.id_document is None:
            QMessageBox.warning(self, "Devis", "Aucun devis actif à valider ou refuser.")
            return

        motif = self.txt_motif.text().strip() or None
        if decision == StatutDocument.REFUSE and not motif:
            txt, ok = QInputDialog.getText(
                self,
                "Refus du devis",
                f"Motif du refus du devis {devis_actif.numero_document} (optionnel) :",
            )
            if not ok:
                return
            motif = txt.strip() or None
            if motif:
                self.txt_motif.setText(motif)

        try:
            doc_maj = self.db.changer_statut_devis(
                devis_actif.id_document,
                decision,
                utilisateur=self.utilisateur,
                motif=motif,
            )
        except (WorkflowError, OptimisticLockError, ValueError) as exc:
            QMessageBox.warning(self, "Décision devis refusée", str(exc))
            return

        if self.reclamation.id_reclamation is not None:
            self.reclamation = self.db.get_reclamation(self.reclamation.id_reclamation) or self.reclamation
        self._refresh_devis_ui()

        # Aligner automatiquement le statut cible si le dossier est en ATTENTE_ACCORD_DEVIS
        if self.reclamation.statut_global == StatutDossier.ATTENTE_ACCORD_DEVIS:
            cible = (
                StatutDossier.EN_REPARATION
                if decision == StatutDocument.ACCEPTE
                else StatutDossier.RESTITUTION_SANS_REPARATION
            )
            idx = self.cmb_cible.findData(cible)
            if idx >= 0:
                self.cmb_cible.setCurrentIndex(idx)

        verbe = "accepté" if decision == StatutDocument.ACCEPTE else "refusé"
        QMessageBox.information(
            self,
            "Décision enregistrée",
            f"Le devis {doc_maj.numero_document} a été marqué {verbe}. "
            "Cliquez sur « Suivant → » puis « Appliquer la transition » pour faire avancer le dossier.",
        )

    def _preview_devis_actif(self) -> None:
        devis_actif = self._get_devis_actif()
        if devis_actif is None:
            QMessageBox.information(self, "Devis", "Aucun devis actif à imprimer.")
            return
        try:
            out_path, titre = self._render_document_pdf(self.reclamation, devis_actif)
            DialogApercuImpressionPDF(out_path, titre=titre, parent=self).exec()
        except Exception as exc:
            QMessageBox.warning(self, "Erreur PDF", f"Impossible d'ouvrir le PDF du devis : {exc}")

    def _open_regularisation(self) -> None:
        dlg = DialogRegularisationSAV(
            self.db,
            self.reclamation,
            self.utilisateur,
            self.role,
            user=self.user,
            parent=self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.reclamation_maj is not None:
            self.reclamation = dlg.reclamation_maj
            self._populate_cmb_cible(preserve_current=True)
            self._populate_visite_issue(preserve_current=True)
            self._refresh_agents_lock_state(reload_combos=True)
            self._refresh_devis_ui()
            self._update_contextual_fields()
            self._refresh_pdf_buttons_state()
            self._sync_chauffeur_from_domicile_tech()

    def _creer_dialogue_cloture_rapide(self, ok_rem: bool, msg_rem: str) -> _DialogClotureRapideBL:
        dlg = _DialogClotureRapideBL(self)
        dlg.setWindowTitle("Clôture rapide 1-clic")
        dlg.setMinimumWidth(520)
        lay = QVBoxLayout(dlg)

        lbl_msg = QLabel(
            f"Clôturer immédiatement le dossier {self.reclamation.numero_dossier} "
            f"(statut actuel : {self.reclamation.statut_global.value}) et générer le Bon de Livraison BL-SAV- ?"
        )
        lbl_msg.setWordWrap(True)
        lay.addWidget(lbl_msg)

        if not ok_rem and msg_rem:
            lbl_rg30 = QLabel(msg_rem)
            lbl_rg30.setWordWrap(True)
            lbl_rg30.setStyleSheet(
                "color: #991b1b; background: #fee2e2; border: 1px solid #fca5a5; "
                "border-radius: 6px; padding: 8px; font-weight: bold;"
            )
            lay.addWidget(lbl_rg30)

        form = QFormLayout()
        cmb_ch = self._make_chauffeur_combo()
        cmb_cm = self._make_camion_combo()
        hl_tr = self._make_transport_row(cmb_ch, cmb_cm)
        init_ch = self.txt_bl_chauffeur.currentText().strip() or self.txt_liv_rdv_chauffeur.currentText().strip()
        init_cm = self.txt_bl_camion.currentText().strip() or self.txt_liv_rdv_camion.currentText().strip()
        if init_ch:
            self._set_transport_combo_value(cmb_ch, init_ch)
        if init_cm:
            self._set_transport_combo_value(cmb_cm, init_cm)
        w_tr = QWidget()
        hl_tr.setContentsMargins(0, 0, 0, 0)
        w_tr.setLayout(hl_tr)
        form.addRow("Chauffeur / Camion (BL-SAV-) :", w_tr)

        txt_motif_derog = QLineEdit()
        if not ok_rem:
            txt_motif_derog.setPlaceholderText("Saisissez un motif écrit pour forcer la clôture rapide")
            form.addRow("Motif de dérogation (RG-30) :", txt_motif_derog)

        txt_comm = QLineEdit(self.txt_comment.toPlainText().strip())
        txt_comm.setPlaceholderText("Clôture rapide 1-clic")
        form.addRow("Commentaire :", txt_comm)
        lay.addLayout(form)

        btns = QHBoxLayout()
        btns.addStretch()
        btn_cancel = QPushButton("Annuler")
        btn_cancel.setProperty("secondary", True)
        btn_cancel.clicked.connect(dlg.reject)
        btn_ok = QPushButton("⚡ Clôturer & BL-SAV-")

        def _valider() -> None:
            if not ok_rem and not txt_motif_derog.text().strip():
                QMessageBox.warning(
                    dlg,
                    "Dérogation de remise (RG-30)",
                    "Un motif écrit est obligatoire pour forcer la clôture rapide.",
                )
                return
            dlg.accept()

        btn_ok.clicked.connect(_valider)
        btns.addWidget(btn_cancel)
        btns.addWidget(btn_ok)
        lay.addLayout(btns)

        dlg.cmb_chauffeur = cmb_ch
        dlg.cmb_camion = cmb_cm
        dlg.txt_motif_derog = txt_motif_derog
        dlg.txt_comment = txt_comm
        return dlg

    def _executer_cloture_rapide(self) -> None:
        """Clôture rapide en 1 clic depuis le wizard (Option C) avec respect strict du verrou RG-30."""
        if self.reclamation.id_reclamation is None or self.reclamation.statut_global in STATUTS_FINAUX:
            return
        ok_rem, msg_rem = self.reclamation.peut_remettre_article()
        derog = False
        motif_derog: Optional[str] = None
        if not ok_rem:
            peut_derog = self._has_perm("reclamation:derogation") or self.role in ROLES_DEROGATION
            if not peut_derog:
                QMessageBox.warning(self, "Verrou de règlement (RG-30)", msg_rem)
                return
            derog = True

        dlg = self._creer_dialogue_cloture_rapide(ok_rem=ok_rem, msg_rem=msg_rem)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return

        ch = dlg.cmb_chauffeur.currentText().strip() or None
        cm = dlg.cmb_camion.currentText().strip() or None
        if ch:
            self._set_transport_combo_value(self.txt_bl_chauffeur, ch)
        if cm:
            self._set_transport_combo_value(self.txt_bl_camion, cm)
        if not ok_rem:
            motif_derog = dlg.txt_motif_derog.text().strip() or None
        comm = dlg.txt_comment.text().strip() or self.txt_comment.toPlainText().strip() or "Clôture rapide 1-clic"
        try:
            rec_maj, doc_bl = self.db.cloturer_rapide(
                self.reclamation.id_reclamation,
                utilisateur=self.utilisateur,
                role=self.role,
                row_version=self.reclamation.row_version,
                commentaire=comm,
                chauffeur=ch,
                camion=cm,
                derogation_remise=derog,
                motif=motif_derog,
                id_agent_affecte=self.cmb_agent.currentData() if not self._domicile_verrouille else None,
                id_agent_atelier=self.cmb_agent_atelier.currentData() if not self._atelier_verrouille else None,
                emettre_bl=True,
            )
            self.reclamation = rec_maj
            self.reclamation_maj = rec_maj
            if doc_bl is not None:
                out_dir = Path("media/pdfs")
                out_dir.mkdir(parents=True, exist_ok=True)
                nom_soc = self.db.get_nom_societe_polysoft()
                entete = self.db.get_entete_polysoft(rec_maj.magasin_bc_erp)
                pdf_path = generer_bl_reparation_pdf(
                    rec_maj,
                    doc_bl,
                    out_dir / f"{doc_bl.numero_document}.pdf",
                    nom_societe=nom_soc,
                    entete_lignes=entete or None,
                )
                if doc_bl.id_document is not None:
                    self.db.maj_chemin_pdf_document(doc_bl.id_document, str(pdf_path))
                self.pdf_bl_genere = pdf_path
            self.accept()
        except (OptimisticLockError, WorkflowError, ValueError) as exc:
            QMessageBox.warning(self, "Clôture rapide refusée", str(exc))

    def _open_photos(self) -> None:
        DialogGaleriePhotos(
            self.reclamation,
            parent=self,
            db=self.db,
            utilisateur=self.utilisateur,
        ).exec()
        if self.reclamation.id_reclamation is not None:
            self.reclamation = self.db.get_reclamation(self.reclamation.id_reclamation) or self.reclamation
            nb_photos = sum(1 for p in self.reclamation.pieces_jointes if p.type_piece in IMAGE_TYPES)
            self.btn_photos.setText(f"🖼 Photos ({nb_photos})")

    def _open_rdv(self) -> None:
        dlg = DialogRDV(self.db, self.reclamation, parent=self)
        dlg.exec()
        if self.reclamation.id_reclamation is not None:
            self.reclamation = self.db.get_reclamation(self.reclamation.id_reclamation) or self.reclamation
            self._refresh_agents_lock_state(reload_combos=True)
        decision = getattr(dlg, "constat_decision", None)
        if decision == "REGLAGE_SUR_PLACE":
            idx_vis = self.cmb_cible.findData(StatutDossier.VISITE_EFFECTUEE)
            if idx_vis >= 0:
                self.cmb_cible.setCurrentIndex(idx_vis)
                idx_iss = self.cmb_visite_issue.findData(StatutDossier.CLOTURE_LIVRE)
                if idx_iss >= 0:
                    self.cmb_visite_issue.setCurrentIndex(idx_iss)
            else:
                idx_cl = self.cmb_cible.findData(StatutDossier.CLOTURE_LIVRE)
                if idx_cl >= 0:
                    self.cmb_cible.setCurrentIndex(idx_cl)
            self.chk_emit_bl.setChecked(True)
        elif decision == "RETOUR_ATELIER":
            idx_vis = self.cmb_cible.findData(StatutDossier.VISITE_EFFECTUEE)
            if idx_vis >= 0:
                self.cmb_cible.setCurrentIndex(idx_vis)
                idx_iss = self.cmb_visite_issue.findData(StatutDossier.BON_RETOUR_EMIS)
                if idx_iss >= 0:
                    self.cmb_visite_issue.setCurrentIndex(idx_iss)
            else:
                idx_br = self.cmb_cible.findData(StatutDossier.BON_RETOUR_EMIS)
                if idx_br >= 0:
                    self.cmb_cible.setCurrentIndex(idx_br)
            self.chk_emit_br.setChecked(True)

    def _open_whatsapp_client(self) -> None:
        import urllib.parse
        import webbrowser
        from models import format_tnd

        raw_tel = (self.reclamation.client.telephone or self.reclamation.client.telephone_2 or "").strip()
        digits = "".join(ch for ch in raw_tel if ch.isdigit())
        if not digits:
            QMessageBox.warning(self, "WhatsApp", "Aucun numéro de téléphone renseigné pour ce client.")
            return
        if len(digits) == 8:
            digits = "216" + digits
        nom_soc = self.db.get_nom_societe_polysoft("MEUBLES CINQ ETOILES")
        cli_nom = self.reclamation.client.nom_raison_sociale
        num = self.reclamation.numero_dossier
        st = self.reclamation.statut_global

        if st == StatutDossier.RDV_VISITE_PLANIFIE:
            rdv = next((r for r in reversed(self.reclamation.rendez_vous) if r.type_rdv == TypeRdv.VISITE), None)
            dt_txt = f" le {rdv.date_debut.strftime('%d/%m/%Y à %H:%M')}" if rdv and rdv.date_debut else ""
            msg = f"Bonjour {cli_nom}, {nom_soc} (SAV {num}) : votre visite technicien est planifiée{dt_txt}. Merci de confirmer votre disponibilité."
        elif st == StatutDossier.ENLEVEMENT_PLANIFIE:
            msg = f"Bonjour {cli_nom}, {nom_soc} (SAV {num}) : l'enlèvement de votre article pour réparation atelier est planifié. Notre chauffeur vous contactera avant son passage."
        elif st == StatutDossier.ATTENTE_ACCORD_DEVIS:
            devis = [d for d in self.reclamation.documents if d.type_document == TypeDocument.DEVIS_SAV]
            mnt = f" d'un montant de {format_tnd(devis[-1].montant_ttc)}" if devis else ""
            msg = f"Bonjour {cli_nom}, {nom_soc} (SAV {num}) : votre devis de réparation{mnt} est prêt. Merci de nous confirmer votre accord pour lancer la réparation."
        elif st in (StatutDossier.REPARE, StatutDossier.RDV_LIVRAISON_PLANIFIE):
            msg = f"Bonjour {cli_nom}, {nom_soc} (SAV {num}) : bonne nouvelle, votre article est réparé et prêt pour la livraison. Merci de nous indiquer le créneau qui vous convient."
        else:
            msg = f"Bonjour {cli_nom}, Service SAV {nom_soc} — Dossier {num} (Statut : {st.value})."
        webbrowser.open(f"https://wa.me/{digits}?text={urllib.parse.quote(msg)}")

    def _trigger_nouveau_sav_bc(self) -> None:
        self.demander_nouveau_sav_bc = True
        self.accept()

    def _open_devis(self) -> None:
        if not self.reclamation.contient_lignes_payantes:
            QMessageBox.information(
                self,
                "Sous garantie",
                "Ce dossier est 100 % sous garantie : aucun devis requis.\n"
                "Si la panne est hors garantie, passez d'abord la ligne en HORS_GARANTIE via « ✎ Compléter / Régulariser ».",
            )
            return
        DialogDevisReglements(self.db, self.reclamation, self.utilisateur, parent=self).exec()
        if self.reclamation.id_reclamation is not None:
            self.reclamation = self.db.get_reclamation(self.reclamation.id_reclamation) or self.reclamation
            self._refresh_devis_ui()
            self._update_contextual_fields()
            self._refresh_pdf_buttons_state()

    def _copier_chiffrage_devis_actif(self, rec: SAVReclamation):
        """Si le dossier est payant, reprend les lignes chiffrées et le timbre du dernier devis actif."""
        from models import SAVLigneChiffrage, StatutDocument, ZERO_TND

        if not rec.contient_lignes_payantes:
            return [], ZERO_TND
        devis_actifs = [
            d
            for d in rec.documents
            if d.type_document == TypeDocument.DEVIS_SAV
            and d.statut_document not in (StatutDocument.ANNULE, StatutDocument.REFUSE, StatutDocument.EXPIRE)
            and d.lignes
        ]
        if not devis_actifs:
            return [], ZERO_TND
        dernier = devis_actifs[-1]
        lignes_copie = [
            SAVLigneChiffrage(
                type_prestation=l.type_prestation,
                designation_prestation=l.designation_prestation,
                code_piece_erp=l.code_piece_erp,
                quantite=l.quantite,
                prix_unitaire_ht=l.prix_unitaire_ht,
                remise_pct=l.remise_pct,
                taux_fodec=l.taux_fodec,
                taux_tva=l.taux_tva,
                cout_revient=l.cout_revient,
            )
            for l in dernier.lignes
        ]
        return lignes_copie, dernier.droit_timbre

    def _refresh_pdf_buttons_state(self) -> None:
        """Active/désactive les boutons PDF selon la garde d'émission et passe en mode réimpression si déjà créé."""
        if self.reclamation.id_reclamation is None:
            return
        id_rec = self.reclamation.id_reclamation
        config = [
            (self.btn_pc_pdf, TypeDocument.FICHE_PRISE_EN_CHARGE, "📋 PDF PC-SAV-", "🖨️ Réimprimer PC-SAV-"),
            (self.btn_be_pdf, TypeDocument.BON_ENLEVEMENT, "🚚 PDF BE-", "🖨️ Réimprimer BE-"),
            (self.btn_br_pdf, TypeDocument.BON_RETOUR, "📦 PDF BR-", "🖨️ Réimprimer BR-"),
            (self.btn_bl_pdf, TypeDocument.BL_REPARATION, "✅ PDF BL-SAV-", "🖨️ Réimprimer BL-SAV-"),
        ]
        for btn, doc_type, lbl_create, lbl_reprint in config:
            if btn is None:
                continue
            doc_actif = self._doc_actif_local(doc_type)
            if doc_actif is None and doc_type == TypeDocument.BON_RETOUR:
                doc_actif = self._dernier_doc_historique_local(doc_type)
            if doc_actif is not None:
                btn.setText(f"{lbl_reprint} ({doc_actif.numero_document})")
                btn.setEnabled(True)
                btn.setToolTip(f"Réimprimer le document existant {doc_actif.numero_document} (sans créer de doublon).")
            else:
                btn.setText(lbl_create)
                ok, msg = self._peut_creer_doc_local(doc_type)
                btn.setEnabled(ok)
                btn.setToolTip(msg)

        # Fiche de Visite : uniquement imprimable si une visite à domicile a été planifiée/effectuée
        peut_visite = self._a_visite_domicile(self.reclamation)
        self.btn_vis_pdf.setEnabled(peut_visite)
        self.btn_vis_pdf.setToolTip(
            "Imprimer la Fiche de Visite à Domicile."
            if peut_visite
            else "La Fiche de Visite ne peut être imprimée qu'après le passage en RDV_VISITE_PLANIFIE."
        )

    @staticmethod
    def _a_visite_domicile(rec: SAVReclamation) -> bool:
        if rec.statut_global in (StatutDossier.OUVERT, StatutDossier.PRISE_EN_CHARGE, StatutDossier.ANNULE):
            return False
        if rec.statut_global in (StatutDossier.RDV_VISITE_PLANIFIE, StatutDossier.VISITE_EFFECTUEE):
            return True
        if any(r.type_rdv == TypeRdv.VISITE for r in rec.rendez_vous):
            return True
        return any(
            h.nouveau_statut in (StatutDossier.RDV_VISITE_PLANIFIE, StatutDossier.VISITE_EFFECTUEE)
            for h in rec.historique
        )

    def _render_document_pdf(
        self, rec: SAVReclamation, doc: SAVDocument, *, force_regenerate: bool = True
    ) -> tuple[Path, str]:
        """Génère le PDF d'un document déjà persisté en base (toujours à jour avec le dossier et le modèle)."""
        titres = {
            TypeDocument.FICHE_PRISE_EN_CHARGE: "Accusé de Prise en Charge SAV (PC-SAV-)",
            TypeDocument.BON_ENLEVEMENT: "Bon d'Enlèvement SAV (BE-)",
            TypeDocument.BON_RETOUR: "Bon de Retour pour Réparation (BR-)",
            TypeDocument.DEVIS_SAV: "Devis de Réparation SAV (DEV-SAV-)",
            TypeDocument.BL_REPARATION: "BL de Réparation (BL-SAV-)",
        }
        titre = titres.get(doc.type_document, f"Document SAV ({doc.numero_document})")
        if not force_regenerate and doc.chemin_pdf and Path(doc.chemin_pdf).is_file():
            return Path(doc.chemin_pdf), titre

        out_dir = self.db.media_dir / "pdfs"
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = Path(doc.chemin_pdf) if doc.chemin_pdf else (out_dir / f"{doc.numero_document}.pdf")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        nom_soc = self.db.get_nom_societe_polysoft()
        entete = self.db.get_entete_polysoft(rec.magasin_bc_erp)
        if doc.type_document == TypeDocument.FICHE_PRISE_EN_CHARGE:
            generer_fiche_prise_en_charge_pdf(rec, doc, out_path, nom_societe=nom_soc, entete_lignes=entete or None)
        elif doc.type_document == TypeDocument.BON_ENLEVEMENT:
            generer_bon_enlevement_pdf(rec, doc, out_path, nom_societe=nom_soc, entete_lignes=entete or None)
        elif doc.type_document == TypeDocument.BON_RETOUR:
            generer_bon_retour_pdf(rec, doc, out_path, nom_societe=nom_soc, entete_lignes=entete or None)
        elif doc.type_document == TypeDocument.DEVIS_SAV:
            generer_document_pdf(rec, doc, out_path, nom_societe=nom_soc, entete_lignes=entete or None)
        else:
            generer_bl_reparation_pdf(rec, doc, out_path, nom_societe=nom_soc, entete_lignes=entete or None)
        if doc.id_document is not None:
            self.db.maj_chemin_pdf_document(doc.id_document, str(out_path))
        return out_path, titre

    def _emit_and_preview_pdf(self, doc_type: TypeDocument) -> None:
        if self.reclamation.id_reclamation is None:
            return
        id_rec = self.reclamation.id_reclamation

        self.reclamation = self.db.get_reclamation(id_rec) or self.reclamation

        # 1. Réimpression sans doublon si un document actif (ou BR en historique) existe déjà
        doc_actif = self.db.get_document_actif(id_rec, doc_type)
        if doc_actif is None and doc_type == TypeDocument.BON_RETOUR:
            doc_actif = self.db.get_dernier_document_historique(id_rec, doc_type)
        if doc_actif is not None:
            try:
                out_path, titre = self._render_document_pdf(self.reclamation, doc_actif)
                DialogApercuImpressionPDF(out_path, titre=titre, parent=self).exec()
            except Exception as exc:
                QMessageBox.warning(self, "Erreur PDF", f"Impossible d'ouvrir le PDF : {exc}")
            return

        # 2. Contrôle préalable du statut et des règles d'émission
        ok, msg = self.db.peut_creer_document(id_rec, doc_type)
        if not ok:
            QMessageBox.warning(self, "Émission impossible", msg)
            self._refresh_pdf_buttons_state()
            return

        if doc_type == TypeDocument.FICHE_PRISE_EN_CHARGE:
            chauf = None
            cam = None
        elif doc_type == TypeDocument.BON_ENLEVEMENT:
            chauf = self.txt_be_chauffeur.currentText().strip() or None
            cam = self.txt_be_camion.currentText().strip() or None
        elif doc_type == TypeDocument.BON_RETOUR:
            chauf = self.txt_br_chauffeur.currentText().strip() or None
            cam = self.txt_br_camion.currentText().strip() or None
        else:
            chauf = self.txt_bl_chauffeur.currentText().strip() or None
            cam = self.txt_bl_camion.currentText().strip() or None
        lignes_ch, timbre = (
            self._copier_chiffrage_devis_actif(self.reclamation)
            if doc_type == TypeDocument.BL_REPARATION
            else ([], Decimal("0.000"))
        )
        try:
            doc = self.db.creer_document(
                SAVDocument(
                    id_reclamation=id_rec,
                    type_document=doc_type,
                    numero_document="",
                    date_retour_previsionnelle=(
                        self.reclamation.date_visite_predictive
                        if doc_type == TypeDocument.FICHE_PRISE_EN_CHARGE
                        else None
                    ),
                    droit_timbre=timbre,
                    lignes=lignes_ch,
                    chauffeur=chauf,
                    camion=cam,
                ),
                utilisateur=self.utilisateur,
            )
            out_path, titre = self._render_document_pdf(self.reclamation, doc)
        except (WorkflowError, OptimisticLockError, ValueError) as exc:
            QMessageBox.warning(self, "Émission impossible", str(exc))
            self._refresh_pdf_buttons_state()
            return
        except Exception as exc:
            QMessageBox.critical(self, "Erreur PDF", f"Échec de génération du document : {exc}")
            return

        self.reclamation = self.db.get_reclamation(id_rec) or self.reclamation
        self._refresh_pdf_buttons_state()
        DialogApercuImpressionPDF(out_path, titre=titre, parent=self).exec()

    def _generer_fiche_visite(self, rec: SAVReclamation) -> Path:
        nom_soc = self.db.get_nom_societe_polysoft()
        entete = self.db.get_entete_polysoft(rec.magasin_bc_erp)
        nom_tech = None
        if rec.id_agent_affecte:
            for ag in self.db.lister_agents(actifs_seulement=False):
                if ag.id_agent == rec.id_agent_affecte:
                    nom_tech = ag.nom_complet
                    break
        constats = [c.libelle for c in self.db.lister_constats_rapides(actifs_seulement=True)]
        out_dir = self.db.media_dir / "pdfs"
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / f"VISITE-{rec.numero_dossier}.pdf"
        return generer_fiche_visite_pdf(
            rec,
            out_path,
            nom_societe=nom_soc,
            entete_lignes=entete or None,
            nom_technicien=nom_tech,
            constats_reference=constats or None,
        )

    def _preview_fiche_visite(self) -> None:
        rec = (
            self.db.get_reclamation(self.reclamation.id_reclamation)
            if self.reclamation.id_reclamation
            else None
        ) or self.reclamation
        if not self._a_visite_domicile(rec):
            QMessageBox.warning(
                self,
                "Impression impossible",
                "La Fiche de Visite ne peut être imprimée qu'après le passage en RDV_VISITE_PLANIFIE.",
            )
            return
        out_path = self._generer_fiche_visite(rec)
        DialogApercuImpressionPDF(out_path, titre="Fiche de Visite à Domicile SAV", parent=self).exec()

    def _preview_qr(self) -> None:
        out_dir = self.db.media_dir / "pdfs"
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = generer_etiquette_qr_pdf(
            self.reclamation, out_dir / f"QR-{self.reclamation.numero_dossier}.pdf"
        )
        DialogApercuImpressionPDF(out_path, titre="Étiquette Atelier QR", parent=self).exec()

    def _selected_statut(self) -> Optional[StatutDossier]:
        raw = self.cmb_cible.currentData()
        return StatutDossier(raw) if raw else None

    def _selected_visite_issue(self) -> Optional[StatutDossier]:
        if self._selected_statut() != StatutDossier.VISITE_EFFECTUEE:
            return None
        raw = self.cmb_visite_issue.currentData()
        return StatutDossier(raw) if raw else None

    def _update_contextual_fields(self) -> None:
        st = self._selected_statut()
        issue = self._selected_visite_issue()
        eff_st = issue or st
        atelier_statuts = (
            StatutDossier.RECU_USINE,
            StatutDossier.EN_DIAGNOSTIC,
            StatutDossier.EN_REPARATION,
            StatutDossier.ATTENTE_PIECES,
            StatutDossier.REPARE,
        )
        show_atelier = (
            eff_st in atelier_statuts
            or self.reclamation.statut_global in atelier_statuts
            or self.reclamation.id_agent_atelier is not None
            or self._atelier_verrouille
            or self._atelier_rattrapage
        )
        self.lbl_agent_atelier.setVisible(show_atelier)
        self.w_agent_atelier.setVisible(show_atelier)
        self.grp_visite_issue.setVisible(st == StatutDossier.VISITE_EFFECTUEE)
        show_devis_panel = self.reclamation.contient_lignes_payantes and (
            self.reclamation.statut_global == StatutDossier.ATTENTE_ACCORD_DEVIS
            or eff_st == StatutDossier.ATTENTE_ACCORD_DEVIS
            or self.reclamation.statut_global in (
                StatutDossier.EN_DIAGNOSTIC,
                StatutDossier.VISITE_EFFECTUEE,
                StatutDossier.RECU_USINE,
            )
        )
        self.grp_devis.setVisible(show_devis_panel)
        is_rdv_liv = eff_st == StatutDossier.RDV_LIVRAISON_PLANIFIE
        self.grp_rdv.setVisible(
            eff_st in (StatutDossier.RDV_VISITE_PLANIFIE, StatutDossier.ENLEVEMENT_PLANIFIE, StatutDossier.RDV_LIVRAISON_PLANIFIE)
        )
        self.lbl_liv_rdv_transport.setVisible(is_rdv_liv)
        self.w_liv_rdv_transport.setVisible(is_rdv_liv)
        if self.grp_rdv.isVisible():
            self._ajuster_creneau_libre()
        self.chk_print_fiche_visite.setVisible(eff_st == StatutDossier.RDV_VISITE_PLANIFIE)
        self.grp_be.setVisible(eff_st == StatutDossier.ENLEVEMENT_PLANIFIE and self._has_perm("document:bon_retour"))
        self.grp_br.setVisible(eff_st == StatutDossier.BON_RETOUR_EMIS and self._has_perm("document:bon_retour"))
        self.grp_cloture.setVisible(eff_st == StatutDossier.CLOTURE_LIVRE)

    def _ajuster_creneau_libre(self) -> None:
        """Décale automatiquement le créneau RDV au prochain créneau libre RG-26 du technicien choisi."""
        if not hasattr(self, "dt_rdv_debut") or not hasattr(self, "dt_rdv_fin"):
            return
        id_ag = self.reclamation.id_agent_affecte if self._domicile_verrouille else self.cmb_agent.currentData()
        if id_ag is None:
            return
        deb = datetime.fromtimestamp(self.dt_rdv_debut.dateTime().toSecsSinceEpoch())
        fin = datetime.fromtimestamp(self.dt_rdv_fin.dateTime().toSecsSinceEpoch())
        duree_min = max(15, int((fin - deb).total_seconds() // 60)) if fin > deb else 120
        n_deb, n_fin = self.db.trouver_prochain_creneau_libre(int(id_ag), deb, duree_minutes=duree_min)
        if n_deb != deb or n_fin != fin:
            self.dt_rdv_debut.setDateTime(QDateTime.fromSecsSinceEpoch(int(n_deb.timestamp())))
            self.dt_rdv_fin.setDateTime(QDateTime.fromSecsSinceEpoch(int(n_fin.timestamp())))

    def _render_recap(self) -> None:
        st = self._selected_statut()
        issue = self._selected_visite_issue()
        transition_str = (
            f"{self.reclamation.statut_global.value}  →  {st.value}  →  {issue.value}"
            if st and issue
            else f"{self.reclamation.statut_global.value}  →  {st.value if st else '-'}"
        )
        eff_st = issue or st
        lines = [
            f"Dossier : {self.reclamation.numero_dossier}  (N° BC : {self.reclamation.numero_bc_erp or 'Hors ERP'})",
            f"Client : {self.reclamation.client.nom_raison_sociale}",
            f"Transition : {transition_str}",
            f"Utilisateur : {self.utilisateur} ({self.role.value})",
        ]
        if self.txt_motif.text().strip():
            lines.append(f"Motif : {self.txt_motif.text().strip()}")
        if self.txt_comment.toPlainText().strip():
            lines.append(f"Commentaire : {self.txt_comment.toPlainText().strip()}")
        if st == StatutDossier.VISITE_EFFECTUEE:
            lines.append(
                f"Passage technicien (réel) : {self.dt_visite_reelle.dateTime().toString('dd/MM/yyyy HH:mm')}"
            )
        rdv_applicable = eff_st in (
            StatutDossier.RDV_VISITE_PLANIFIE,
            StatutDossier.ENLEVEMENT_PLANIFIE,
            StatutDossier.RDV_LIVRAISON_PLANIFIE,
        )
        if rdv_applicable and self.chk_create_rdv.isChecked():
            deb = self.dt_rdv_debut.dateTime().toString("dd/MM/yyyy HH:mm")
            fin = self.dt_rdv_fin.dateTime().toString("HH:mm")
            lines.append(f"Créneau planifié : {deb} → {fin}")
            if self.w_liv_rdv_transport.isVisibleTo(self.grp_rdv):
                ch_liv = self.txt_liv_rdv_chauffeur.currentText().strip() or "Non saisi"
                cm_liv = self.txt_liv_rdv_camion.currentText().strip() or "Non saisi"
                lines.append(f"Livraison : Chauffeur {ch_liv} | Camion {cm_liv}")
        if self.reclamation.statut_global == StatutDossier.ATTENTE_ACCORD_DEVIS:
            dev_actif = self._get_devis_actif()
            if st in (StatutDossier.EN_REPARATION, StatutDossier.ENLEVEMENT_PLANIFIE, StatutDossier.BON_RETOUR_EMIS) and dev_actif is not None:
                lines.append(
                    f"Devis : {dev_actif.numero_document} ({format_tnd(dev_actif.montant_ttc)}) → ACCEPTE"
                )
            elif st == StatutDossier.RESTITUTION_SANS_REPARATION and dev_actif is not None:
                lines.append(
                    f"Devis : {dev_actif.numero_document} ({format_tnd(dev_actif.montant_ttc)}) → REFUSE"
                )
        if eff_st == StatutDossier.ENLEVEMENT_PLANIFIE and self._has_perm("document:bon_retour") and self.chk_emit_be.isChecked():
            lines.append("Document : Émission PDF Bon d'Enlèvement SAV (BE-)")
        elif eff_st == StatutDossier.BON_RETOUR_EMIS and self._has_perm("document:bon_retour") and self.chk_emit_br.isChecked():
            lines.append("Document : Émission PDF Bon de Retour pour Réparation (BR-)")
        elif eff_st == StatutDossier.CLOTURE_LIVRE and self.chk_emit_bl.isChecked():
            lines.append("Document : Émission PDF Bon de Livraison de Réparation (BL-SAV-)")
        self.txt_recap.setPlainText("\n".join(lines))

    def validateCurrentPage(self) -> bool:
        st = self._selected_statut()
        if st is None:
            QMessageBox.warning(self, "Transition", "Aucune transition disponible pour ce dossier.")
            return False

        issue = self._selected_visite_issue()
        eff_st = issue or st

        if self.currentId() == 0:
            motif_requis = (
                st in (StatutDossier.ANNULE, StatutDossier.OUVERT)
                or (
                    self.reclamation.statut_global == StatutDossier.CLOTURE_LIVRE
                    and st == StatutDossier.PRISE_EN_CHARGE
                )
                or (
                    self.reclamation.statut_global == StatutDossier.EN_REPARATION
                    and st in (StatutDossier.ENLEVEMENT_PLANIFIE, StatutDossier.BON_RETOUR_EMIS)
                )
            )
            if motif_requis and not self.txt_motif.text().strip():
                QMessageBox.warning(
                    self,
                    "Motif obligatoire",
                    "Un motif écrit est obligatoire pour cette transition (ex : non-conformité réparation sur place).",
                )
                return False

            # Préconditions obligatoires pour éviter les saisies manquantes avant de quitter l'étape
            if eff_st in (StatutDossier.RDV_VISITE_PLANIFIE, StatutDossier.VISITE_EFFECTUEE):
                dom_eff = self.reclamation.id_agent_affecte if self._domicile_verrouille else self.cmb_agent.currentData()
                if dom_eff is None:
                    QMessageBox.warning(
                        self,
                        "Technicien visite requis",
                        f"Affectez un technicien visite à domicile avant de valider le passage en {eff_st.value}.",
                    )
                    return False

            if eff_st == StatutDossier.ENLEVEMENT_PLANIFIE:
                deja_rdv_enlev = any(r.type_rdv == TypeRdv.ENLEVEMENT for r in self.reclamation.rendez_vous)
                if not deja_rdv_enlev and not self.chk_create_rdv.isChecked():
                    QMessageBox.warning(
                        self,
                        "Date d'enlèvement requise",
                        "Cochez la planification du créneau d'enlèvement afin que la date prévue apparaisse sur le Bon d'Enlèvement (BE-).",
                    )
                    return False

            if (
                self.reclamation.statut_global == StatutDossier.ATTENTE_ACCORD_DEVIS
                and st in (StatutDossier.EN_REPARATION, StatutDossier.ENLEVEMENT_PLANIFIE, StatutDossier.BON_RETOUR_EMIS)
                and self.reclamation.contient_lignes_payantes
            ):
                dev_actif = self._get_devis_actif()
                if dev_actif is None:
                    rep = QMessageBox.question(
                        self,
                        "Devis SAV manquant",
                        "Aucun devis actif n'a encore été créé pour ce dossier payant.\n"
                        "Voulez-vous ouvrir la fenêtre Devis & Règlements maintenant pour le créer ?",
                        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    )
                    if rep == QMessageBox.StandardButton.Yes and self._has_perm("document:devis"):
                        self._open_devis()
                    return False

            if eff_st == StatutDossier.REPARE:
                at_eff = (
                    self.reclamation.id_agent_atelier
                    if self._atelier_verrouille
                    else self.cmb_agent_atelier.currentData()
                )
                if at_eff is None:
                    QMessageBox.warning(
                        self,
                        "Technicien usine / atelier requis",
                        "Affectez un technicien usine / atelier avant de valider la fin de réparation (REPARE).",
                    )
                    return False
            return True

        # Étape 2 : exécution de la transition
        if self.reclamation.id_reclamation is None:
            return False
        id_rec = self.reclamation.id_reclamation
        id_agent_rdv = self.reclamation.id_agent_affecte if self._domicile_verrouille else self.cmb_agent.currentData()
        id_agent = None if self._domicile_verrouille else self.cmb_agent.currentData()
        id_agent_atelier = (
            None
            if (self._atelier_verrouille or self.w_agent_atelier.isHidden())
            else self.cmb_agent_atelier.currentData()
        )
        rdv_applicable = eff_st in (
            StatutDossier.RDV_VISITE_PLANIFIE,
            StatutDossier.ENLEVEMENT_PLANIFIE,
            StatutDossier.RDV_LIVRAISON_PLANIFIE,
        )

        try:
            if rdv_applicable and self.chk_create_rdv.isChecked():
                type_rdv = {
                    StatutDossier.RDV_VISITE_PLANIFIE: TypeRdv.VISITE,
                    StatutDossier.ENLEVEMENT_PLANIFIE: TypeRdv.ENLEVEMENT,
                    StatutDossier.RDV_LIVRAISON_PLANIFIE: TypeRdv.LIVRAISON,
                }[eff_st]
                ch_rdv = (
                    self.txt_liv_rdv_chauffeur.currentText().strip() or None
                    if type_rdv == TypeRdv.LIVRAISON
                    else None
                )
                cm_rdv = (
                    self.txt_liv_rdv_camion.currentText().strip() or None
                    if type_rdv == TypeRdv.LIVRAISON
                    else None
                )
                self.db.planifier_rdv(
                    SAVRendezVous(
                        id_reclamation=id_rec,
                        type_rdv=type_rdv,
                        date_debut=datetime.fromtimestamp(self.dt_rdv_debut.dateTime().toSecsSinceEpoch()),
                        date_fin=datetime.fromtimestamp(self.dt_rdv_fin.dateTime().toSecsSinceEpoch()),
                        id_agent=id_agent_rdv,
                        adresse=self.reclamation.adresse_intervention or self.reclamation.client.adresse,
                        chauffeur=ch_rdv,
                        camion=cm_rdv,
                    ),
                    auto_decaler_conflit=True,
                )

            dt_passage_reelle = (
                datetime.fromtimestamp(self.dt_visite_reelle.dateTime().toSecsSinceEpoch())
                if st == StatutDossier.VISITE_EFFECTUEE
                else None
            )
            rec = self.db.changer_statut(
                id_reclamation=id_rec,
                nouveau_statut=st,
                utilisateur=self.utilisateur,
                role=self.role,
                row_version=self.reclamation.row_version,
                motif=self.txt_motif.text().strip() or None,
                commentaire=self.txt_comment.toPlainText().strip() or None,
                derogation_remise=self.chk_derog_remise.isChecked(),
                id_agent_affecte=id_agent,
                id_agent_atelier=id_agent_atelier if issue is None else None,
                exiger_techniciens=True,
                date_passage_reelle=dt_passage_reelle,
                exiger_devis_pour_accord=True,
            )

            # Si VISITE_EFFECTUEE, enchaîner immédiatement l'issue choisie avant fermeture du Wizard
            if issue is not None:
                rec = self.db.changer_statut(
                    id_reclamation=id_rec,
                    nouveau_statut=issue,
                    utilisateur=self.utilisateur,
                    role=self.role,
                    row_version=rec.row_version,
                    motif=self.txt_motif.text().strip() or None,
                    commentaire=self.txt_comment.toPlainText().strip() or f"Issue visite : {issue.value}",
                    derogation_remise=self.chk_derog_remise.isChecked(),
                    id_agent_affecte=None,
                    id_agent_atelier=id_agent_atelier,
                    exiger_techniciens=True,
                )

            if eff_st == StatutDossier.PRISE_EN_CHARGE:
                doc_pc = self.db.get_document_actif(id_rec, TypeDocument.FICHE_PRISE_EN_CHARGE)
                if doc_pc is None:
                    doc_pc = self.db.creer_document(
                        SAVDocument(
                            id_reclamation=id_rec,
                            type_document=TypeDocument.FICHE_PRISE_EN_CHARGE,
                            numero_document="",
                            date_retour_previsionnelle=rec.date_visite_predictive,
                        ),
                        utilisateur=self.utilisateur,
                    )
                out_path, _ = self._render_document_pdf(rec, doc_pc)
                self.pdf_pc_genere = out_path
            elif eff_st == StatutDossier.RDV_VISITE_PLANIFIE and self.chk_print_fiche_visite.isChecked():
                self.pdf_visite_genere = self._generer_fiche_visite(rec)
            elif eff_st == StatutDossier.ENLEVEMENT_PLANIFIE and self._has_perm("document:bon_retour") and self.chk_emit_be.isChecked():
                ch_be = self.txt_be_chauffeur.currentText().strip() or None
                cm_be = self.txt_be_camion.currentText().strip() or None
                doc_be = self.db.get_document_actif(id_rec, TypeDocument.BON_ENLEVEMENT)
                if doc_be is None:
                    doc_be = self.db.creer_document(
                        SAVDocument(
                            id_reclamation=id_rec,
                            type_document=TypeDocument.BON_ENLEVEMENT,
                            numero_document="",
                            date_retour_previsionnelle=None,
                            chauffeur=ch_be,
                            camion=cm_be,
                        ),
                        utilisateur=self.utilisateur,
                    )
                elif doc_be.id_document is not None and (ch_be is not None or cm_be is not None):
                    self.db.maj_transport_document(doc_be.id_document, ch_be or doc_be.chauffeur, cm_be or doc_be.camion)
                    doc_be = self.db.get_document(doc_be.id_document) or doc_be
                out_path, _ = self._render_document_pdf(rec, doc_be)
                self.pdf_be_genere = out_path
            elif eff_st == StatutDossier.BON_RETOUR_EMIS and self._has_perm("document:bon_retour") and self.chk_emit_br.isChecked():
                ch_br = self.txt_br_chauffeur.currentText().strip() or None
                cm_br = self.txt_br_camion.currentText().strip() or None
                doc = self.db.get_document_actif(id_rec, TypeDocument.BON_RETOUR)
                if doc is None:
                    doc = self.db.creer_document(
                        SAVDocument(
                            id_reclamation=id_rec,
                            type_document=TypeDocument.BON_RETOUR,
                            numero_document="",
                            date_retour_previsionnelle=None,
                            chauffeur=ch_br,
                            camion=cm_br,
                        ),
                        utilisateur=self.utilisateur,
                    )
                elif doc.id_document is not None and (ch_br is not None or cm_br is not None):
                    self.db.maj_transport_document(doc.id_document, ch_br or doc.chauffeur, cm_br or doc.camion)
                    doc = self.db.get_document(doc.id_document) or doc
                out_path, _ = self._render_document_pdf(rec, doc)
                self.pdf_br_genere = out_path
            elif eff_st == StatutDossier.CLOTURE_LIVRE and self.chk_emit_bl.isChecked():
                ch_bl = self.txt_bl_chauffeur.currentText().strip() or None
                cm_bl = self.txt_bl_camion.currentText().strip() or None
                doc_bl = self.db.get_document_actif(id_rec, TypeDocument.BL_REPARATION)
                if doc_bl is None:
                    lignes_ch, timbre = self._copier_chiffrage_devis_actif(rec)
                    doc_bl = self.db.creer_document(
                        SAVDocument(
                            id_reclamation=id_rec,
                            type_document=TypeDocument.BL_REPARATION,
                            numero_document="",
                            droit_timbre=timbre,
                            lignes=lignes_ch,
                            chauffeur=ch_bl,
                            camion=cm_bl,
                        ),
                        utilisateur=self.utilisateur,
                    )
                elif doc_bl.id_document is not None and (ch_bl is not None or cm_bl is not None):
                    self.db.maj_transport_document(doc_bl.id_document, ch_bl or doc_bl.chauffeur, cm_bl or doc_bl.camion)
                    doc_bl = self.db.get_document(doc_bl.id_document) or doc_bl
                out_path, _ = self._render_document_pdf(rec, doc_bl)
                self.pdf_bl_genere = out_path

            self.reclamation_maj = rec
            return True
        except (OptimisticLockError, WorkflowError, ScheduleConflictError) as exc:
            QMessageBox.warning(self, "Transition refusée", str(exc))
            return False
