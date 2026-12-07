# -*- coding: utf-8 -*-
"""
ui/dialog_garanties.py — Configuration de la période de garantie (défaut global & par famille d'articles).
"""

from __future__ import annotations

from typing import Optional

from PySide6.QtWidgets import (
    QDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from sav_database import SAVDatabase


class DialogParametresGarantie(QDialog):
    """Fenêtre de paramétrage de la durée de garantie (globale et par famille Polysoft)."""

    def __init__(self, db: SAVDatabase, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.db = db
        self.setWindowTitle("Paramètres de Garantie SAV")
        self.resize(520, 440)
        self._build_ui()
        self._load_data()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)

        grp_def = QGroupBox("Durée de garantie par défaut")
        form = QFormLayout(grp_def)
        hl_def = QHBoxLayout()
        self.spn_defaut = QSpinBox()
        self.spn_defaut.setRange(0, 120)
        self.spn_defaut.setSuffix(" mois")
        btn_save_def = QPushButton("Enregistrer")
        btn_save_def.clicked.connect(self._save_default)
        hl_def.addWidget(self.spn_defaut)
        hl_def.addWidget(btn_save_def)
        form.addRow("Garantie par défaut :", hl_def)
        root.addWidget(grp_def)

        grp_fam = QGroupBox("Règles spécifiques par famille d'articles (prioritaires sur le défaut)")
        vl_fam = QVBoxLayout(grp_fam)
        hl_add = QHBoxLayout()
        self.txt_famille = QLineEdit()
        self.txt_famille.setPlaceholderText("Code / Nom famille (ex: SALON, LITERIE)")
        self.spn_fam_mois = QSpinBox()
        self.spn_fam_mois.setRange(0, 120)
        self.spn_fam_mois.setValue(24)
        self.spn_fam_mois.setSuffix(" mois")
        btn_add = QPushButton("+ Ajouter / Modifier")
        btn_add.clicked.connect(self._add_famille)
        hl_add.addWidget(self.txt_famille, 2)
        hl_add.addWidget(self.spn_fam_mois, 1)
        hl_add.addWidget(btn_add)
        vl_fam.addLayout(hl_add)

        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels(["Famille d'articles", "Durée garantie (mois)"])
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        vl_fam.addWidget(self.table, 1)

        hl_del = QHBoxLayout()
        btn_del = QPushButton("Supprimer la règle sélectionnée")
        btn_del.setProperty("secondary", True)
        btn_del.clicked.connect(self._delete_famille)
        hl_del.addWidget(btn_del)
        hl_del.addStretch()
        btn_close = QPushButton("Fermer")
        btn_close.clicked.connect(self.accept)
        hl_del.addWidget(btn_close)
        vl_fam.addLayout(hl_del)
        root.addWidget(grp_fam, 1)

    def _load_data(self) -> None:
        self.spn_defaut.setValue(self.db.get_duree_garantie_defaut_mois())
        rows = self.db.lister_garanties_familles()
        self.table.setRowCount(len(rows))
        for i, r in enumerate(rows):
            self.table.setItem(i, 0, QTableWidgetItem(str(r["famille"])))
            self.table.setItem(i, 1, QTableWidgetItem(f"{r['duree_mois']} mois"))

    def _save_default(self) -> None:
        self.db.set_duree_garantie_defaut_mois(self.spn_defaut.value())
        QMessageBox.information(
            self,
            "Enregistré",
            f"Durée de garantie par défaut mise à jour : {self.spn_defaut.value()} mois.",
        )

    def _add_famille(self) -> None:
        fam = self.txt_famille.text().strip()
        if not fam:
            return
        self.db.definir_garantie_famille(fam, self.spn_fam_mois.value())
        self.txt_famille.clear()
        self._load_data()

    def _delete_famille(self) -> None:
        row = self.table.currentRow()
        if row < 0:
            return
        it = self.table.item(row, 0)
        if it:
            self.db.supprimer_garantie_famille(it.text())
            self._load_data()
