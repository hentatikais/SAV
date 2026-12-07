# -*- coding: utf-8 -*-
"""
erp_gateway.py — Passerelle d'accès strictement en lecture seule vers l'ERP Polysoft (RG-01 à RG-10).

Règles impératives :
  - Point d'accès unique vers Polysoft pour l'application desktop (RG-05).
  - Interdiction absolue d'importer ce module dans `mobile_api.py` ou `stt_service.py`.
  - Mapping tables/colonnes chargé depuis `erp_config.json` avec validation regex stricte
    `^[A-Za-z_][A-Za-z0-9_]*$` et échappement `[identifiant]` (RG-06).
  - Requêtes paramétrées non bloquantes (`SET LOCK_TIMEOUT 3000`, `WITH (NOLOCK)`, `TOP N`) (RG-07).
  - Recherche optimisée sur préfixe (`LIKE 'abc%'`) par défaut (RG-08).
  - Mode dégradé automatique si Polysoft est injoignable (RG-09).
  - Aucune requête d'écriture autorisée (`INSERT`, `UPDATE`, `DELETE`, `ALTER`, `CREATE`, `DROP`, `EXEC`).
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
from calendar import monthrange
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from models import (
    ERPArticleDTO,
    ERPBonCommandeDTO,
    ERPClientDTO,
    ERPLigneBCDTO,
    TypeGarantie,
    ZERO_TND,
    to_decimal,
    to_tnd,
)

try:
    import pyodbc  # type: ignore
except ImportError:  # pragma: no cover
    pyodbc = None


IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
SELECT_START_RE = re.compile(r"^SELECT(?:\s+|$)", re.IGNORECASE)
SQL_COMMENT_OR_STACK_RE = re.compile(r"(;|--|/\*|\*/)")
FORBIDDEN_SQL_RE = re.compile(
    r"\b(INSERT|UPDATE|DELETE|MERGE|ALTER|CREATE|DROP|TRUNCATE|EXEC|EXECUTE|"
    r"GRANT|REVOKE|DENY|INTO|OPENROWSET|OPENDATASOURCE|OPENQUERY|"
    r"SHUTDOWN|DBCC|KILL|BACKUP|RESTORE|WAITFOR|RECONFIGURE)\b",
    re.IGNORECASE,
)


def _quote_odbc_value(value: str) -> str:
    """Échappe une valeur de chaîne de connexion ODBC (gère `;`, `{` et `}`)."""
    return "{" + value.replace("}", "}}") + "}"


class ERPConfigError(ValueError):
    """Erreur de configuration ou d'identifiant SQL invalide (RG-06)."""


class ERPGatewayOfflineError(ConnectionError):
    """Levée lorsque l'ERP Polysoft est injoignable (bascule en mode dégradé RG-09)."""


class ERPQueryError(RuntimeError):
    """Levée lors d'une erreur SQL / colonne / configuration (sans passer l'ERP en mode dégradé)."""


def validate_sql_identifier(name: str) -> str:
    """Valide un nom de table ou colonne contre toute injection SQL et retourne `[name]` (RG-06)."""
    if not isinstance(name, str) or not IDENTIFIER_RE.match(name):
        raise ERPConfigError(f"Identifiant SQL invalide ou dangereux rejeté (RG-06) : {name!r}")
    return f"[{name}]"


def _add_months(start_date: date, months: int) -> date:
    """Ajoute `months` mois calendaires à une date (calcul exact de date_fin_garantie RG-19)."""
    year = start_date.year + (start_date.month - 1 + months) // 12
    month = (start_date.month - 1 + months) % 12 + 1
    day = min(start_date.day, monthrange(year, month)[1])
    return date(year, month, day)


def _parse_date(val: Any) -> Optional[date]:
    if val is None or val == "":
        return None
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    text = str(val).strip()
    for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%d/%m/%Y"):
        try:
            return datetime.strptime(text[:19], fmt).date()
        except ValueError:
            continue
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _safe_money(val: Any) -> Decimal:
    if val is None or val == "":
        return ZERO_TND
    if isinstance(val, float):
        return to_tnd(f"{val:.3f}")
    return to_tnd(val)


