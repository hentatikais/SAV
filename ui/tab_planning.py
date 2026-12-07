# -*- coding: utf-8 -*-
"""
ui/tab_planning.py — Onglet Planning & Tournées (Vue Jour / Semaine par technicien et camion).

Permet d'organiser les visites à domicile, enlèvements camion (`BE-`) et livraisons (`BL-SAV-`)
sans chevauchement (RG-26), de replanifier en 1 clic et d'exporter la feuille de route (Excel/CSV).
"""

from __future__ import annotations

import csv
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set

from PySide6.QtCore import QDate, QDateTime, Qt, QThreadPool
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QComboBox,
    QDateEdit,
    QDateTimeEdit,
    QDialog,
    QFileDialog,
    QFormLayout,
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

from models import StatutRdv, TypeRdv
from sav_database import SAVDatabase, ScheduleConflictError, WorkflowError
from ui.workers import AsyncWorker


def _export_rows_excel_or_csv(
    out_path: Path,
    headers: List[str],
    rows: List[List[Any]],
    sheet_title: str = "Planning",
) -> Path:
    """Exporte en `.xlsx` (si `openpyxl` est installé) ou en CSV UTF-8 BOM séparateur `;`."""
    if out_path.suffix.lower() == ".xlsx":
        try:
            import openpyxl  # type: ignore
            from openpyxl.styles import Font, PatternFill  # type: ignore

            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = sheet_title[:31]
            ws.append(headers)
            header_fill = PatternFill("solid", fgColor="1E3A5F")
            header_font = Font(bold=True, color="FFFFFF")
            for col_idx in range(1, len(headers) + 1):
                cell = ws.cell(row=1, column=col_idx)
                cell.fill = header_fill
                cell.font = header_font
            for r in rows:
                ws.append(["" if v is None else str(v) for v in r])
            for col in ws.columns:
                max_len = max(len(str(c.value or "")) for c in col)
                ws.column_dimensions[col[0].column_letter].width = min(max_len + 4, 48)
            wb.save(out_path)
            return out_path
        except ImportError:
            out_path = out_path.with_suffix(".csv")

    with out_path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(headers)
        for r in rows:
            w.writerow(["" if v is None else str(v) for v in r])
    return out_path


