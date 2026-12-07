# -*- coding: utf-8 -*-
"""
migrate_to_turso.py — Migration complète de la base SQLite locale (`data/sav.db`)
vers Turso Cloud (libSQL HTTPS).

Copie le schéma SAV et toutes les tables dans l'ordre topologique des clés étrangères
en préservant tous les identifiants (IDs), comptes utilisateurs, agents, transport,
paramètres, référentiels, séquences et dossiers SAV.

Utilisation CLI :
    python migrate_to_turso.py --url libsql://sav-mce-xxx.turso.io --token <AUTH_TOKEN>
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path
from typing import Dict, List

from db_backend import DBConfig, TursoConnection
from sav_database import SAVDatabase

# Ordre topologique strict (parents avant enfants) pour respecter toutes les clés étrangères
MIGRATION_TABLE_ORDER: List[str] = [
    "sav_sites",
    "sav_parametres",
    "sav_ref_statuts",
    "sav_ref_transitions",
    "sav_ref_garantie",
    "sav_ref_constats_rapides",
    "sav_ref_causes_panne",
    "sav_agents",
    "sav_utilisateurs",
    "sav_camions",
    "sav_chauffeurs",
    "sav_sequences",
    "sav_clients",
    "sav_articles_externes",
    "sav_reclamations",
    "sav_reclamation_lignes",
    "sav_documents",
    "sav_lignes_chiffrage",
    "sav_reglements",
    "sav_rendez_vous",
    "sav_pieces_jointes",
    "sav_pieces_consommees",
    "sav_historique_statuts",
]


def migrer_sqlite_vers_turso(
    sqlite_path: str | Path,
    turso_url: str,
    turso_token: str,
) -> Dict[str, int]:
    """
    Migre intégralement `sqlite_path` vers une base Turso Cloud (`turso_url`).
    Retourne le nombre de lignes migrées par table.
    """
    src_path = Path(sqlite_path).resolve()
    if not src_path.is_file():
        raise FileNotFoundError(f"Base SQLite source introuvable : {src_path}")

    # 1. Initialiser le schéma complet sur Turso
    cfg = DBConfig(backend="turso", turso_url=turso_url.strip())
    import os

    prev_tok = os.environ.get("SAV_TURSO_AUTH_TOKEN")
    os.environ["SAV_TURSO_AUTH_TOKEN"] = turso_token.strip()
    try:
        SAVDatabase(src_path, db_config=cfg)
    finally:
        if prev_tok is None:
            os.environ.pop("SAV_TURSO_AUTH_TOKEN", None)
        else:
            os.environ["SAV_TURSO_AUTH_TOKEN"] = prev_tok

    src = sqlite3.connect(src_path, timeout=10.0)
    src.row_factory = sqlite3.Row
    dst = TursoConnection(turso_url.strip(), turso_token.strip(), timeout=30.0)
    counts: Dict[str, int] = {}
    try:
        existing_src = {
            r[0]
            for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        # Préserver la clé d'accès DB du serveur cible (sav_parametres.db_sync_token)
        # pour ne pas invalider le token courant au moment du commit !
        row_tok = dst.execute(
            "SELECT valeur FROM sav_parametres WHERE cle = ?", ("db_sync_token",)
        ).fetchone()
        remote_db_sync_token = str(row_tok[0]) if row_tok and row_tok[0] else None

        dst.execute("PRAGMA foreign_keys = OFF")
        dst.execute("BEGIN")

        # Vider les tables cibles dans l'ordre inverse avant ré-import fidèle des IDs
        for tbl in reversed(MIGRATION_TABLE_ORDER):
            if tbl in existing_src:
                dst.execute(f"DELETE FROM {tbl}")

        for tbl in MIGRATION_TABLE_ORDER:
            if tbl not in existing_src:
                continue
            rows = src.execute(f"SELECT * FROM {tbl}").fetchall()
            if not rows:
                counts[tbl] = 0
                continue
            cols = list(rows[0].keys())
            col_sql = ", ".join(cols)
            ph_sql = ", ".join("?" for _ in cols)
            insert_sql = f"INSERT INTO {tbl} ({col_sql}) VALUES ({ph_sql})"
            params_batch = [tuple(r[c] for c in cols) for r in rows]
            # Envoyer par lots de 50 lignes
            for i in range(0, len(params_batch), 50):
                dst.executemany(insert_sql, params_batch[i : i + 50])
            counts[tbl] = len(rows)

        if remote_db_sync_token:
            dst.execute(
                "INSERT OR REPLACE INTO sav_parametres (cle, valeur) VALUES (?, ?)",
                ("db_sync_token", remote_db_sync_token),
            )

        dst.commit()
        dst.execute("PRAGMA foreign_keys = ON")
    except Exception:
        dst.rollback()
        raise
    finally:
        dst.close()
        src.close()

    return counts


def main() -> int:
    parser = argparse.ArgumentParser(description="Migre data/sav.db vers Turso Cloud (libSQL HTTPS).")
    parser.add_argument("--sqlite", default="data/sav.db", help="Chemin SQLite source (défaut: data/sav.db)")
    parser.add_argument("--url", required=True, help="URL Turso (ex: libsql://sav-mce-xxx.turso.io)")
    parser.add_argument("--token", required=True, help="Auth Token Turso")
    args = parser.parse_args()

    print(f"Migration de {args.sqlite} -> {args.url} ...")
    counts = migrer_sqlite_vers_turso(args.sqlite, args.url, args.token)
    total = sum(counts.values())
    for tbl, cnt in counts.items():
        if cnt:
            print(f"  - {tbl:26s} : {cnt} ligne(s)")
    print(f"\n[SUCCÈS] Migration terminée ({total} lignes transférées).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