def _safe_qty(val: Any) -> Decimal:
    if val is None or val == "":
        return Decimal("1.000")
    return to_decimal(val, "0.001")


class PolysoftERPGateway:
    """
    Passerelle SQL lecture seule vers Polysoft (SQL Server via pyodbc, ou SQLite mock en test).
    """

    def __init__(
        self,
        config_path: str | Path = "erp_config.json",
        password: Optional[str] = None,
        sqlite_mock_path: Optional[str | Path] = None,
    ) -> None:
        self.config_path = Path(config_path)
        self._sqlite_mock_path = Path(sqlite_mock_path) if sqlite_mock_path else None
        self.config = self._load_and_validate_config(self.config_path)
        self._password = password if password is not None else self._resolve_dpapi_password(self.config)
        self._degraded = False
        self._last_error: Optional[str] = None

    @staticmethod
    def _resolve_dpapi_password(config: Dict[str, Any]) -> Optional[str]:
        enc = (config.get("connection") or {}).get("password_dpapi")
        if not enc:
            return None
        try:
            from sav_security import dpapi_decrypt

            return dpapi_decrypt(str(enc))
        except Exception:
            return None

    @property
    def is_degraded(self) -> bool:
        return self._degraded

    @property
    def last_error(self) -> Optional[str]:
        return self._last_error

    @property
    def is_sqlite_mock(self) -> bool:
        return self._sqlite_mock_path is not None

    @staticmethod
    def _load_and_validate_config(path: Path) -> Dict[str, Any]:
        if not path.exists():
            raise ERPConfigError(f"Fichier de configuration ERP introuvable : {path}")
        raw = json.loads(path.read_text(encoding="utf-8"))
        tables = raw.get("tables", {})
        columns = raw.get("columns", {})
        if not tables or not columns:
            raise ERPConfigError("erp_config.json doit contenir les sections 'tables' et 'columns'.")

        for _, tbl_name in tables.items():
            validate_sql_identifier(tbl_name)
        for _, col_map in columns.items():
            if not isinstance(col_map, dict):
                raise ERPConfigError("Chaque entrée de 'columns' doit être un dictionnaire.")
            for _, col_name in col_map.items():
                if col_name is not None and col_name != "":
                    validate_sql_identifier(col_name)
        return raw

    def _tbl(self, key: str) -> str:
        return validate_sql_identifier(self.config["tables"][key])

    def _col(self, entity: str, key: str) -> str:
        return validate_sql_identifier(self.config["columns"][entity][key])

    def _nolock(self) -> str:
        return "" if self.is_sqlite_mock else " WITH (NOLOCK)"

    def _build_top_select(self, cols_sql: str, from_sql: str, where_sql: str, order_sql: str, limit: int) -> str:
        safe_limit = max(1, min(limit, 500))
        if self.is_sqlite_mock:
            return f"SELECT {cols_sql} FROM {from_sql} {where_sql} {order_sql} LIMIT {safe_limit}"
        return f"SELECT TOP {safe_limit} {cols_sql} FROM {from_sql} {where_sql} {order_sql}"

    def _connect(self) -> Any:
        if self.is_sqlite_mock:
            assert self._sqlite_mock_path is not None
            if not self._sqlite_mock_path.exists():
                raise ERPGatewayOfflineError(f"Base Polysoft mock introuvable : {self._sqlite_mock_path}")
            # Mode lecture seule strict SQLite URI
            uri = f"file:{self._sqlite_mock_path.as_posix()}?mode=ro"
            return sqlite3.connect(uri, uri=True, timeout=3.0)

        if pyodbc is None:
            raise ERPGatewayOfflineError("Le pilote pyodbc n'est pas installé.")

        conn_cfg = self.config.get("connection", {})
        driver = conn_cfg.get("driver", "ODBC Driver 17 for SQL Server")
        server = conn_cfg.get("server", "")
        database = conn_cfg.get("database", "")
        timeout = int(conn_cfg.get("timeout_sec", 5))

        parts = [
            f"DRIVER={{{driver}}}",
            f"SERVER={server}",
            f"DATABASE={database}",
            "ApplicationIntent=ReadOnly",
        ]
        if "18" in driver:
            parts.append("TrustServerCertificate=yes")
            parts.append("Encrypt=Optional")
        elif "17" in driver:
            parts.append("TrustServerCertificate=yes")
            parts.append("Encrypt=no")
        if conn_cfg.get("trusted_connection"):
            parts.append("Trusted_Connection=yes")
        else:
            uid = conn_cfg.get("uid", "sav_reader")
            parts.append(f"UID={_quote_odbc_value(str(uid))}")
            if self._password:
                parts.append(f"PWD={_quote_odbc_value(self._password)}")

        conn_str = ";".join(parts)
        try:
            conn = pyodbc.connect(conn_str, timeout=timeout, autocommit=True)
            lock_ms = int(conn_cfg.get("lock_timeout_ms", 3000))
            cur = conn.cursor()
            cur.execute(f"SET LOCK_TIMEOUT {lock_ms}")
            cur.close()
            return conn
        except Exception as exc:
            raise ERPGatewayOfflineError(f"Connexion Polysoft impossible : {exc}") from exc

    def _execute_select(self, sql: str, params: Sequence[Any] = ()) -> List[Tuple[Any, ...]]:
        """Exécute strictement une requête SELECT en lecture seule (RG-01, RG-07)."""
        stripped = sql.strip()
        if not SELECT_START_RE.match(stripped):
            raise PermissionError("Seules les requêtes SELECT sont autorisées sur Polysoft (RG-01).")
        # Vérifier hors identifiants échappés `[...]` contre multi-requêtes, commentaires et mots-clés interdits
        unbracketed = re.sub(r"\[[^\]]+\]", " ", stripped)
        if SQL_COMMENT_OR_STACK_RE.search(unbracketed):
            raise PermissionError("Requêtes multiples (;) ou commentaires SQL interdits sur Polysoft (RG-01).")
        if FORBIDDEN_SQL_RE.search(unbracketed):
            raise PermissionError("Mot-clé SQL interdit détecté dans la requête Polysoft (RG-01).")

        conn = None
        try:
            conn = self._connect()
        except ERPGatewayOfflineError as exc:
            self._degraded = True
            self._last_error = str(exc)
            raise

        conn_error_types: tuple[type[BaseException], ...] = ()
        if pyodbc is not None:
            conn_error_types = (pyodbc.OperationalError, pyodbc.InterfaceError)

        try:
            cur = conn.cursor()
            cur.execute(stripped, tuple(params))
            rows = cur.fetchall()
            cur.close()
            self._degraded = False
            self._last_error = None
            return [tuple(r) for r in rows]
        except conn_error_types as exc:  # type: ignore[misc]
            self._degraded = True
            self._last_error = str(exc)
            raise ERPGatewayOfflineError(f"Erreur réseau/connexion Polysoft : {exc}") from exc
        except Exception as exc:
            # Erreur de requête / colonne / mapping : ne pas basculer à tort en mode dégradé réseau
            self._last_error = str(exc)
            raise ERPQueryError(f"Erreur requête SQL Polysoft : {exc}") from exc
        finally:
            try:
                conn.close()
            except Exception:
                pass

    # -------------------------------------------------------------------------
    # CONTRAT PUBLIC (§4.2 AGENTS.md)
    # -------------------------------------------------------------------------

    def check_health(self) -> Dict[str, Any]:
        """Vérifie la disponibilité de Polysoft et mesure la latence (RG-09)."""
        t0 = time.perf_counter()
        try:
            self._execute_select("SELECT 1")
            latency = int((time.perf_counter() - t0) * 1000)
            return {"status": "ONLINE", "latency_ms": latency, "error": None}
        except ERPGatewayOfflineError as exc:
            latency = int((time.perf_counter() - t0) * 1000)
            return {"status": "DEGRADED", "latency_ms": latency, "error": str(exc)}

    def rechercher_clients(self, query: str, limit: int = 30) -> List[ERPClientDTO]:
        """
        Recherche optimisée par préfixe sur code client, raison sociale ou téléphone (RG-08).
        """
        q = (query or "").strip()
        if not q:
            return []

        tbl = self._tbl("client")
        c_code = self._col("client", "code")
        c_nom = self._col("client", "nom")
        c_tel = self._col("client", "telephone")
        c_tel2 = self._col("client", "telephone_2")
        c_adr = self._col("client", "adresse")
        c_ville = self._col("client", "ville")
        c_mf = self._col("client", "matricule_fiscal")
        raw_cin = self.config["columns"]["client"].get("cin")
        c_cin_sql = f", {validate_sql_identifier(raw_cin)}" if raw_cin else ", NULL"

        cols = f"{c_code}, {c_nom}, {c_tel}, {c_tel2}, {c_adr}, {c_ville}, {c_mf}{c_cin_sql}"
        prefix = f"{q}%"
        where = (
            f"WHERE {c_code} = ? OR {c_code} LIKE ? OR {c_nom} LIKE ? "
            f"OR {c_tel} LIKE ? OR {c_tel2} LIKE ?"
        )
        sql = self._build_top_select(cols, f"{tbl}{self._nolock()}", where, f"ORDER BY {c_nom}", limit)
        rows = self._execute_select(sql, (q, prefix, prefix, prefix, prefix))

        return [
            ERPClientDTO(
                code_client=str(r[0] or "").strip(),
                nom_raison_sociale=str(r[1] or "").strip(),
                telephone=str(r[2] or "").strip(),
                telephone_2=str(r[3] or "").strip(),
                adresse=str(r[4] or "").strip(),
                ville=str(r[5] or "").strip(),
                matricule_fiscal=str(r[6]).strip() if r[6] else None,
                cin=str(r[7]).strip() if len(r) > 7 and r[7] else None,
            )
            for r in rows
        ]

    def get_client(self, code_client: str) -> Optional[ERPClientDTO]:
        """Récupère une fiche client Polysoft par code exact."""
        code = (code_client or "").strip()
        if not code:
            return None

        tbl = self._tbl("client")
        c_code = self._col("client", "code")
        c_nom = self._col("client", "nom")
        c_tel = self._col("client", "telephone")
        c_tel2 = self._col("client", "telephone_2")
        c_adr = self._col("client", "adresse")
        c_ville = self._col("client", "ville")
        c_mf = self._col("client", "matricule_fiscal")
        raw_cin = self.config["columns"]["client"].get("cin")
        c_cin_sql = f", {validate_sql_identifier(raw_cin)}" if raw_cin else ", NULL"

        cols = f"{c_code}, {c_nom}, {c_tel}, {c_tel2}, {c_adr}, {c_ville}, {c_mf}{c_cin_sql}"
        sql = self._build_top_select(cols, f"{tbl}{self._nolock()}", f"WHERE {c_code} = ?", "", 1)
        rows = self._execute_select(sql, (code,))
        if not rows:
            return None
        r = rows[0]
        return ERPClientDTO(
            code_client=str(r[0] or "").strip(),
            nom_raison_sociale=str(r[1] or "").strip(),
            telephone=str(r[2] or "").strip(),
            telephone_2=str(r[3] or "").strip(),
            adresse=str(r[4] or "").strip(),
            ville=str(r[5] or "").strip(),
            matricule_fiscal=str(r[6]).strip() if r[6] else None,
            cin=str(r[7]).strip() if len(r) > 7 and r[7] else None,
        )

    def rechercher_bc(
        self,
        numero_bc: Optional[str] = None,
        code_client: Optional[str] = None,
        limit: int = 50,
    ) -> List[ERPBonCommandeDTO]:
        """Recherche les Bons de Commande actifs (`typfac='BC'`, `annuler='0'`) dans BCDVCLI."""
        tbl = self._tbl("bc_entete")
        c_num = self._col("bc_entete", "numero")
        c_typ = self._col("bc_entete", "type_facture")
        c_ann = self._col("bc_entete", "annuler")
        c_dat = self._col("bc_entete", "date_bc")
        c_cli = self._col("bc_entete", "code_client")
        c_nom = self._col("bc_entete", "nom_client")
        c_dep = self._col("bc_entete", "depot")

        conditions = [f"{c_typ} = 'BC'", f"{c_ann} = '0'"]
        params: List[Any] = []
        if numero_bc and numero_bc.strip():
            conditions.append(f"{c_num} LIKE ?")
            params.append(f"{numero_bc.strip()}%")
        if code_client and code_client.strip():
            conditions.append(f"{c_cli} = ?")
            params.append(code_client.strip())

        where = "WHERE " + " AND ".join(conditions)
        cols = f"{c_num}, {c_dat}, {c_cli}, {c_nom}, {c_dep}"
        sql = self._build_top_select(cols, f"{tbl}{self._nolock()}", where, f"ORDER BY {c_dat} DESC", limit)
        rows = self._execute_select(sql, params)

        return [
            ERPBonCommandeDTO(
                numero_bc=str(r[0] or "").strip(),
                date_bc=_parse_date(r[1]),
                code_client=str(r[2] or "").strip(),
                nom_client=str(r[3] or "").strip(),
                depot=str(r[4] or "").strip(),
                statut_erp="ACTIF",
            )
            for r in rows
        ]

    def get_date_livraison_effective(
        self,
        numero_bc: str,
        code_article: Optional[str] = None,
    ) -> Optional[date]:
        """
        Retourne la date de livraison effective `BLBR.datfac` (`typfac IN ('BL','TV')`, `annuler='0'`)
        servant de point de départ au calcul de garantie (RG-19).
        """
        bc = (numero_bc or "").strip()
        if not bc:
            return None

        tbl = self._tbl("bl")
        c_bc = self._col("bl", "numero_bc")
        c_typ = self._col("bl", "type_facture")
        c_ann = self._col("bl", "annuler")
        c_dat = self._col("bl", "date_livraison")
        raw_c_art = self.config["columns"]["bl"].get("code_article")

        conditions = [f"{c_bc} = ?", f"{c_typ} IN ('BL', 'TV')", f"{c_ann} = '0'"]
        params: List[Any] = [bc]
        if code_article and code_article.strip() and raw_c_art:
            c_art = validate_sql_identifier(raw_c_art)
            conditions.append(f"{c_art} = ?")
            params.append(code_article.strip())

        where = "WHERE " + " AND ".join(conditions)
        sql = self._build_top_select(c_dat, f"{tbl}{self._nolock()}", where, f"ORDER BY {c_dat} DESC", 1)
        rows = self._execute_select(sql, params)
        if rows and rows[0][0]:
            return _parse_date(rows[0][0])

        # Fallback sur le BL global du BC si aucune ligne article spécifique n'est renseignée dans BLBR
        if code_article and raw_c_art:
            return self.get_date_livraison_effective(bc, code_article=None)
        return None

    def get_lignes_bc(
        self,
        numero_bc: str,
        duree_garantie_defaut_mois: int = 12,
        reference_date: Optional[date] = None,
    ) -> List[ERPLigneBCDTO]:
        """
        Retourne les lignes d'un BC (`BCDVCLIL`) enrichies des informations `ARTICLE` et
        du calcul automatique de garantie basé sur `BLBR.datfac` (RG-19).
        """
        bc = (numero_bc or "").strip()
        if not bc:
            return []

        t_lig = self._tbl("bc_lignes")
        t_art = self._tbl("article")
        c_l_bc = self._col("bc_lignes", "numero_bc")
        c_l_art = self._col("bc_lignes", "code_article")
        c_l_des = self._col("bc_lignes", "designation")
        c_l_qte = self._col("bc_lignes", "quantite")
        c_l_pu = self._col("bc_lignes", "prix_ttc")

        c_a_code = self._col("article", "code")
        c_a_fam = self._col("article", "famille")
        c_a_frn = self._col("article", "fournisseur")
        c_a_gar = self._col("article", "duree_garantie_mois")

        cols = (
            f"l.{c_l_bc}, l.{c_l_art}, l.{c_l_des}, l.{c_l_qte}, l.{c_l_pu}, "
            f"a.{c_a_fam}, a.{c_a_frn}, a.{c_a_gar}"
        )
        from_sql = (
            f"{t_lig} AS l{self._nolock()} "
            f"LEFT JOIN {t_art} AS a{self._nolock()} ON a.{c_a_code} = l.{c_l_art}"
        )
        sql = self._build_top_select(cols, from_sql, f"WHERE l.{c_l_bc} = ?", "", 200)
        rows = self._execute_select(sql, (bc,))

        today = reference_date or date.today()
        result: List[ERPLigneBCDTO] = []
        for r in rows:
            code_art = str(r[1] or "").strip()
            try:
                gar_mois = int(float(r[7])) if r[7] not in (None, "") else duree_garantie_defaut_mois
            except (ValueError, TypeError):
                gar_mois = duree_garantie_defaut_mois
            if gar_mois <= 0:
                gar_mois = duree_garantie_defaut_mois
            date_liv = self.get_date_livraison_effective(bc, code_article=code_art)
            date_fin: Optional[date] = None
            statut_gar = TypeGarantie.HORS_GARANTIE
            if date_liv is not None and gar_mois > 0:
                date_fin = _add_months(date_liv, gar_mois)
                statut_gar = TypeGarantie.SOUS_GARANTIE if today <= date_fin else TypeGarantie.HORS_GARANTIE

            result.append(
                ERPLigneBCDTO(
                    numero_bc=str(r[0] or "").strip(),
                    code_article=code_art,
                    designation=str(r[2] or "").strip(),
                    quantite=_safe_qty(r[3]),
                    prix_ttc=_safe_money(r[4]),
                    famille=str(r[5] or "").strip(),
                    fournisseur=str(r[6] or "").strip(),
                    duree_garantie_mois=gar_mois,
                    date_livraison_bl=date_liv,
                    date_fin_garantie=date_fin,
                    statut_garantie_calcule=statut_gar,
                )
            )
        return result

    def rechercher_pieces_catalogue(self, query: str, limit: int = 30) -> List[ERPArticleDTO]:
        """Recherche les pièces détachées / articles dans `ARTICLE` (lecture seule, RG-32)."""
        q = (query or "").strip()
        if not q:
            return []

        tbl = self._tbl("article")
        c_code = self._col("article", "code")
        c_des = self._col("article", "designation")
        c_fam = self._col("article", "famille")
        c_frn = self._col("article", "fournisseur")
        c_pv = self._col("article", "prix_vente_ht")
        c_tva = self._col("article", "taux_tva")
        c_gar = self._col("article", "duree_garantie_mois")

        cols = f"{c_code}, {c_des}, {c_fam}, {c_frn}, {c_pv}, {c_tva}, {c_gar}"
        prefix = f"{q}%"
        where = f"WHERE {c_code} = ? OR {c_code} LIKE ? OR {c_des} LIKE ?"
        sql = self._build_top_select(cols, f"{tbl}{self._nolock()}", where, f"ORDER BY {c_des}", limit)
        rows = self._execute_select(sql, (q, prefix, prefix))

        return [
            ERPArticleDTO(
                code_article=str(r[0] or "").strip(),
                designation=str(r[1] or "").strip(),
                famille=str(r[2] or "").strip(),
                fournisseur=str(r[3] or "").strip(),
                prix_vente_ht=_safe_money(r[4]),
                taux_tva=to_decimal(r[5], "0.01") if r[5] not in (None, "") else Decimal("19.00"),
                duree_garantie_mois=int(float(r[6])) if r[6] not in (None, "") else None,
            )
            for r in rows
        ]

    def get_reglements_client(self, code_client: str, limit: int = 50) -> List[Dict[str, Any]]:
        """Consultation lecture seule de l'historique des règlements Polysoft (`REGCLI`)."""
        code = (code_client or "").strip()
        if not code:
            return []

        tbl = self._tbl("reglement")
        c_cais = self._col("reglement", "numero_caisse")
        c_cli = self._col("reglement", "code_client")
        c_dat = self._col("reglement", "date_reglement")
        c_mnt = self._col("reglement", "montant")
        c_mod = self._col("reglement", "mode_reglement")

        cols = f"{c_cais}, {c_dat}, {c_mnt}, {c_mod}"
        sql = self._build_top_select(
            cols, f"{tbl}{self._nolock()}", f"WHERE {c_cli} = ?", f"ORDER BY {c_dat} DESC", limit
        )
        rows = self._execute_select(sql, (code,))
        return [
            {
                "numcais": str(r[0] or "").strip(),
                "date_reglement": _parse_date(r[1]),
                "montant": _safe_money(r[2]),
                "mode_reglement": str(r[3] or "").strip(),
            }
            for r in rows
        ]

    def discover_schema(self) -> Dict[str, List[str]]:
        """Inspecte en lecture seule les colonnes disponibles des tables configurées."""
        schema: Dict[str, List[str]] = {}
        for _, tbl_name in self.config["tables"].items():
            validate_sql_identifier(tbl_name)
            if self.is_sqlite_mock:
                rows = self._execute_select(f"SELECT name FROM pragma_table_info('{tbl_name}')")
                schema[tbl_name] = [str(r[0]) for r in rows]
            else:
                rows = self._execute_select(
                    "SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_NAME = ? ORDER BY ORDINAL_POSITION",
                    (tbl_name,),
                )
                schema[tbl_name] = [str(r[0]) for r in rows]
        return schema

    def get_info_dossier(self) -> Optional[Dict[str, Any]]:
        """
        Lit la fiche du dossier courant dans `[PSDOSSIER].[dbo].[DOSSIER]` (lecture seule)
        pour récupérer `lib` (nom de société, ex: 'MEUBLES CINQ ETOILES'), `coddos`, `codtva`,
        `valtimbre` et les lignes `ent1`..`ent5`.
        """
        if self.is_sqlite_mock:
            return None
        db_name = str(self.config.get("connection", {}).get("database", "")).strip()
        if not db_name:
            return None
        sql = (
            "SELECT TOP 1 [coddos], [BDsql], [lib], [spe], [adr], [ville], [tel1], [tel2], "
            "[codtva], [rc], [valtimbre], [taufodec], [ent1], [ent2], [ent3], [ent4], [ent5] "
            "FROM [PSDOSSIER].[dbo].[DOSSIER] WITH (NOLOCK) "
            "WHERE UPPER([BDsql]) = UPPER(?)"
        )
        try:
            rows = self._execute_select(sql, (db_name,))
        except Exception:
            return None
        if not rows:
            return None
        r = rows[0]
        entetes = [str(x).strip() for x in r[12:17] if x is not None and str(x).strip()]
        taux_fodec = str(to_decimal(r[11], "0.01")) if r[11] not in (None, "") else "0.00"
        return {
            "coddos": str(r[0] or "").strip(),
            "bd_sql": str(r[1] or "").strip(),
            "nom_societe": str(r[2] or "").strip(),
            "specialite": str(r[3] or "").strip(),
            "adresse": str(r[4] or "").strip(),
            "ville": str(r[5] or "").strip(),
            "tel1": str(r[6] or "").strip(),
            "tel2": str(r[7] or "").strip(),
            "codtva": str(r[8] or "").strip(),
            "rc": str(r[9] or "").strip(),
            "valtimbre": str(_safe_money(r[10])) if r[10] is not None else "1.000",
            "taux_fodec": taux_fodec,
            "assujetti_fodec": Decimal(taux_fodec) > Decimal("0"),
            "lignes": entetes,
        }

    def lister_entetes_magasins(self) -> List[Dict[str, Any]]:
        """
        Télécharge en lecture seule l'entête du dossier / des magasins depuis la table Polysoft
        `ParamMagasin` (`CodDep`, `Entete1`..`Entete5`).
        """
        tbl = validate_sql_identifier(self.config.get("tables", {}).get("param_magasin", "ParamMagasin"))
        cols = "[CodDep], [Entete1], [Entete2], [Entete3], [Entete4], [Entete5]"
        sql = self._build_top_select(cols, f"{tbl}{self._nolock()}", "", "ORDER BY [CodDep]", 50)
        rows = self._execute_select(sql)
        result: List[Dict[str, Any]] = []
        for r in rows:
            lignes = [str(x).strip() for x in r[1:6] if x is not None and str(x).strip()]
            result.append({"cod_dep": str(r[0] or "").strip(), "lignes": lignes})
        return result

    def get_entete_dossier(self, code_depot: Optional[str] = None) -> List[str]:
        """Retourne les lignes d'entête Polysoft du dépôt demandé (ou du dépôt principal par défaut)."""
        entetes = self.lister_entetes_magasins()
        if not entetes:
            return []
        if code_depot and code_depot.strip():
            cible = code_depot.strip().upper()
            for e in entetes:
                if e["cod_dep"].upper() == cible:
                    return e["lignes"]
        for e in entetes:
            if e["cod_dep"].upper() == "DC":
                return e["lignes"]
        return entetes[0]["lignes"]
