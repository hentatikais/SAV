# -*- coding: utf-8 -*-
"""
ui/tab_dashboard.py — Tableau de bord KPI 100 % Base SAV avec PyQtGraph (§10 / Phase 3).
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any, Dict, Optional

import pyqtgraph as pg
from PySide6.QtCore import QThreadPool
from PySide6.QtWidgets import (
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from exports import exporter_comptabilite_polysoft, exporter_sorties_stock_polysoft
from models import SAVAgent, format_tnd
from sav_database import SAVDatabase
from ui.workers import AsyncWorker


class DashboardKPITab(QWidget):
    """Onglet Tableau de Bord KPI (calculs 100 % base SAV, actualisation asynchrone)."""

    def __init__(self, db: SAVDatabase, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.db = db
        self.pool = QThreadPool.globalInstance()
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)

        hl_top = QHBoxLayout()
        hl_top.addWidget(QLabel("<b>Pilotage KPI SAV (100 % Base SAV)</b>"))
        hl_top.addStretch()
        btn_add_tech = QPushButton("+ Ajouter un technicien")
        btn_add_tech.setProperty("secondary", True)
        btn_add_tech.clicked.connect(self._add_technicien)
        btn_exp_compta = QPushButton("📊 Export Comptable")
        btn_exp_compta.setProperty("secondary", True)
        btn_exp_compta.clicked.connect(self._export_comptable)
        btn_exp_stock = QPushButton("📦 Export Stock Pièces")
        btn_exp_stock.setProperty("secondary", True)
        btn_exp_stock.clicked.connect(self._export_stock)
        btn_refresh = QPushButton("Actualiser les KPI")
        btn_refresh.clicked.connect(self.refresh_async)
        hl_top.addWidget(btn_add_tech)
        hl_top.addWidget(btn_exp_compta)
        hl_top.addWidget(btn_exp_stock)
        hl_top.addWidget(btn_refresh)
        root.addLayout(hl_top)

        # Cartes KPI
        grid = QGridLayout()
        self.lbl_total = QLabel("Dossiers : 0")
        self.lbl_retards = QLabel("Retards BR : 0")
        self.lbl_ca = QLabel("CA SAV TTC : 0,000 TND")
        self.lbl_encaisse = QLabel("Encaissé : 0,000 TND")
        self.lbl_pieces = QLabel("Coût pièces : 0,000 TND")
        self.lbl_reouv = QLabel("Réouvertures : 0,00 %")

        for idx, lbl in enumerate(
            (self.lbl_total, self.lbl_retards, self.lbl_ca, self.lbl_encaisse, self.lbl_pieces, self.lbl_reouv)
        ):
            lbl.setStyleSheet("padding:10px; border:1px solid #CBD5E1; border-radius:8px; font-weight:600;")
            grid.addWidget(lbl, idx // 3, idx % 3)
        root.addLayout(grid)

        # Graphique barres PyQtGraph : Dossiers par statut
        self.plot = pg.PlotWidget(title="Répartition des dossiers par statut")
        self.plot.setBackground("w")
        self.plot.showGrid(x=False, y=True, alpha=0.3)
        root.addWidget(self.plot, 2)

        # Tableau charge par technicien
        self.tbl_agents = QTableWidget(0, 2)
        self.tbl_agents.setHorizontalHeaderLabels(["Technicien", "Dossiers actifs"])
        self.tbl_agents.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.tbl_agents.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        root.addWidget(self.tbl_agents, 1)

    def _add_technicien(self) -> None:
        nom, ok = QInputDialog.getText(self, "Nouveau technicien", "Nom complet du technicien :")
        if not ok or not nom.strip():
            return
        profils = [
            "DOMICILE — Visites à domicile",
            "USINE — Réparation atelier / usine (après BR-)",
            "POLYVALENT — Domicile & Usine",
        ]
        choix, ok_p = QInputDialog.getItem(self, "Profil technicien", "Rôle du technicien :", profils, 0, False)
        if not ok_p:
            return
        profil = choix.split(" ")[0]
        spec, ok2 = QInputDialog.getText(self, "Spécialité", "Spécialité (ex: Salon, Bois, Mécanisme) :")
        self.db.creer_agent(
            SAVAgent(
                nom_complet=nom.strip(),
                specialite=spec.strip() if ok2 else "",
                profil_technicien=profil,
            )
        )
        self.refresh_async()

    def _export_comptable(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Export Comptable Polysoft (RG-31)",
            f"export_comptable_sav_{date.today().isoformat()}.xlsx",
            "Excel (*.xlsx);;CSV (*.csv)",
        )
        if not path:
            return
        try:
            out = exporter_comptabilite_polysoft(self.db, Path(path))
            QMessageBox.information(self, "Export Comptable", f"Fichier généré : {out}")
        except Exception as exc:
            QMessageBox.critical(self, "Erreur Export", str(exc))

    def _export_stock(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Export Sorties Stock Pièces (RG-32)",
            f"sorties_stock_sav_{date.today().isoformat()}.xlsx",
            "Excel (*.xlsx);;CSV (*.csv)",
        )
        if not path:
            return
        try:
            out = exporter_sorties_stock_polysoft(self.db, Path(path), marquer_reporte=False)
            QMessageBox.information(self, "Export Stock", f"Fichier généré : {out}")
        except Exception as exc:
            QMessageBox.critical(self, "Erreur Export", str(exc))

    def refresh_async(self) -> None:
        worker = AsyncWorker(self.db.calculer_kpis)
        worker.signals.finished.connect(self._render_kpis)
        self.pool.start(worker)

    def _render_kpis(self, kpis: Dict[str, Any]) -> None:
        actifs = kpis.get("total_actifs", 0)
        self.lbl_total.setText(f"Dossiers : {kpis['total_dossiers']} ({actifs} actifs)")
        self.lbl_retards.setText(f"Retards BR : {kpis['nb_retards']}")
        self.lbl_ca.setText(f"CA SAV TTC : {format_tnd(kpis['ca_sav_ttc'])}")
        self.lbl_encaisse.setText(f"Encaissé : {format_tnd(kpis['total_encaisse'])}")
        self.lbl_pieces.setText(f"Coût pièces : {format_tnd(kpis['cout_pieces_atelier'])}")
        self.lbl_reouv.setText(f"Réouvertures : {kpis['taux_reouverture_pct']} %")

        self.plot.clear()
        par_statut: Dict[str, int] = kpis.get("par_statut", {})
        if par_statut:
            labels = list(par_statut.keys())
            values = list(par_statut.values())
            x = list(range(len(labels)))
            bar = pg.BarGraphItem(x=x, height=values, width=0.6, brush="#2563EB")
            self.plot.addItem(bar)
            self.plot.getAxis("bottom").setTicks([list(zip(x, labels))])

        agents = kpis.get("charge_agents", [])
        self.tbl_agents.setRowCount(len(agents))
        for i, row in enumerate(agents):
            self.tbl_agents.setItem(i, 0, QTableWidgetItem(str(row["agent"])))
            self.tbl_agents.setItem(i, 1, QTableWidgetItem(str(row["dossiers_actifs"])))