class DialogReplanifierRDV(QDialog):
    """Dialogue rapide de replanification d'un RDV avec contrôle RG-26 et profil technicien."""

    def __init__(
        self,
        db: SAVDatabase,
        rdv_row: Dict[str, Any],
        utilisateur: str,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.db = db
        self.rdv_row = rdv_row
        self.utilisateur = utilisateur
        self.setWindowTitle(f"Replanifier RDV — {rdv_row['numero_dossier']} ({rdv_row['type_rdv']})")
        self.setFixedWidth(440)

        lay = QVBoxLayout(self)
        info = QLabel(
            f"<b>{rdv_row['numero_dossier']}</b> — {rdv_row['nom_raison_sociale']}<br>"
            f"Type : <b>{rdv_row['type_rdv']}</b> · Adresse : {rdv_row.get('adresse') or '-'}"
        )
        info.setWordWrap(True)
        lay.addWidget(info)

        form = QFormLayout()
        dt_deb_py = datetime.fromisoformat(str(rdv_row["date_debut"])) if rdv_row.get("date_debut") else datetime.now()
        dt_fin_py = (
            datetime.fromisoformat(str(rdv_row["date_fin"]))
            if rdv_row.get("date_fin")
            else (dt_deb_py + timedelta(hours=2))
        )
        self.dt_deb = QDateTimeEdit(QDateTime.fromSecsSinceEpoch(int(dt_deb_py.timestamp())))
        self.dt_deb.setDisplayFormat("dd/MM/yyyy HH:mm")
        self.dt_deb.setCalendarPopup(True)

        self.dt_fin = QDateTimeEdit(QDateTime.fromSecsSinceEpoch(int(dt_fin_py.timestamp())))
        self.dt_fin.setDisplayFormat("dd/MM/yyyy HH:mm")
        self.dt_fin.setCalendarPopup(True)

        self.cmb_agent = QComboBox()
        self.cmb_agent.addItem("Non affecté", None)
        profil = "DOMICILE" if rdv_row["type_rdv"] == TypeRdv.VISITE.value else None
        for ag in self.db.lister_agents(profil=profil):
            tag = "Domicile/Usine" if ag.profil_technicien == "POLYVALENT" else ag.profil_technicien.title()
            self.cmb_agent.addItem(f"{ag.nom_complet} [{tag}]", ag.id_agent)
        if rdv_row.get("id_agent") is not None:
            idx = self.cmb_agent.findData(int(rdv_row["id_agent"]))
            if idx >= 0:
                self.cmb_agent.setCurrentIndex(idx)

        form.addRow("Début * :", self.dt_deb)
        form.addRow("Fin * :", self.dt_fin)
        form.addRow("Technicien / Chauffeur :", self.cmb_agent)
        self.cmb_agent.currentIndexChanged.connect(self._ajuster_creneau_libre)
        lay.addLayout(form)

        hl = QHBoxLayout()
        hl.addStretch()
        btn_cancel = QPushButton("Annuler")
        btn_cancel.setProperty("secondary", True)
        btn_cancel.clicked.connect(self.reject)
        btn_ok = QPushButton("✓ Enregistrer le créneau")
        btn_ok.clicked.connect(self._save)
        hl.addWidget(btn_cancel)
        hl.addWidget(btn_ok)
        lay.addLayout(hl)

    def _ajuster_creneau_libre(self) -> None:
        id_ag = self.cmb_agent.currentData()
        if id_ag is None:
            return
        deb = datetime.fromtimestamp(self.dt_deb.dateTime().toSecsSinceEpoch())
        fin = datetime.fromtimestamp(self.dt_fin.dateTime().toSecsSinceEpoch())
        duree_min = max(15, int((fin - deb).total_seconds() // 60)) if fin > deb else 120
        n_deb, n_fin = self.db.trouver_prochain_creneau_libre(
            int(id_ag), deb, duree_minutes=duree_min, exclude_id_rdv=int(self.rdv_row["id_rdv"])
        )
        if n_deb != deb or n_fin != fin:
            self.dt_deb.setDateTime(QDateTime.fromSecsSinceEpoch(int(n_deb.timestamp())))
            self.dt_fin.setDateTime(QDateTime.fromSecsSinceEpoch(int(n_fin.timestamp())))

    def _save(self) -> None:
        deb = datetime.fromtimestamp(self.dt_deb.dateTime().toSecsSinceEpoch())
        fin = datetime.fromtimestamp(self.dt_fin.dateTime().toSecsSinceEpoch())
        try:
            self.db.replanifier_rdv(
                int(self.rdv_row["id_rdv"]),
                deb,
                fin,
                id_agent=self.cmb_agent.currentData(),
                utilisateur=self.utilisateur,
                auto_decaler_conflit=True,
            )
            self.accept()
        except (ScheduleConflictError, WorkflowError, ValueError) as exc:
            QMessageBox.warning(self, "Replanification refusée", str(exc))


class PlanningTourneesTab(QWidget):
    """Onglet Planning visuel (Jour / Semaine) pour visites à domicile, enlèvements et livraisons."""

    def __init__(
        self,
        db: SAVDatabase,
        utilisateur: str,
        on_open_dossier: Optional[Callable[[int], None]] = None,
        forced_agent_id: Optional[int] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.db = db
        self.utilisateur = utilisateur
        self.on_open_dossier = on_open_dossier
        self.forced_agent_id = forced_agent_id
        self.pool = QThreadPool.globalInstance()
        self._active_workers: Set[AsyncWorker] = set()
        self._rows_cache: List[Dict[str, Any]] = []
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)

        # Ligne 1 : Navigation Jour / Semaine
        nav = QHBoxLayout()
        self.cmb_vue = QComboBox()
        self.cmb_vue.addItem("Vue Semaine (7 jours)", "SEMAINE")
        self.cmb_vue.addItem("Vue Jour", "JOUR")
        self.cmb_vue.currentIndexChanged.connect(self.refresh_async)

        btn_prev = QPushButton("◀")
        btn_prev.setProperty("secondary", True)
        btn_prev.setProperty("compact", True)
        btn_prev.setFixedWidth(40)
        btn_prev.clicked.connect(lambda: self._shift_date(-1))

        self.dt_ref = QDateEdit(QDate.currentDate())
        self.dt_ref.setDisplayFormat("dd/MM/yyyy")
        self.dt_ref.setCalendarPopup(True)
        self.dt_ref.dateChanged.connect(lambda _d: self.refresh_async())

        btn_today = QPushButton("Aujourd'hui")
        btn_today.setProperty("secondary", True)
        btn_today.clicked.connect(self._goto_today)

        btn_next = QPushButton("▶")
        btn_next.setProperty("secondary", True)
        btn_next.setProperty("compact", True)
        btn_next.setFixedWidth(40)
        btn_next.clicked.connect(lambda: self._shift_date(1))

        self.lbl_periode = QLabel("")
        self.lbl_periode.setStyleSheet("font-weight: 700; padding: 0 8px;")

        btn_export = QPushButton("📤 Feuille de route (Excel / CSV)")
        btn_export.setProperty("secondary", True)
        btn_export.clicked.connect(self._export_feuille_route)

        nav.addWidget(self.cmb_vue)
        nav.addWidget(btn_prev)
        nav.addWidget(self.dt_ref)
        nav.addWidget(btn_today)
        nav.addWidget(btn_next)
        nav.addWidget(self.lbl_periode, 1)
        nav.addWidget(btn_export)
        root.addLayout(nav)

        # Ligne 2 : Filtres Type RDV, Technicien, Camion, Statut RDV
        flt = QHBoxLayout()
        self.cmb_type = QComboBox()
        self.cmb_type.addItem("Tous types", None)
        self.cmb_type.addItem("🏠 Visite domicile", TypeRdv.VISITE)
        self.cmb_type.addItem("🚚 Enlèvement (BE-)", TypeRdv.ENLEVEMENT)
        self.cmb_type.addItem("📦 Livraison (BL-)", TypeRdv.LIVRAISON)
        self.cmb_type.currentIndexChanged.connect(self.refresh_async)

        self.cmb_agent = QComboBox()
        self._reload_filter_combos()
        self.cmb_agent.currentIndexChanged.connect(self.refresh_async)

        self.cmb_camion = QComboBox()
        self._reload_camion_combo()
        self.cmb_camion.currentIndexChanged.connect(self.refresh_async)

        self.cmb_statut_rdv = QComboBox()
        self.cmb_statut_rdv.addItem("Tous statuts RDV", None)
        for sr in StatutRdv:
            self.cmb_statut_rdv.addItem(sr.value, sr)
        self.cmb_statut_rdv.currentIndexChanged.connect(self.refresh_async)

        btn_ref = QPushButton("↻ Actualiser")
        btn_ref.setProperty("secondary", True)
        btn_ref.clicked.connect(self.refresh_async)

        flt.addWidget(QLabel("Type :"))
        flt.addWidget(self.cmb_type, 1)
        flt.addWidget(QLabel("Technicien :"))
        flt.addWidget(self.cmb_agent, 1)
        flt.addWidget(QLabel("Camion :"))
        flt.addWidget(self.cmb_camion, 1)
        flt.addWidget(QLabel("Statut :"))
        flt.addWidget(self.cmb_statut_rdv, 1)
        flt.addWidget(btn_ref)
        root.addLayout(flt)

        # Bandeau résumé de charge
        self.lbl_charge = QLabel("")
        self.lbl_charge.setWordWrap(True)
        self.lbl_charge.setStyleSheet("padding: 6px 10px; background: #F1F5F9; color: #1E293B; border-radius: 6px; font-weight: 600;")
        root.addWidget(self.lbl_charge)

        # Tableau Planning
        self.table = QTableWidget(0, 10)
        self.table.setHorizontalHeaderLabels(
            ["Date", "Créneau", "Type", "Statut RDV", "N° Dossier", "Client", "Téléphone", "Adresse", "Technicien / Chauffeur", "Camion"]
        )
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.itemDoubleClicked.connect(self._open_selected_dossier)
        root.addWidget(self.table, 1)

        # Actions bas de page
        act = QHBoxLayout()
        btn_open = QPushButton("➡ Ouvrir le dossier SAV")
        btn_open.clicked.connect(self._open_selected_dossier)
        btn_replan = QPushButton("🕒 Replanifier le RDV sélectionné")
        btn_replan.setProperty("secondary", True)
        btn_replan.clicked.connect(self._replan_selected_rdv)
        act.addWidget(btn_open)
        act.addWidget(btn_replan)
        act.addStretch()
        root.addLayout(act)

    def _reload_filter_combos(self) -> None:
        cur_val = self.cmb_agent.currentData() if self.cmb_agent.count() > 0 else None
        self.cmb_agent.blockSignals(True)
        self.cmb_agent.clear()
        self.cmb_agent.addItem("Tous techniciens", None)
        for ag in self.db.lister_agents(profil="DOMICILE"):
            tag = "Domicile/Usine" if ag.profil_technicien == "POLYVALENT" else "Domicile"
            self.cmb_agent.addItem(f"{ag.nom_complet} [{tag}]", ag.id_agent)
        if self.forced_agent_id is not None:
            idx = self.cmb_agent.findData(self.forced_agent_id)
            if idx >= 0:
                self.cmb_agent.setCurrentIndex(idx)
            self.cmb_agent.setEnabled(False)
        elif cur_val is not None:
            idx = self.cmb_agent.findData(cur_val)
            if idx >= 0:
                self.cmb_agent.setCurrentIndex(idx)
        self.cmb_agent.blockSignals(False)

    def _reload_camion_combo(self) -> None:
        cur_val = self.cmb_camion.currentData() if self.cmb_camion.count() > 0 else None
        self.cmb_camion.blockSignals(True)
        self.cmb_camion.clear()
        self.cmb_camion.addItem("Tous camions", None)
        for cm in self.db.lister_camions():
            mat = str(cm["matricule"])
            lbl = f"{mat} ({cm['libelle']})" if cm.get("libelle") else mat
            self.cmb_camion.addItem(lbl, mat)
        if cur_val is not None:
            idx = self.cmb_camion.findData(cur_val)
            if idx >= 0:
                self.cmb_camion.setCurrentIndex(idx)
        self.cmb_camion.blockSignals(False)

    def _periode_courante(self) -> tuple[date, date]:
        qd = self.dt_ref.date()
        d_ref = date(qd.year(), qd.month(), qd.day())
        if self.cmb_vue.currentData() == "JOUR":
            return d_ref, d_ref
        lundi = d_ref - timedelta(days=d_ref.weekday())
        dimanche = lundi + timedelta(days=6)
        return lundi, dimanche

    def _shift_date(self, direction: int) -> None:
        step = 1 if self.cmb_vue.currentData() == "JOUR" else 7
        self.dt_ref.setDate(self.dt_ref.date().addDays(direction * step))

    def _goto_today(self) -> None:
        self.dt_ref.setDate(QDate.currentDate())

    def refresh_async(self) -> None:
        d1, d2 = self._periode_courante()
        if d1 == d2:
            self.lbl_periode.setText(f"Journée du {d1.strftime('%d/%m/%Y')}")
        else:
            self.lbl_periode.setText(f"Semaine du {d1.strftime('%d/%m/%Y')} au {d2.strftime('%d/%m/%Y')}")

        t_rdv = self.cmb_type.currentData()
        id_ag = self.forced_agent_id if self.forced_agent_id is not None else self.cmb_agent.currentData()
        cam = self.cmb_camion.currentData()
        st_rdv = self.cmb_statut_rdv.currentData()

        worker = AsyncWorker(
            self.db.lister_planning_rdv,
            date_debut=d1,
            date_fin=d2,
            type_rdv=t_rdv,
            id_agent=id_ag,
            camion=cam,
            statut_rdv=st_rdv,
        )
        self._active_workers.add(worker)
        worker.signals.finished.connect(self._populate)
        worker.signals.error.connect(self._on_error)
        self.pool.start(worker)

    def _on_error(self, exc: Exception) -> None:
        if len(self._active_workers) > 20:
            self._active_workers.clear()
        QMessageBox.warning(self, "Erreur Planning", str(exc))

    def _populate(self, rows: List[Dict[str, Any]]) -> None:
        if len(self._active_workers) > 20:
            self._active_workers.clear()
        self._rows_cache = rows
        self.table.setRowCount(len(rows))

        by_agent: Counter[str] = Counter()
        by_camion: Counter[str] = Counter()
        colors = {
            "VISITE": (QColor("#DBEAFE"), QColor("#1E3A8A")),
            "ENLEVEMENT": (QColor("#FEF3C7"), QColor("#92400E")),
            "LIVRAISON": (QColor("#DCFCE7"), QColor("#166534")),
        }

        for i, r in enumerate(rows):
            d_deb = str(r.get("date_debut") or "")
            d_fin = str(r.get("date_fin") or "")
            jour = d_deb[:10]
            h_deb = d_deb[11:16] if len(d_deb) >= 16 else ""
            h_fin = d_fin[11:16] if len(d_fin) >= 16 else ""
            creneau = f"{h_deb} → {h_fin}" if h_fin else (h_deb or "-")
            tech = r.get("nom_agent") or r.get("chauffeur") or "Non affecté"
            cam = r.get("camion") or "-"
            by_agent[str(tech)] += 1
            if cam != "-":
                by_camion[str(cam)] += 1

            vals = [
                jour,
                creneau,
                r["type_rdv"],
                r["statut_rdv"],
                r["numero_dossier"],
                r["nom_raison_sociale"],
                r.get("telephone") or "-",
                r.get("adresse") or "-",
                tech,
                cam,
            ]
            bg, fg = colors.get(str(r["type_rdv"]), (None, None))
            if r["statut_rdv"] == StatutRdv.CLIENT_ABSENT.value:
                bg, fg = QColor("#FEE2E2"), QColor("#991B1B")

            for j, v in enumerate(vals):
                it = QTableWidgetItem(str(v))
                if bg is not None and fg is not None and j in (2, 3):
                    it.setBackground(bg)
                    it.setForeground(fg)
                self.table.setItem(i, j, it)

        if not rows:
            self.lbl_charge.setText("Aucun rendez-vous sur cette période.")
        else:
            ag_txt = "  ·  ".join(f"{k}: {v}" for k, v in by_agent.most_common(6))
            cam_txt = ("  |  Camions : " + ", ".join(f"{k} ({v})" for k, v in by_camion.most_common(4))) if by_camion else ""
            self.lbl_charge.setText(f"📅 {len(rows)} RDV  —  Charge : {ag_txt}{cam_txt}")

    def _selected_row(self) -> Optional[Dict[str, Any]]:
        idx = self.table.currentRow()
        if idx < 0 or idx >= len(self._rows_cache):
            return None
        return self._rows_cache[idx]

    def _open_selected_dossier(self) -> None:
        row = self._selected_row()
        if not row:
            QMessageBox.information(self, "Planning", "Sélectionnez un rendez-vous dans le planning.")
            return
        if self.on_open_dossier is not None:
            self.on_open_dossier(int(row["id_reclamation"]))

    def _replan_selected_rdv(self) -> None:
        row = self._selected_row()
        if not row:
            QMessageBox.information(self, "Planning", "Sélectionnez un rendez-vous à replanifier.")
            return
        dlg = DialogReplanifierRDV(self.db, row, self.utilisateur, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.refresh_async()

    def _export_feuille_route(self) -> None:
        if not self._rows_cache:
            QMessageBox.information(self, "Export Planning", "Aucun rendez-vous à exporter sur la période affichée.")
            return
        d1, d2 = self._periode_courante()
        default_name = f"Feuille_Route_SAV_{d1.isoformat()}_{d2.isoformat()}.xlsx"
        fname, _ = QFileDialog.getSaveFileName(
            self,
            "Exporter la feuille de route",
            default_name,
            "Excel (*.xlsx);;CSV Excel (*.csv)",
        )
        if not fname:
            return
        headers = ["Date", "Créneau", "Type RDV", "Statut RDV", "N° Dossier", "N° BC", "Client", "Téléphone", "Adresse", "Technicien / Chauffeur", "Camion", "Note"]
        data_rows = []
        for r in self._rows_cache:
            d_deb = str(r.get("date_debut") or "")
            d_fin = str(r.get("date_fin") or "")
            creneau = f"{d_deb[11:16]} - {d_fin[11:16]}" if len(d_fin) >= 16 else d_deb[11:16]
            data_rows.append([
                d_deb[:10],
                creneau,
                r["type_rdv"],
                r["statut_rdv"],
                r["numero_dossier"],
                r.get("numero_bc_erp") or "",
                r["nom_raison_sociale"],
                r.get("telephone") or "",
                r.get("adresse") or "",
                r.get("nom_agent") or r.get("chauffeur") or "",
                r.get("camion") or "",
                r.get("compte_rendu") or "",
            ])
        try:
            saved = _export_rows_excel_or_csv(Path(fname), headers, data_rows, sheet_title="Feuille_Route")
            QMessageBox.information(self, "Export réussi", f"Feuille de route enregistrée :\n{saved}")
        except Exception as exc:
            QMessageBox.critical(self, "Erreur export", str(exc))
