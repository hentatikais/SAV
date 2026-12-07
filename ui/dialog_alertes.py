# -*- coding: utf-8 -*-
"""
ui/dialog_alertes.py — Centre d'Alertes SAV Desktop (BR non effectué, retard réparation, retard livraison).
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

ALERTE_LABELS = {
    "BR_NON_EFFECTUE": "Bon de Retour non effectué",
    "RETARD_REPARATION": "Retard de réparation",
    "RETARD_LIVRAISON": "Retard de livraison",
}


class DialogAlertesSAV(QDialog):
    """Fenêtre listant toutes les alertes SAV actives avec filtrage par type."""

    def __init__(
        self,
        alertes: List[Dict[str, Any]],
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._alertes = alertes
        self.selected_numero_dossier: Optional[str] = None
        self.setWindowTitle(f"🚨 Centre d'Alertes SAV ({len(alertes)} alerte(s))")
        self.resize(920, 480)
        self._build_ui()
        self._populate()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)

        bar = QHBoxLayout()
        bar.addWidget(QLabel("Filtrer par type d'alerte :"))
        self.cmb_filter = QComboBox()
        self.cmb_filter.addItem("Toutes les alertes", None)
        for code, label in ALERTE_LABELS.items():
            self.cmb_filter.addItem(label, code)
        self.cmb_filter.currentIndexChanged.connect(self._populate)
        bar.addWidget(self.cmb_filter)
        bar.addStretch()
        bar.addWidget(QLabel("Double-cliquez sur une alerte pour ouvrir le dossier."))
        root.addLayout(bar)

        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(
            ["Gravité", "Type d'alerte", "N° Dossier", "Client", "Téléphone", "Retard (j)", "Détail"]
        )
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.itemDoubleClicked.connect(self._on_double_click)
        root.addWidget(self.table, 1)

        hl = QHBoxLayout()
        hl.addStretch()
        btn_close = QPushButton("Fermer")
        btn_close.clicked.connect(self.accept)
        hl.addWidget(btn_close)
        root.addLayout(hl)

    def _populate(self) -> None:
        filtre = self.cmb_filter.currentData()
        items = [a for a in self._alertes if not filtre or a["type_alerte"] == filtre]
        self.table.setRowCount(len(items))
        for i, a in enumerate(items):
            vals = [
                a["gravite"],
                ALERTE_LABELS.get(a["type_alerte"], a["type_alerte"]),
                a["numero_dossier"],
                a["client"],
                a["telephone"],
                f"{a['jours_retard']} j",
                a["message"],
            ]
            bg = QColor("#FEE2E2") if a["gravite"] == "CRITIQUE" else QColor("#FEF3C7")
            fg = QColor("#991B1B") if a["gravite"] == "CRITIQUE" else QColor("#92400E")
            for j, v in enumerate(vals):
                it = QTableWidgetItem(str(v))
                it.setBackground(bg)
                it.setForeground(fg)
                self.table.setItem(i, j, it)

    def _on_double_click(self) -> None:
        row = self.table.currentRow()
        if row >= 0:
            item = self.table.item(row, 2)
            if item:
                self.selected_numero_dossier = item.text()
                self.accept()
