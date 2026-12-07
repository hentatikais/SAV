# -*- coding: utf-8 -*-
"""
tests/conftest.py — Fixtures partagées (Phase 0).

Fournit :
  - Un simulateur SQLite de la base Polysoft (BCDVCLI, BCDVCLIL, BLBR, REGCLI, CLIENT, ARTICLE)
    en lecture seule logique pour les tests unitaires et d'intégration sans SQL Server.
  - Un fichier erp_config.json temporaire aligné sur le schéma simulé.
  - Un chemin de base SAV SQLite isolé par test.
  - Un répertoire médias temporaire (photos, signatures PNG, mémos audio AUDIO_CR, PDF).
"""

from __future__ import annotations

import json
import sqlite3
from datetime import date, timedelta
from pathlib import Path
from typing import Dict, Generator

import pytest


DEFAULT_ERP_CONFIG: Dict = {
    "connection": {
        "driver": "SQLiteMock",
        "server": "localhost",
        "database": "POLYSOFT_MOCK",
        "uid": "sav_reader",
        "trusted_connection": False,
        "timeout_sec": 3,
        "lock_timeout_ms": 3000,
    },
    "tables": {
        "client": "CLIENT",
        "bc_entete": "BCDVCLI",
        "bc_lignes": "BCDVCLIL",
        "bl": "BLBR",
        "reglement": "REGCLI",
        "article": "ARTICLE",
    },
    "columns": {
        "client": {
            "code": "codcli",
            "nom": "raisoc",
            "telephone": "tel",
            "telephone_2": "gsm",
            "adresse": "adr",
            "ville": "ville",
            "matricule_fiscal": "matfisc",
        },
        "bc_entete": {
            "numero": "numbon",
            "type_facture": "typfac",
            "annuler": "annuler",
            "date_bc": "Datbc",
            "date_facture": "datfac",
            "date_livraison": "DateLiv",
            "code_client": "codcli",
            "nom_client": "raisoc",
            "depot": "coddep",
            "montant": "mntbon",
            "total_acompte": "TotAcmpt",
            "total_livre": "TotLivre",
        },
        "bc_lignes": {
            "numero_bc": "numbon",
            "code_article": "codart",
            "designation": "desart",
            "quantite": "qte",
            "prix_ttc": "puttc",
        },
        "bl": {
            "numero": "numbon",
            "numero_bc": "numbc",
            "type_facture": "typfac",
            "annuler": "annuler",
            "date_livraison": "datfac",
            "code_client": "codcli",
            "code_article": "codart",
            "montant": "mntbon",
            "reste": "reste",
        },
        "reglement": {
            "numero_caisse": "numcais",
            "code_client": "codcli",
            "date_reglement": "datreg",
            "montant": "mntreg",
            "mode_reglement": "modreg",
        },
        "article": {
            "code": "codart",
            "designation": "desart",
            "famille": "famille",
            "fournisseur": "fournisseur",
            "prix_vente_ht": "pvht",
            "taux_tva": "tva",
            "duree_garantie_mois": "garantie_mois",
        },
    },
}


