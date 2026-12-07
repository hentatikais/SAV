# -*- coding: utf-8 -*-
"""
tests/test_erp_gateway.py — Tests Phase 1 de la passerelle Polysoft lecture seule (RG-01 à RG-10).
"""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import pytest

from erp_gateway import (
    ERPConfigError,
    ERPGatewayOfflineError,
    PolysoftERPGateway,
    validate_sql_identifier,
)
from models import TypeGarantie


def test_validate_sql_identifier_rejects_injection(tmp_path: Path, erp_config_file: Path) -> None:
    assert validate_sql_identifier("BCDVCLI") == "[BCDVCLI]"
    for bad in ("CLIENT; DROP TABLE CLIENT--", "123ABC", "a b", "dbo.CLIENT", ""):
        with pytest.raises(ERPConfigError):
            validate_sql_identifier(bad)

    # Config malveillante rejetée au chargement
    cfg = json.loads(erp_config_file.read_text(encoding="utf-8"))
    cfg["tables"]["client"] = "CLIENT; DELETE FROM CLIENT"
    bad_cfg = tmp_path / "bad_erp.json"
    bad_cfg.write_text(json.dumps(cfg), encoding="utf-8")
    with pytest.raises(ERPConfigError):
        PolysoftERPGateway(bad_cfg)


def test_cas_a_recherche_clients_et_unicode_ar(erp_config_file: Path, polysoft_mock_db: Path) -> None:
    gw = PolysoftERPGateway(erp_config_file, sqlite_mock_path=polysoft_mock_db)
    assert gw.check_health()["status"] == "ONLINE"

    res_nom = gw.rechercher_clients("Ben Ali")
    assert len(res_nom) == 1
    assert res_nom[0].code_client == "CLI001"
    assert res_nom[0].telephone == "71234567"

    res_tel = gw.rechercher_clients("5533")
    assert len(res_tel) == 1
    assert res_tel[0].code_client == "CLI002"

    res_ar = gw.rechercher_clients("شركة")
    assert len(res_ar) == 1
    assert res_ar[0].code_client == "CLI003"


def test_cas_b_bc_et_calcul_garantie_blbr_rg19(erp_config_file: Path, polysoft_mock_db: Path) -> None:
    gw = PolysoftERPGateway(erp_config_file, sqlite_mock_path=polysoft_mock_db)

    # Les BC annulés (annuler='1') sont exclus
    bcs_cli1 = gw.rechercher_bc(code_client="CLI001")
    assert [b.numero_bc for b in bcs_cli1] == ["BC2026-0001"]

    # BC récent -> 2 lignes sous garantie (BLBR.datfac = -90 jours, garantie 24 et 12 mois)
    lignes_recentes = gw.get_lignes_bc("BC2026-0001")
    assert len(lignes_recentes) == 2
    for l in lignes_recentes:
        assert l.date_livraison_bl is not None
        assert l.date_fin_garantie is not None
        assert l.statut_garantie_calcule == TypeGarantie.SOUS_GARANTIE
        assert isinstance(l.prix_ttc, Decimal)

    # BC ancien -> hors garantie (BLBR.datfac = -800 jours, garantie 12 mois)
    lignes_anciennes = gw.get_lignes_bc("BC2024-0099")
    assert len(lignes_anciennes) == 1
    assert lignes_anciennes[0].statut_garantie_calcule == TypeGarantie.HORS_GARANTIE


def test_pieces_catalogue_et_reglements_ro(erp_config_file: Path, polysoft_mock_db: Path) -> None:
    gw = PolysoftERPGateway(erp_config_file, sqlite_mock_path=polysoft_mock_db)

    pieces = gw.rechercher_pieces_catalogue("ART-MEC")
    assert len(pieces) == 1
    assert pieces[0].prix_vente_ht == Decimal("145.500")

    regs = gw.get_reglements_client("CLI001")
    assert len(regs) == 2
    assert sum((r["montant"] for r in regs), Decimal("0.000")) == Decimal("3724.700")


def test_mode_degrade_rg09_et_interdiction_ecriture_rg01(erp_config_file: Path, polysoft_mock_db: Path, tmp_path: Path) -> None:
    # Mode dégradé si base ERP injoignable
    gw_down = PolysoftERPGateway(erp_config_file, sqlite_mock_path=tmp_path / "missing.db")
    health = gw_down.check_health()
    assert health["status"] == "DEGRADED"
    assert gw_down.is_degraded is True
    with pytest.raises(ERPGatewayOfflineError):
        gw_down.rechercher_clients("Ben")

    # Toute requête non-SELECT est bloquée par la passerelle
    gw_ok = PolysoftERPGateway(erp_config_file, sqlite_mock_path=polysoft_mock_db)
    with pytest.raises(PermissionError):
        gw_ok._execute_select("DELETE FROM CLIENT")
    with pytest.raises(PermissionError):
        gw_ok._execute_select("SELECT * FROM CLIENT; UPDATE CLIENT SET raisoc='X'")


def test_dpapi_password_resolution_et_import_dialog_polysoft(erp_config_file: Path, tmp_path: Path) -> None:
    from sav_security import dpapi_encrypt
    import ui.dialog_polysoft

    cfg = json.loads(erp_config_file.read_text(encoding="utf-8"))
    cfg["connection"]["password_dpapi"] = dpapi_encrypt("PolysoftReadOnly#2026")
    cfg_path = tmp_path / "erp_dpapi.json"
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")

    gw = PolysoftERPGateway(cfg_path)
    assert gw._password == "PolysoftReadOnly#2026"
    assert hasattr(ui.dialog_polysoft, "DialogConnexionPolysoft")


def test_securite_select_strict_echappement_odbc_et_erreur_requete(
    erp_config_file: Path, polysoft_mock_db: Path
) -> None:
    from erp_gateway import ERPQueryError, _quote_odbc_value

    # Échappement ODBC : gère ';', '{' et '}'
    assert _quote_odbc_value("P@ss;word{1}") == "{P@ss;word{1}}}"

    gw = PolysoftERPGateway(erp_config_file, sqlite_mock_path=polysoft_mock_db)

    # SELECT avec saut de ligne autorisé
    assert gw._execute_select("SELECT\n1") == [(1,)]

    # Mots-clés dangereux & multi-requêtes bloqués
    for bad_sql in (
        "SELECT * INTO tmp_tbl FROM CLIENT",
        "SELECT 1; DROP TABLE CLIENT",
        "SELECT * FROM OPENROWSET('SQLNCLI', '', 'SELECT 1')",
        "SELECT 1 -- injection",
        "DBCC CHECKDB",
        "KILL 42",
        "SHUTDOWN",
    ):
        with pytest.raises(PermissionError):
            gw._execute_select(bad_sql)

    # Une erreur de colonne / SQL ne doit PAS faire passer l'ERP en mode dégradé réseau
    with pytest.raises(ERPQueryError):
        gw._execute_select("SELECT colonne_inexistante FROM CLIENT")
    assert gw.is_degraded is False

