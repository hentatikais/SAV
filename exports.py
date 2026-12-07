# -*- coding: utf-8 -*-
"""
exports.py — Exports périodiques vers Polysoft :
  - Export comptable Option 1 (RG-31) : devis acceptés & BL valorisés en TND (3 décimales).
  - Export état des sorties de pièces détachées atelier (RG-32) pour report de stock Polysoft.

Formats supportés : Excel (`.xlsx` via openpyxl) et CSV UTF-8-SIG (compatible Excel Windows).
"""

from __future__ import annotations

import csv
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill

from models import to_tnd
from sav_database import SAVDatabase


def _write_table_xlsx(path: Path, sheet_title: str, headers: List[str], rows: List[List[Any]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook()
    ws = wb.active
    ws.title = sheet_title

    header_fill = PatternFill(start_color="1E3A5F", end_color="1E3A5F", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True)

    ws.append(headers)
    for cell in ws[1]:
        cell.fill = header_fill
        cell.font = header_font

    for row in rows:
        ws.append(row)

    wb.save(path)
    return path


def _write_table_csv(path: Path, headers: List[str], rows: List[List[Any]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f, delimiter=";")
        writer.writerow(headers)
        writer.writerows(rows)
    return path


def exporter_comptabilite_polysoft(
    db: SAVDatabase,
    output_path: str | Path,
    date_debut: Optional[date] = None,
    date_fin: Optional[date] = None,
) -> Path:
    """
    Génère l'export comptable SAV vers Polysoft (Option 1 — RG-31).
    Les montants sont formatés exactement au millime (`0.001` TND, zéro float).
    """
    docs: List[Dict[str, Any]] = db.lister_documents_export_comptable(date_debut=date_debut, date_fin=date_fin)
    headers = [
        "N° Document",
        "Type",
        "Version",
        "Date Émission",
        "N° Dossier SAV",
        "Code Client ERP",
        "Client",
        "Matricule Fiscal",
        "Montant HT (TND)",
        "Montant TVA (TND)",
        "Droit Timbre (TND)",
        "Montant TTC (TND)",
        "Total Réglé (TND)",
        "Statut Document",
        "Statut Règlement",
    ]
    rows: List[List[Any]] = []
    for d in docs:
        rows.append(
            [
                d["numero_document"],
                d["type_document"],
                d["version"],
                str(d["date_emission"])[:10],
                d["numero_dossier"],
                d["code_client_erp"] or "EXTERNE",
                d["nom_raison_sociale"],
                d["matricule_fiscal"] or "",
                str(to_tnd(d["montant_ht"])),
                str(to_tnd(d["montant_tva"])),
                str(to_tnd(d["droit_timbre"])),
                str(to_tnd(d["montant_ttc"])),
                str(to_tnd(d["total_regle"])),
                d["statut_document"],
                d["statut_reglement"],
            ]
        )

    out = Path(output_path)
    if out.suffix.lower() == ".csv":
        return _write_table_csv(out, headers, rows)
    return _write_table_xlsx(out, "Export_Comptable_SAV", headers, rows)


def exporter_sorties_stock_polysoft(
    db: SAVDatabase,
    output_path: str | Path,
    non_reportees_seulement: bool = True,
    marquer_reporte: bool = False,
) -> Path:
    """
    Génère l'état périodique des sorties de pièces détachées pour report manuel dans Polysoft (RG-32).
    """
    pieces = db.lister_pieces_consommees(non_reportees_seulement=non_reportees_seulement)
    headers = [
        "ID Sortie",
        "Date Sortie",
        "N° Dossier SAV",
        "Code Pièce ERP",
        "Désignation Pièce",
        "Quantité",
        "Coût Unitaire (TND)",
        "Technicien",
        "Reporté ERP",
    ]
    rows: List[List[Any]] = []
    ids: List[int] = []
    for p in pieces:
        ids.append(int(p["id_consommation"]))
        rows.append(
            [
                p["id_consommation"],
                str(p["date_sortie"])[:16],
                p["numero_dossier"],
                p["code_piece_erp"] or "HORS_ERP",
                p["designation"],
                str(p["quantite"]),
                str(to_tnd(p["cout_unitaire"])),
                p["nom_agent"] or "",
                "OUI" if p["reporte_dans_erp"] else "NON",
            ]
        )

    out = Path(output_path)
    res = _write_table_csv(out, headers, rows) if out.suffix.lower() == ".csv" else _write_table_xlsx(out, "Sorties_Stock_SAV", headers, rows)
    if marquer_reporte and ids:
        db.marquer_pieces_reportees_erp(ids)
    return res