def _seed_polysoft_mock(conn: sqlite3.Connection) -> None:
    """Crée les tables Polysoft simulées et insère un jeu de données réaliste (FR/AR)."""
    cur = conn.cursor()
    cur.executescript(
        """
        CREATE TABLE CLIENT (
            codcli TEXT PRIMARY KEY,
            raisoc TEXT NOT NULL,
            tel TEXT,
            gsm TEXT,
            adr TEXT,
            ville TEXT,
            matfisc TEXT
        );

        CREATE TABLE ARTICLE (
            codart TEXT PRIMARY KEY,
            desart TEXT NOT NULL,
            famille TEXT,
            fournisseur TEXT,
            pvht TEXT,
            tva TEXT,
            garantie_mois INTEGER
        );

        CREATE TABLE BCDVCLI (
            numbon TEXT PRIMARY KEY,
            typfac TEXT NOT NULL,
            annuler TEXT NOT NULL DEFAULT '0',
            Datbc TEXT,
            datfac TEXT,
            DateLiv TEXT,
            codcli TEXT NOT NULL,
            raisoc TEXT,
            coddep TEXT,
            mntbon TEXT,
            TotAcmpt TEXT,
            TotLivre TEXT
        );

        CREATE TABLE BCDVCLIL (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            numbon TEXT NOT NULL,
            codart TEXT NOT NULL,
            desart TEXT NOT NULL,
            qte TEXT NOT NULL,
            puttc TEXT NOT NULL
        );

        CREATE TABLE BLBR (
            numbon TEXT PRIMARY KEY,
            numbc TEXT NOT NULL,
            typfac TEXT NOT NULL,
            annuler TEXT NOT NULL DEFAULT '0',
            datfac TEXT,
            codcli TEXT NOT NULL,
            codart TEXT,
            mntbon TEXT,
            reste TEXT
        );

        CREATE TABLE REGCLI (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            numcais TEXT,
            codcli TEXT NOT NULL,
            datreg TEXT,
            mntreg TEXT,
            modreg TEXT
        );
        """
    )

    today = date.today()
    liv_recente = (today - timedelta(days=90)).isoformat()
    liv_ancienne = (today - timedelta(days=800)).isoformat()
    bc_recent = (today - timedelta(days=105)).isoformat()
    bc_ancien = (today - timedelta(days=820)).isoformat()

    cur.executemany(
        "INSERT INTO CLIENT VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            ("CLI001", "Ben Ali Mohamed", "71234567", "98111222", "12 Rue de la Liberté", "Tunis", "1234567A/M/000"),
            ("CLI002", "Trabelsi Sarra", "73445566", "55334455", "Av. Habib Bourguiba", "Sousse", None),
            ("CLI003", "شركة الأثاث الحديث", "74889900", "22110099", "Route de Gremda Km 4", "Sfax", "9876543B/N/000"),
        ],
    )

    cur.executemany(
        "INSERT INTO ARTICLE VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            ("ART-CAN-01", "Canapé d'angle Milano 3 places", "SALON", "MEUBLE_TN", "2450.000", "19.00", 24),
            ("ART-TAB-02", "Table basse chêne massif", "SALON", "BOIS_NORD", "680.000", "19.00", 12),
            ("ART-MEC-99", "Mécanisme relax électrique 24V", "PIECE_SAV", "OKIN_DE", "145.500", "19.00", 12),
            ("ART-TIS-50", "Tissu velours anti-tache (mètre)", "PIECE_SAV", "TEX_SUD", "42.000", "19.00", 6),
        ],
    )

    cur.executemany(
        "INSERT INTO BCDVCLI VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            ("BC2026-0001", "BC", "0", bc_recent, bc_recent, liv_recente, "CLI001", "Ben Ali Mohamed", "SHOWROOM_TUNIS", "3724.700", "1000.000", "3724.700"),
            ("BC2024-0099", "BC", "0", bc_ancien, bc_ancien, liv_ancienne, "CLI002", "Trabelsi Sarra", "SHOWROOM_SOUSSE", "809.200", "809.200", "809.200"),
            ("BC2026-ANN", "BC", "1", bc_recent, bc_recent, None, "CLI001", "Ben Ali Mohamed", "SHOWROOM_TUNIS", "500.000", "0.000", "0.000"),
        ],
    )

    cur.executemany(
        "INSERT INTO BCDVCLIL (numbon, codart, desart, qte, puttc) VALUES (?, ?, ?, ?, ?)",
        [
            ("BC2026-0001", "ART-CAN-01", "Canapé d'angle Milano 3 places", "1.000", "2915.500"),
            ("BC2026-0001", "ART-TAB-02", "Table basse chêne massif", "1.000", "809.200"),
            ("BC2024-0099", "ART-TAB-02", "Table basse chêne massif", "1.000", "809.200"),
        ],
    )

    cur.executemany(
        "INSERT INTO BLBR VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            ("BL2026-0010", "BC2026-0001", "BL", "0", liv_recente, "CLI001", "ART-CAN-01", "2915.500", "0.000"),
            ("BL2026-0011", "BC2026-0001", "BL", "0", liv_recente, "CLI001", "ART-TAB-02", "809.200", "0.000"),
            ("BL2024-0150", "BC2024-0099", "TV", "0", liv_ancienne, "CLI002", "ART-TAB-02", "809.200", "0.000"),
            ("BL2026-ANN", "BC2026-0001", "BL", "1", liv_recente, "CLI001", "ART-CAN-01", "0.000", "0.000"),
        ],
    )

    cur.executemany(
        "INSERT INTO REGCLI (numcais, codcli, datreg, mntreg, modreg) VALUES (?, ?, ?, ?, ?)",
        [
            ("CAIS01", "CLI001", bc_recent, "1000.000", "ESPECES"),
            ("CAIS01", "CLI001", liv_recente, "2724.700", "CHEQUE"),
            ("CAIS02", "CLI002", liv_ancienne, "809.200", "CARTE"),
        ],
    )
    conn.commit()


@pytest.fixture
def polysoft_mock_db(tmp_path: Path) -> Generator[Path, None, None]:
    """Base SQLite simulant l'ERP Polysoft (lecture seule pour les tests)."""
    db_path = tmp_path / "polysoft_mock.db"
    conn = sqlite3.connect(db_path)
    try:
        _seed_polysoft_mock(conn)
    finally:
        conn.close()
    yield db_path


@pytest.fixture
def erp_config_file(tmp_path: Path) -> Path:
    """Fichier erp_config.json temporaire pour les tests erp_gateway."""
    cfg_path = tmp_path / "erp_config.json"
    cfg_path.write_text(json.dumps(DEFAULT_ERP_CONFIG, indent=2, ensure_ascii=False), encoding="utf-8")
    return cfg_path


@pytest.fixture
def sav_db_path(tmp_path: Path) -> Path:
    """Chemin de base SAV SQLite isolée pour les tests unitaires."""
    return tmp_path / "sav_test.db"


@pytest.fixture
def tmp_media_dir(tmp_path: Path) -> Path:
    """Répertoire médias temporaire (photos, audio AUDIO_CR, signatures, PDF)."""
    media = tmp_path / "media"
    media.mkdir(parents=True, exist_ok=True)
    return media
