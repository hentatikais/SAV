# -*- coding: utf-8 -*-
"""
ui/tab_pilotage.py — Onglet Pilotage Délais par Étape & Retours Fournisseurs (Refacturation Garantie).

Exploite `sav_historique_statuts`, `sav_reclamation_lignes` et `sav_pieces_consommees` pour :
  - Mesurer les délais moyens / médians / max de chaque phase du circuit SAV.
  - Regrouper les pannes par fournisseur (avec coût pièces atelier TND) pour les dossiers de garantie fabricant.
  - Exporter le rapport complet en Excel (`.xlsx` multi-onglets) ou CSV.
"""

from __future__ import annotations

import csv
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from PySide6.QtCore import QDate, QThreadPool
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateEdit,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from models import format_tnd
from sav_database import SAVDatabase
from ui.workers import AsyncWorker


class PilotageDelaisFournisseursTab(QWidget):
    """Onglet analytique des délais SAV par étape et des retours fournisseurs."""

    def __init__(self, db: SAVDatabase, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.db = db
        self.pool = QThreadPool.globalInstance()
        self._active_workers: Set[AsyncWorker] = set()
        self._delais_cache: List[Dict[str, Any]] = []
        self._fourn_cache: List[Dict[str, Any]] = []
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)

        # Barre de période et options
        bar = QHBoxLayout()
        self.cmb_periode = QComboBox()
        self.cmb_periode.addItem("Toutes les dates", "ALL")
        self.cmb_periode.addItem("30 derniers jours", "30J")
        self.cmb_periode.addItem("90 derniers jours", "90J")
        self.cmb_periode.addItem("Année en cours", "ANNEE")
        self.cmb_periode.addItem("Période personnalisée", "CUSTOM")
        self.cmb_periode.currentIndexChanged.connect(self._on_periode_changed)

        self.dt_debut = QDateEdit(QDate.currentDate().addDays(-90))
        self.dt_debut.setDisplayFormat("dd/MM/yyyy")
        self.dt_debut.setCalendarPopup(True)
        self.dt_debut.setEnabled(False)

        self.dt_fin = QDateEdit(QDate.currentDate())
        self.dt_fin.setDisplayFormat("dd/MM/yyyy")
        self.dt_fin.setCalendarPopup(True)
        self.dt_fin.setEnabled(False)

        self.chk_garantie_only = QCheckBox("Fournisseurs : Sous garantie uniquement")
        self.chk_garantie_only.setChecked(True)
        self.chk_garantie_only.toggled.connect(self.refresh_async)

        btn_calc = QPushButton("↻ Actualiser")
        btn_calc.clicked.connect(self.refresh_async)

        btn_exp = QPushButton("📤 Exporter Rapport (Excel / CSV)")
        btn_exp.setProperty("secondary", True)
        btn_exp.clicked.connect(self._export_rapport)

        bar.addWidget(QLabel("Période :"))
        bar.addWidget(self.cmb_periode)
        bar.addWidget(QLabel("Du :"))
        bar.addWidget(self.dt_debut)
        bar.addWidget(QLabel("Au :"))
        bar.addWidget(self.dt_fin)
        bar.addWidget(self.chk_garantie_only)
        bar.addStretch()
        bar.addWidget(btn_calc)
        bar.addWidget(btn_exp)
        root.addLayout(bar)

        # Section 1 : Délais par étape
        grp_del = QGroupBox("1. Délais moyens par étape du circuit SAV (sav_historique_statuts)")
        vl_del = QVBoxLayout(grp_del)
        self.tbl_delais = QTableWidget(0, 5)
        self.tbl_delais.setHorizontalHeaderLabels(
            ["Étape / Phase", "Dossiers mesurés", "Moyenne", "Médiane", "Maximum"]
        )
        self.tbl_delais.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.tbl_delais.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.tbl_delais.setMaximumHeight(210)
        vl_del.addWidget(self.tbl_delais)
        root.addWidget(grp_del)

        # Section 2 : Retours par fournisseur
        grp_f = QGroupBox("2. Pannes & Retours par Fournisseur (appui prise en charge / refacturation fabricant)")
        vl_f = QVBoxLayout(grp_f)
        self.tbl_fourn = QTableWidget(0, 7)
        self.tbl_fourn.setHorizontalHeaderLabels(
            ["Fournisseur", "Dossiers", "Lignes", "Sous garantie", "Hors garantie", "Qté totale", "Coût pièces atelier"]
        )
        self.tbl_fourn.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.tbl_fourn.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        vl_f.addWidget(self.tbl_fourn)
        root.addWidget(grp_f, 1)

    def _on_periode_changed(self) -> None:
        is_custom = self.cmb_periode.currentData() == "CUSTOM"
        self.dt_debut.setEnabled(is_custom)
        self.dt_fin.setEnabled(is_custom)
        self.refresh_async()

    def _resolve_dates(self) -> tuple[Optional[date], Optional[date]]:
        mode = self.cmb_periode.currentData()
        today = date.today()
        if mode == "30J":
            return today - timedelta(days=30), today
        if mode == "90J":
            return today - timedelta(days=90), today
        if mode == "ANNEE":
            return date(today.year, 1, 1), today
        if mode == "CUSTOM":
            q1, q2 = self.dt_debut.date(), self.dt_fin.date()
            return date(q1.year(), q1.month(), q1.day()), date(q2.year(), q2.month(), q2.day())
        return None, None

    def refresh_async(self) -> None:
        d1, d2 = self._resolve_dates()
        sg_only = self.chk_garantie_only.isChecked()

        def _compute():
            return (
                self.db.calculer_delais_etapes(date_debut=d1, date_fin=d2),
                self.db.calculer_retours_fournisseurs(date_debut=d1, date_fin=d2, sous_garantie_seulement=sg_only),
            )

        worker = AsyncWorker(_compute)
        self._active_workers.add(worker)
        worker.signals.finished.connect(self._populate)
        worker.signals.error.connect(self._on_error)
        self.pool.start(worker)

    def _on_error(self, exc: Exception) -> None:
        if len(self._active_workers) > 20:
            self._active_workers.clear()
        QMessageBox.warning(self, "Erreur Pilotage", str(exc))

    @staticmethod
    def _fmt_duree(jours: float, heures: float, nb: int) -> str:
        if nb == 0:
            return "-"
        if jours >= 1.0:
            return f"{jours:.1f} j ({heures:.0f} h)"
        return f"{heures:.1f} h"

    def _populate(self, data: tuple[List[Dict[str, Any]], List[Dict[str, Any]]]) -> None:
        if len(self._active_workers) > 20:
            self._active_workers.clear()
        delais, fourns = data
        self._delais_cache = delais
        self._fourn_cache = fourns

        self.tbl_delais.setRowCount(len(delais))
        for i, d in enumerate(delais):
            n = int(d["nb_dossiers"])
            vals = [
                d["etape"],
                str(n),
                self._fmt_duree(d["moyenne_jours"], d["moyenne_heures"], n),
                self._fmt_duree(d["mediane_jours"], d["mediane_heures"], n),
                self._fmt_duree(d["max_jours"], d["max_heures"], n),
            ]
            for j, v in enumerate(vals):
                self.tbl_delais.setItem(i, j, QTableWidgetItem(v))

        self.tbl_fourn.setRowCount(len(fourns))
        for i, f in enumerate(fourns):
            vals = [
                f["fournisseur"],
                str(f["nb_dossiers"]),
                str(f["nb_lignes"]),
                str(f["nb_sous_garantie"]),
                str(f["nb_hors_garantie"]),
                f"{f['quantite_totale']:g}",
                format_tnd(f["cout_pieces_tnd"]),
            ]
            for j, v in enumerate(vals):
                self.tbl_fourn.setItem(i, j, QTableWidgetItem(v))

    def _export_rapport(self) -> None:
        if not self._delais_cache and not self._fourn_cache:
            QMessageBox.information(self, "Export", "Aucune donnée à exporter.")
            return
        fname, _ = QFileDialog.getSaveFileName(
            self,
            "Exporter le rapport Délais & Fournisseurs",
            f"Rapport_SAV_Delais_Fournisseurs_{date.today().isoformat()}.xlsx",
            "Excel (*.xlsx);;CSV Excel (*.csv)",
        )
        if not fname:
            return
        out_path = Path(fname)
        try:
            if out_path.suffix.lower() == ".xlsx":
                try:
                    import openpyxl  # type: ignore
                    from openpyxl.styles import Font, PatternFill  # type: ignore

                    wb = openpyxl.Workbook()
                    h_fill = PatternFill("solid", fgColor="1E3A5F")
                    h_font = Font(bold=True, color="FFFFFF")

                    ws1 = wb.active
                    ws1.title = "Delais_Etapes"
                    h1 = ["Étape", "Nb Dossiers", "Moyenne (jours)", "Moyenne (heures)", "Médiane (jours)", "Max (jours)"]
                    ws1.append(h1)
                    for c in range(1, len(h1) + 1):
                        ws1.cell(1, c).fill = h_fill
                        ws1.cell(1, c).font = h_font
                    for d in self._delais_cache:
                        ws1.append([d["etape"], d["nb_dossiers"], d["moyenne_jours"], d["moyenne_heures"], d["mediane_jours"], d["max_jours"]])

                    ws2 = wb.create_sheet("Retours_Fournisseurs")
                    h2 = ["Fournisseur", "Dossiers", "Lignes", "Sous garantie", "Hors garantie", "Externe", "Qté totale", "Coût pièces (TND)"]
                    ws2.append(h2)
                    for c in range(1, len(h2) + 1):
                        ws2.cell(1, c).fill = h_fill
                        ws2.cell(1, c).font = h_font
                    for f in self._fourn_cache:
                        ws2.append([
                            f["fournisseur"], f["nb_dossiers"], f["nb_lignes"],
                            f["nb_sous_garantie"], f["nb_hors_garantie"], f["nb_externe"],
                            float(f["quantite_totale"]), str(f["cout_pieces_tnd"]),
                        ])

                    for ws in (ws1, ws2):
                        for col in ws.columns:
                            w = max(len(str(c.value or "")) for c in col)
                            ws.column_dimensions[col[0].column_letter].width = min(w + 4, 44)
                    wb.save(out_path)
                    QMessageBox.information(self, "Export réussi", f"Rapport Excel enregistré :\n{out_path}")
                    return
                except ImportError:
                    out_path = out_path.with_suffix(".csv")

            with out_path.open("w", encoding="utf-8-sig", newline="") as fp:
                w = csv.writer(fp, delimiter=";")
                w.writerow(["=== DELAIS PAR ETAPE ==="])
                w.writerow(["Étape", "Nb Dossiers", "Moyenne (j)", "Moyenne (h)", "Médiane (j)", "Max (j)"])
                for d in self._delais_cache:
                    w.writerow([d["etape"], d["nb_dossiers"], d["moyenne_jours"], d["moyenne_heures"], d["mediane_jours"], d["max_jours"]])
                w.writerow([])
                w.writerow(["=== RETOURS FOURNISSEURS ==="])
                w.writerow(["Fournisseur", "Dossiers", "Lignes", "Sous garantie", "Hors garantie", "Externe", "Qté totale", "Coût pièces (TND)"])
                for f in self._fourn_cache:
                    w.writerow([
                        f["fournisseur"], f["nb_dossiers"], f["nb_lignes"],
                        f["nb_sous_garantie"], f["nb_hors_garantie"], f["nb_externe"],
                        str(f["quantite_totale"]), str(f["cout_pieces_tnd"]),
                    ])
            QMessageBox.information(self, "Export réussi", f"Rapport CSV enregistré :\n{out_path}")
        except Exception as exc:
            QMessageBox.critical(self, "Erreur export", str(exc))
