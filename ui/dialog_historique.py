# -*- coding: utf-8 -*-
"""
ui/dialog_historique.py — Consultation de l'historique SAV par Client et par Bon de Commande.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from models import SAVReclamation
from sav_database import SAVDatabase


class _HistoriqueListWidget(QWidget):
    """Tableau des dossiers SAV + détail chronologique des étapes au clic."""

    def __init__(self, dossiers: List[Dict[str, Any]], parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._dossiers = dossiers
        lay = QVBoxLayout(self)

        self.table = QTableWidget(len(dossiers), 7)
        self.table.setHorizontalHeaderLabels(
            ["N° Dossier", "N° BC", "Date ouverture", "Statut", "Technicien", "Réouvertures", "Articles"]
        )
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.itemSelectionChanged.connect(self._show_detail)

        for i, d in enumerate(dossiers):
            arts = ", ".join(a["designation"] for a in d.get("articles", [])) or "-"
            vals = [
                d["numero_dossier"],
                d.get("numero_bc_erp") or "Hors ERP",
                str(d["date_creation"])[:16],
                d["statut_global"],
                d.get("nom_agent") or "Non affecté",
                str(d.get("nb_reouvertures", 0)),
                arts,
            ]
            for j, v in enumerate(vals):
                self.table.setItem(i, j, QTableWidgetItem(str(v)))

        lay.addWidget(self.table, 2)
        lay.addWidget(QLabel("Chronologie & Détails du dossier sélectionné :"))
        self.txt_detail = QTextEdit()
        self.txt_detail.setReadOnly(True)
        lay.addWidget(self.txt_detail, 1)

        if dossiers:
            self.table.selectRow(0)

    def _show_detail(self) -> None:
        idx = self.table.currentRow()
        if idx < 0 or idx >= len(self._dossiers):
            return
        d = self._dossiers[idx]
        lines = [f"=== {d['numero_dossier']} ({d['statut_global']}) ==="]
        for a in d.get("articles", []):
            part = f" [{a['libelle_partie']}]" if a.get("libelle_partie") else ""
            lines.append(f"• {a['designation']}{part} ({a['type_garantie_retenu']})")
            if a.get("description_panne"):
                lines.append(f"  Constat : {a['description_panne']}")
        lines.append("\n--- Journal des transitions ---")
        for e in d.get("etapes", []):
            src = e.get("ancien_statut") or "CRÉATION"
            com = f" — {e['commentaire_technique']}" if e.get("commentaire_technique") else ""
            lines.append(f"[{str(e['date_changement'])[:16]}] {src} → {e['nouveau_statut']} ({e['utilisateur_action']}){com}")
        self.txt_detail.setPlainText("\n".join(lines))


class DialogHistoriqueClientBC(QDialog):
    """Fenêtre d'historique SAV complet par Client et par Bon de Commande."""

    def __init__(
        self,
        db: SAVDatabase,
        reclamation: SAVReclamation,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(
            f"📜 Historique SAV — {reclamation.client.nom_raison_sociale}"
            + (f" | BC {reclamation.numero_bc_erp}" if reclamation.numero_bc_erp else "")
        )
        self.resize(920, 580)

        root = QVBoxLayout(self)
        tabs = QTabWidget()

        hist_client = db.lister_historique_client_bc(id_client_sav=reclamation.client.id_client_sav)
        tabs.addTab(
            _HistoriqueListWidget(hist_client, parent=self),
            f"Historique Client ({len(hist_client)} dossier(s))",
        )

        if reclamation.numero_bc_erp:
            hist_bc = db.lister_historique_client_bc(numero_bc_erp=reclamation.numero_bc_erp)
            tabs.addTab(
                _HistoriqueListWidget(hist_bc, parent=self),
                f"Historique BC {reclamation.numero_bc_erp} ({len(hist_bc)} dossier(s))",
            )

        root.addWidget(tabs, 1)
        hl = QHBoxLayout()
        hl.addStretch()
        btn_close = QPushButton("Fermer")
        btn_close.clicked.connect(self.accept)
        hl.addWidget(btn_close)
        root.addLayout(hl)
