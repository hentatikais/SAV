# -*- coding: utf-8 -*-
"""
ui/dialog_quick_add.py — Dialogues rapides unifiés pour ajouter un Technicien, un Chauffeur ou un Camion
depuis n'importe quel wizard SAV (création réclamation, transition de statut, etc.).
"""

from __future__ import annotations

from typing import Optional

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from models import SAVAgent
from sav_database import SAVDatabase


class DialogQuickAddAgent(QDialog):
    """Ajout rapide d'un technicien (Domicile / Usine / Polyvalent) avec synchronisation chauffeur optionnelle."""

    def __init__(
        self,
        db: SAVDatabase,
        profil_defaut: str = "DOMICILE",
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.db = db
        self.agent_cree: Optional[SAVAgent] = None
        self.chauffeur_ajoute: Optional[str] = None

        titre = (
            "Nouveau technicien visite domicile"
            if profil_defaut == "DOMICILE"
            else ("Nouveau technicien usine / atelier" if profil_defaut == "USINE" else "Nouveau technicien")
        )
        self.setWindowTitle(titre)
        self.setFixedWidth(420)

        lay = QVBoxLayout(self)
        form = QFormLayout()

        self.txt_nom = QLineEdit()
        self.txt_nom.setPlaceholderText("Nom complet *")
        form.addRow("Nom complet * :", self.txt_nom)

        self.cmb_profil = QComboBox()
        self.cmb_profil.addItem("DOMICILE (Visite / Chauffeur)", "DOMICILE")
        self.cmb_profil.addItem("USINE (Atelier après BR-)", "USINE")
        self.cmb_profil.addItem("POLYVALENT (Domicile & Usine)", "POLYVALENT")
        idx_p = self.cmb_profil.findData(profil_defaut)
        if idx_p >= 0:
            self.cmb_profil.setCurrentIndex(idx_p)
        form.addRow("Profil :", self.cmb_profil)

        self.txt_spec = QLineEdit()
        self.txt_spec.setPlaceholderText("Ex: Salon, Bois, Tapisserie (optionnel)")
        form.addRow("Spécialité :", self.txt_spec)

        self.txt_tel = QLineEdit()
        self.txt_tel.setPlaceholderText("Téléphone (optionnel)")
        form.addRow("Téléphone :", self.txt_tel)

        self.chk_sync_chauffeur = QCheckBox("Ajouter aussi dans le référentiel Chauffeurs")
        self.chk_sync_chauffeur.setChecked(profil_defaut in ("DOMICILE", "POLYVALENT"))
        self.cmb_profil.currentIndexChanged.connect(self._on_profil_changed)
        form.addRow("", self.chk_sync_chauffeur)

        lay.addLayout(form)

        hl = QHBoxLayout()
        hl.addStretch()
        btn_cancel = QPushButton("Annuler")
        btn_cancel.setProperty("secondary", True)
        btn_cancel.clicked.connect(self.reject)
        btn_ok = QPushButton("✓ Enregistrer")
        btn_ok.clicked.connect(self._save)
        hl.addWidget(btn_cancel)
        hl.addWidget(btn_ok)
        lay.addLayout(hl)

    def _on_profil_changed(self) -> None:
        p = str(self.cmb_profil.currentData() or "DOMICILE")
        self.chk_sync_chauffeur.setChecked(p in ("DOMICILE", "POLYVALENT"))

    def _save(self) -> None:
        nom = self.txt_nom.text().strip()
        if not nom:
            QMessageBox.warning(self, "Champ requis", "Saisissez le nom complet du technicien.")
            return
        profil = str(self.cmb_profil.currentData() or "DOMICILE")
        spec = self.txt_spec.text().strip()
        tel = self.txt_tel.text().strip()
        try:
            self.agent_cree = self.db.creer_agent(
                SAVAgent(
                    nom_complet=nom,
                    specialite=spec,
                    profil_technicien=profil,
                )
            )
            if self.chk_sync_chauffeur.isChecked():
                try:
                    self.db.ajouter_chauffeur(nom, tel)
                except Exception:
                    pass  # Déjà présent dans sav_chauffeurs
                self.chauffeur_ajoute = nom
            self.accept()
        except Exception as exc:
            QMessageBox.warning(self, "Technicien", str(exc))


class DialogQuickAddChauffeur(QDialog):
    """Ajout rapide d'un chauffeur avec synchronisation technicien domicile optionnelle."""

    def __init__(self, db: SAVDatabase, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.db = db
        self.chauffeur_nom: Optional[str] = None
        self.agent_cree: Optional[SAVAgent] = None

        self.setWindowTitle("Nouveau chauffeur")
        self.setFixedWidth(400)

        lay = QVBoxLayout(self)
        form = QFormLayout()

        self.txt_nom = QLineEdit()
        self.txt_nom.setPlaceholderText("Nom complet du chauffeur *")
        form.addRow("Nom complet * :", self.txt_nom)

        self.txt_tel = QLineEdit()
        self.txt_tel.setPlaceholderText("Téléphone (optionnel)")
        form.addRow("Téléphone :", self.txt_tel)

        self.cmb_camion = QComboBox()
        self.cmb_camion.addItem("Aucun camion par défaut", None)
        for cm in self.db.lister_camions():
            lbl = f"{cm['matricule']} ({cm['libelle']})" if cm.get("libelle") else str(cm["matricule"])
            self.cmb_camion.addItem(lbl, cm["id_camion"])
        form.addRow("Camion par défaut :", self.cmb_camion)

        self.chk_sync_agent = QCheckBox("Ajouter aussi comme technicien domicile")
        self.chk_sync_agent.setChecked(False)
        form.addRow("", self.chk_sync_agent)

        lay.addLayout(form)

        hl = QHBoxLayout()
        hl.addStretch()
        btn_cancel = QPushButton("Annuler")
        btn_cancel.setProperty("secondary", True)
        btn_cancel.clicked.connect(self.reject)
        btn_ok = QPushButton("✓ Enregistrer")
        btn_ok.clicked.connect(self._save)
        hl.addWidget(btn_cancel)
        hl.addWidget(btn_ok)
        lay.addLayout(hl)

    def _save(self) -> None:
        nom = self.txt_nom.text().strip()
        if not nom:
            QMessageBox.warning(self, "Champ requis", "Saisissez le nom complet du chauffeur.")
            return
        tel = self.txt_tel.text().strip()
        cam_id = self.cmb_camion.currentData()
        try:
            self.db.ajouter_chauffeur(nom, tel, id_camion_defaut=cam_id)
            self.chauffeur_nom = nom
            if self.chk_sync_agent.isChecked():
                try:
                    self.agent_cree = self.db.creer_agent(
                        SAVAgent(nom_complet=nom, specialite="Chauffeur", profil_technicien="DOMICILE")
                    )
                except Exception:
                    pass
            self.accept()
        except Exception as exc:
            QMessageBox.warning(self, "Chauffeur", str(exc))


class DialogQuickAddCamion(QDialog):
    """Ajout rapide d'un camion / matricule dans le référentiel transport."""

    def __init__(self, db: SAVDatabase, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.db = db
        self.camion_label: Optional[str] = None

        self.setWindowTitle("Nouveau camion")
        self.setFixedWidth(400)

        lay = QVBoxLayout(self)
        form = QFormLayout()

        self.txt_mat = QLineEdit()
        self.txt_mat.setPlaceholderText("Matricule (ex: 215 TU 4521) *")
        form.addRow("Matricule * :", self.txt_mat)

        self.txt_lib = QLineEdit()
        self.txt_lib.setPlaceholderText("Modèle / Libellé (ex: Isuzu NPR)")
        form.addRow("Modèle / Libellé :", self.txt_lib)

        lay.addLayout(form)

        hl = QHBoxLayout()
        hl.addStretch()
        btn_cancel = QPushButton("Annuler")
        btn_cancel.setProperty("secondary", True)
        btn_cancel.clicked.connect(self.reject)
        btn_ok = QPushButton("✓ Enregistrer")
        btn_ok.clicked.connect(self._save)
        hl.addWidget(btn_cancel)
        hl.addWidget(btn_ok)
        lay.addLayout(hl)

    def _save(self) -> None:
        mat = self.txt_mat.text().strip()
        if not mat:
            QMessageBox.warning(self, "Champ requis", "Saisissez le matricule du camion.")
            return
        lib = self.txt_lib.text().strip()
        try:
            self.db.ajouter_camion(mat, lib)
            self.camion_label = f"{mat} ({lib})" if lib else mat
            self.accept()
        except Exception as exc:
            QMessageBox.warning(self, "Camion", str(exc))
