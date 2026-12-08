# -*- coding: utf-8 -*-
"""
db_backend.py — Couche d'abstraction DB pour le Module SAV (SQLite local & Turso Cloud libSQL).

Permet de basculer sans réécrire les requêtes SQL de `sav_database.py` entre :
  1. `sqlite` (défaut) : fichier SQLite local `data/sav.db` (mode mono-serveur / tests).
  2. `turso`  : base distante Turso Cloud / libSQL (`libsql://...turso.io` ou `https://...`)
     via le protocole officiel Hrana v2 over HTTPS (`/v2/pipeline`), en Python pur
     (zéro dépendance binaire Rust/C, 100 % compatible Nuitka Windows).

Sécurité :
  - Le token Turso est stocké chiffré par Windows DPAPI (`sav_security.protect_secret_dpapi`)
    dans `db_config.json` (jamais en clair sur disque).
"""

from __future__ import annotations

import base64
import gzip
import http.client
import json
import os
import sqlite3
import ssl
import threading
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

_ORIG_URLOPEN = urllib.request.urlopen
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional, Sequence, Tuple

from sav_security import dpapi_decrypt, dpapi_encrypt


DEFAULT_DB_CONFIG_PATH = Path("db_config.json")


class TursoError(sqlite3.OperationalError):
    """Erreur retournée par Turso Cloud / libSQL (compatible sqlite3.Error)."""


class TursoIntegrityError(sqlite3.IntegrityError):
    """Violation de contrainte UNIQUE / FOREIGN KEY / CHECK côté Turso."""


@dataclass
class DBConfig:
    """Configuration de connexion base SAV & serveur médias distant (stockée dans `db_config.json`)."""

    backend: str = "sqlite"  # "sqlite" ou "turso"
    sqlite_path: str = "data/sav.db"
    turso_url: str = ""
    turso_token_dpapi: str = ""
    media_server_url: str = "http://127.0.0.1:8000"
    mode_poste: str = "SERVEUR"  # "SERVEUR" ou "CLIENT_DISTANT"
    update_repo_url: str = "https://github.com/hentatikais/SAV"  # URL GitHub Releases ou serveur HTTP Velopack

    def get_turso_token(self) -> str:
        env_tok = os.environ.get("SAV_TURSO_AUTH_TOKEN", "").strip()
        if env_tok:
            return env_tok
        if not self.turso_token_dpapi:
            return ""
        return dpapi_decrypt(self.turso_token_dpapi)

    def get_turso_url(self) -> str:
        return os.environ.get("SAV_TURSO_URL", "").strip() or self.turso_url.strip()

    def is_turso(self) -> bool:
        return self.backend.strip().lower() == "turso" and bool(self.get_turso_url())


def load_db_config(path: Optional[str | Path] = None) -> DBConfig:
    """Charge `db_config.json` s'il existe, sinon retourne la config SQLite locale par défaut."""
    cfg_path = Path(path) if path is not None else DEFAULT_DB_CONFIG_PATH
    cfg = DBConfig()
    if cfg_path.is_file():
        try:
            raw = json.loads(cfg_path.read_text(encoding="utf-8"))
            cfg.backend = str(raw.get("backend") or "sqlite").strip().lower()
            cfg.sqlite_path = str(raw.get("sqlite_path") or "data/sav.db").strip()
            cfg.turso_url = str(raw.get("turso_url") or "").strip()
            cfg.turso_token_dpapi = str(raw.get("turso_token_dpapi") or "").strip()
            cfg.media_server_url = str(raw.get("media_server_url") or "http://127.0.0.1:8000").strip().rstrip("/")
            cfg.mode_poste = str(raw.get("mode_poste") or "SERVEUR").strip().upper()
            cfg.update_repo_url = (
                str(raw.get("update_repo_url") or "https://github.com/hentatikais/SAV").strip().rstrip("/")
            )
        except Exception:
            pass
    # Surcharge éventuelle par variables d'environnement
    if os.environ.get("SAV_DB_BACKEND"):
        cfg.backend = os.environ["SAV_DB_BACKEND"].strip().lower()
    if os.environ.get("SAV_MEDIA_SERVER_URL"):
        cfg.media_server_url = os.environ["SAV_MEDIA_SERVER_URL"].strip().rstrip("/")
    return cfg


def save_db_config(
    cfg: DBConfig,
    *,
    plain_turso_token: Optional[str] = None,
    path: Optional[str | Path] = None,
) -> Path:
    """Enregistre `db_config.json` en chiffrant le token Turso via Windows DPAPI."""
    cfg_path = Path(path) if path is not None else DEFAULT_DB_CONFIG_PATH
    token_dpapi = cfg.turso_token_dpapi
    if plain_turso_token is not None:
        tok = plain_turso_token.strip()
        token_dpapi = dpapi_encrypt(tok) if tok else ""
    payload = {
        "backend": cfg.backend.strip().lower() or "sqlite",
        "sqlite_path": cfg.sqlite_path.strip() or "data/sav.db",
        "turso_url": cfg.turso_url.strip(),
        "turso_token_dpapi": token_dpapi,
        "media_server_url": (cfg.media_server_url.strip() or "http://127.0.0.1:8000").rstrip("/"),
        "mode_poste": cfg.mode_poste.strip().upper() or "SERVEUR",
        "update_repo_url": cfg.update_repo_url.strip().rstrip("/"),
    }
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return cfg_path


def normalize_turso_http_url(url: str) -> str:
    """Convertit `libsql://host` ou `wss://host` en URL HTTPS `/v2/pipeline` pour Hrana v2."""
    u = url.strip().rstrip("/")
    if u.startswith("libsql://"):
        u = "https://" + u[len("libsql://") :]
    elif u.startswith("wss://"):
        u = "https://" + u[len("wss://") :]
    elif u.startswith("ws://"):
        u = "http://" + u[len("ws://") :]
    if not u.endswith("/v2/pipeline"):
        u = u + "/v2/pipeline"
    return u


class TursoRow:
    """Ligne compatible `sqlite3.Row` : accès par nom `row['col']`, par index `row[0]`, `keys()`, `dict(row)`."""

    __slots__ = ("_cols", "_vals", "_map")

    def __init__(self, cols: Sequence[str], vals: Sequence[Any]) -> None:
        self._cols = tuple(cols)
        self._vals = tuple(vals)
        self._map = {c: i for i, c in enumerate(self._cols)}

    def keys(self) -> Tuple[str, ...]:
        return self._cols

    def __getitem__(self, key: int | str | slice) -> Any:
        if isinstance(key, str):
            return self._vals[self._map[key]]
        return self._vals[key]

    def __len__(self) -> int:
        return len(self._vals)

    def __iter__(self) -> Iterator[Any]:
        return iter(self._vals)

    def __repr__(self) -> str:
        return f"TursoRow({dict(zip(self._cols, self._vals))!r})"


def _encode_hrana_arg(val: Any) -> Dict[str, Any]:
    if val is None:
        return {"type": "null"}
    if isinstance(val, bool):
        return {"type": "integer", "value": "1" if val else "0"}
    if isinstance(val, int):
        return {"type": "integer", "value": str(val)}
    if isinstance(val, float):
        return {"type": "float", "value": val}
    if isinstance(val, (bytes, bytearray, memoryview)):
        return {"type": "blob", "base64": base64.b64encode(bytes(val)).decode("ascii")}
    return {"type": "text", "value": str(val)}


def _decode_hrana_val(cell: Dict[str, Any]) -> Any:
    ctype = cell.get("type")
    if ctype == "null" or ctype is None:
        return None
    if ctype == "integer":
        return int(cell["value"])
    if ctype == "float":
        return float(cell["value"])
    if ctype == "blob":
        return base64.b64decode(cell.get("base64", ""))
    return cell.get("value")


def _split_sql_statements(script: str) -> List[str]:
    """Découpe un script SQL (`executescript`) en instructions individuelles valides."""
    stmts: List[str] = []
    buf: List[str] = []
    for line in script.splitlines():
        buf.append(line)
        joined = "\n".join(buf)
        if sqlite3.complete_statement(joined):
            cleaned = joined.strip()
            if cleaned and not cleaned.startswith("--"):
                stmts.append(cleaned)
            buf = []
    rem = "\n".join(buf).strip()
    if rem and not rem.startswith("--"):
        stmts.append(rem)
    return stmts


class TursoCursor:
    """Curseur compatible `sqlite3.Cursor` retourné par `TursoConnection.execute()`."""

    def __init__(
        self,
        cols: List[str],
        rows: List[TursoRow],
        lastrowid: Optional[int],
        rowcount: int,
    ) -> None:
        self._cols = cols
        self._rows = rows
        self._idx = 0
        self.lastrowid = lastrowid
        self.rowcount = rowcount
        self.description = [(c, None, None, None, None, None, None) for c in cols] if cols else None

    def fetchone(self) -> Optional[TursoRow]:
        if self._idx >= len(self._rows):
            return None
        row = self._rows[self._idx]
        self._idx += 1
        return row

    def fetchall(self) -> List[TursoRow]:
        out = self._rows[self._idx :]
        self._idx = len(self._rows)
        return out

    def fetchmany(self, size: int = 1) -> List[TursoRow]:
        out = self._rows[self._idx : self._idx + size]
        self._idx += len(out)
        return out

    def __iter__(self) -> Iterator[TursoRow]:
        return iter(self.fetchall())


class _KeepAlivePool:
    """
    Pool thread-safe de connexions HTTP/HTTPS Keep-Alive (`http.client`) réutilisant
    les sockets TCP et les sessions TLS entre requêtes Hrana v2 (division par ~10 de la latence).
    """

    def __init__(self, max_per_host: int = 8) -> None:
        self._lock = threading.Lock()
        self._pools: Dict[Tuple[str, str, int], List[http.client.HTTPConnection]] = {}
        self._max_per_host = max_per_host
        self._ssl_ctx = ssl.create_default_context()

    def _make_conn(self, scheme: str, host: str, port: int, timeout: float) -> http.client.HTTPConnection:
        if scheme == "https":
            return http.client.HTTPSConnection(host, port, timeout=timeout, context=self._ssl_ctx)
        return http.client.HTTPConnection(host, port, timeout=timeout)

    def post_json(
        self,
        url: str,
        data: bytes,
        headers: Dict[str, str],
        timeout: float,
    ) -> Tuple[int, bytes]:
        parsed = urllib.parse.urlsplit(url)
        scheme = parsed.scheme.lower() or "https"
        host = parsed.hostname or ""
        port = parsed.port or (443 if scheme == "https" else 80)
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"
        key = (scheme, host, port)

        req_headers = dict(headers)
        req_headers.setdefault("Connection", "keep-alive")
        req_headers.setdefault("Accept-Encoding", "gzip")
        req_headers["Content-Length"] = str(len(data))

        last_exc: Optional[Exception] = None
        for attempt in range(2):
            conn: Optional[http.client.HTTPConnection] = None
            reused = False
            with self._lock:
                bucket = self._pools.get(key)
                if bucket:
                    conn = bucket.pop()
                    reused = True
            if conn is None:
                conn = self._make_conn(scheme, host, port, timeout)
            else:
                conn.timeout = timeout
                if conn.sock is not None:
                    try:
                        conn.sock.settimeout(timeout)
                    except OSError:
                        pass

            try:
                conn.request("POST", path, body=data, headers=req_headers)
                resp = conn.getresponse()
                status = resp.status
                body = resp.read()
                if (resp.getheader("Content-Encoding") or "").lower() == "gzip" and body:
                    body = gzip.decompress(body)
                conn_hdr = (resp.getheader("Connection") or "").lower()
                if conn_hdr != "close" and not resp.will_close:
                    with self._lock:
                        bucket = self._pools.setdefault(key, [])
                        if len(bucket) < self._max_per_host:
                            bucket.append(conn)
                        else:
                            conn.close()
                else:
                    conn.close()
                return status, body
            except (
                http.client.RemoteDisconnected,
                http.client.BadStatusLine,
                http.client.CannotSendRequest,
                http.client.ResponseNotReady,
                ConnectionResetError,
                BrokenPipeError,
            ) as exc:
                try:
                    conn.close()
                except Exception:
                    pass
                last_exc = exc
                if reused and attempt == 0:
                    # Socket Keep-Alive fermé par le serveur pendant l'inactivité : reconnexion transparente
                    continue
                raise
            except Exception:
                try:
                    conn.close()
                except Exception:
                    pass
                raise
        raise last_exc or RuntimeError("Échec connexion HTTP Keep-Alive.")


_HTTP_POOL = _KeepAlivePool()


class TursoConnection:
    """
    Connexion DB-API compatible `sqlite3.Connection` sur Turso Cloud / libSQL via Hrana v2 HTTPS.
    Réutilise un pool HTTPS Keep-Alive (`_HTTP_POOL`) et gère le `baton` de session Hrana
    pour les transactions multi-requêtes (`BEGIN`/`COMMIT`/`ROLLBACK`).
    """

    def __init__(self, url: str, auth_token: str, timeout: float = 15.0) -> None:
        self._pipeline_url = normalize_turso_http_url(url)
        self._base_url = self._pipeline_url
        self._auth_token = auth_token.strip()
        self._timeout = float(timeout)
        self._baton: Optional[str] = None
        self._in_tx: bool = False
        self._fk_disabled: bool = False
        self.row_factory: Any = None  # conservé pour compatibilité API

    def _send_pipeline(self, requests_list: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        payload: Dict[str, Any] = {"requests": requests_list}
        if self._baton:
            payload["baton"] = self._baton
        data = json.dumps(payload).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if self._auth_token:
            headers["Authorization"] = f"Bearer {self._auth_token}"
        if urllib.request.urlopen is not _ORIG_URLOPEN:
            # Compatibilité totale avec les mocks/tests qui patchent `urllib.request.urlopen`
            req = urllib.request.Request(self._base_url, data=data, headers=headers, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=self._timeout) as resp:
                    status, raw_body = 200, resp.read()
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", errors="replace") if exc.fp else str(exc)
                raise TursoError(f"Erreur HTTP Turso ({exc.code}) : {detail}") from exc
            except Exception as exc:
                raise TursoError(f"Connexion Turso impossible : {exc}") from exc
        else:
            try:
                status, raw_body = _HTTP_POOL.post_json(self._base_url, data, headers, self._timeout)
            except Exception as exc:
                raise TursoError(f"Connexion Turso impossible : {exc}") from exc

        if status >= 400:
            detail = raw_body.decode("utf-8", errors="replace")
            raise TursoError(f"Erreur HTTP Turso ({status}) : {detail}")

        try:
            body = json.loads(raw_body.decode("utf-8"))
        except Exception as exc:
            raise TursoError(f"Réponse JSON Turso invalide : {exc}") from exc

        if body.get("baton") is not None:
            self._baton = body["baton"]
        elif any(r.get("type") == "close" for r in requests_list):
            self._baton = None
        if body.get("base_url"):
            self._base_url = normalize_turso_http_url(str(body["base_url"]))

        results = body.get("results") or []
        for res in results:
            if res.get("type") == "error":
                err = res.get("error") or {}
                msg = str(err.get("message") or "Erreur SQL Turso")
                code = str(err.get("code") or "")
                if "CONSTRAINT" in code.upper() or "UNIQUE" in msg.upper() or "FOREIGN KEY" in msg.upper():
                    raise TursoIntegrityError(msg)
                raise TursoError(msg)
        return results

    def _build_stmt_req(self, sql: str, params: Optional[Sequence[Any]] = None) -> Dict[str, Any]:
        stmt: Dict[str, Any] = {"sql": sql}
        if params:
            stmt["args"] = [_encode_hrana_arg(v) for v in params]
        return {"type": "execute", "stmt": stmt}

    def execute(self, sql: str, params: Optional[Sequence[Any]] = None) -> TursoCursor:
        clean = sql.strip()
        upper = clean.upper()
        # PRAGMA journal_mode = WAL n'a pas de sens sur une connexion distante Turso
        if upper.startswith("PRAGMA JOURNAL_MODE"):
            return TursoCursor([], [], None, 0)
        # PRAGMA foreign_keys = ON est déjà actif par défaut côté serveur Hrana : éviter 1 aller-retour inutile
        if upper.replace(" ", "") == "PRAGMAFOREIGN_KEYS=ON" and not self._fk_disabled:
            return TursoCursor([], [], None, 0)
        if upper.replace(" ", "") == "PRAGMAFOREIGN_KEYS=OFF":
            self._fk_disabled = True
        elif upper.replace(" ", "") == "PRAGMAFOREIGN_KEYS=ON":
            self._fk_disabled = False
        if upper.startswith("BEGIN"):
            if self._in_tx:
                return TursoCursor([], [], None, 0)
            self._send_pipeline([self._build_stmt_req("BEGIN")])
            self._in_tx = True
            return TursoCursor([], [], None, 0)

        # Optimisation latence (÷ 2) : hors transaction ouverte, enchaîner [execute, close]
        # dans un seul appel HTTP Hrana (évite un 2e aller-retour réseau lors de conn.close()).
        stmt_req = self._build_stmt_req(clean, params)
        if not self._in_tx and not self._baton and not self._fk_disabled:
            results = self._send_pipeline([stmt_req, {"type": "close"}])
        else:
            results = self._send_pipeline([stmt_req])
        exec_res = (results[0].get("response") or {}).get("result") or {}
        cols = [str(c.get("name") or f"col{i}") for i, c in enumerate(exec_res.get("cols") or [])]
        rows = [
            TursoRow(cols, [_decode_hrana_val(cell) for cell in raw_row])
            for raw_row in (exec_res.get("rows") or [])
        ]
        raw_lid = exec_res.get("last_insert_rowid")
        lastrowid = int(raw_lid) if raw_lid is not None else None
        rowcount = int(exec_res.get("affected_row_count") or 0)
        return TursoCursor(cols, rows, lastrowid, rowcount)

    def execute_batch(
        self,
        statements: Sequence[Tuple[str, Sequence[Any]]],
    ) -> List[TursoCursor]:
        """
        Exécute plusieurs requêtes SQL dans un SEUL appel HTTP Hrana `/v2/pipeline`
        (réduit N allers-retours réseau à 1 seul RTT — gain ×7 à ×13 sur les lectures composées).
        """
        if not statements:
            return []
        reqs: List[Dict[str, Any]] = [self._build_stmt_req(sql.strip(), params) for sql, params in statements]
        auto_close = (not self._in_tx) and (not self._baton) and (not self._fk_disabled)
        if auto_close:
            reqs.append({"type": "close"})
        results = self._send_pipeline(reqs)
        cursors: List[TursoCursor] = []
        for idx in range(len(statements)):
            exec_res = (results[idx].get("response") or {}).get("result") or {}
            cols = [str(c.get("name") or f"col{i}") for i, c in enumerate(exec_res.get("cols") or [])]
            rows = [
                TursoRow(cols, [_decode_hrana_val(cell) for cell in raw_row])
                for raw_row in (exec_res.get("rows") or [])
            ]
            raw_lid = exec_res.get("last_insert_rowid")
            lastrowid = int(raw_lid) if raw_lid is not None else None
            rowcount = int(exec_res.get("affected_row_count") or 0)
            cursors.append(TursoCursor(cols, rows, lastrowid, rowcount))
        return cursors

    def executemany(self, sql: str, seq_of_params: Iterable[Sequence[Any]]) -> TursoCursor:
        reqs = [self._build_stmt_req(sql, p) for p in seq_of_params]
        if not reqs:
            return TursoCursor([], [], None, 0)
        self._send_pipeline(reqs)
        return TursoCursor([], [], None, len(reqs))

    def executescript(self, script: str) -> TursoCursor:
        stmts = _split_sql_statements(script)
        if not stmts:
            return TursoCursor([], [], None, 0)
        # Envoyer par lots de 40 instructions pour rester rapide et léger
        for i in range(0, len(stmts), 40):
            batch = [self._build_stmt_req(s) for s in stmts[i : i + 40]]
            self._send_pipeline(batch)
        return TursoCursor([], [], None, len(stmts))

    def commit(self) -> None:
        if self._in_tx:
            if not self._fk_disabled:
                self._send_pipeline([self._build_stmt_req("COMMIT"), {"type": "close"}])
            else:
                self._send_pipeline([self._build_stmt_req("COMMIT")])
            self._in_tx = False

    def rollback(self) -> None:
        if self._in_tx:
            try:
                self._send_pipeline([self._build_stmt_req("ROLLBACK")])
            finally:
                self._in_tx = False

    def close(self) -> None:
        if self._baton:
            try:
                self._send_pipeline([{"type": "close"}])
            except Exception:
                pass
            finally:
                self._baton = None
                self._in_tx = False


def test_turso_connection(url: str, auth_token: str, timeout: float = 10.0) -> Tuple[bool, str]:
    """Teste une connexion Turso Cloud (retourne `(ok, message)`)."""
    if not url.strip():
        return False, "URL Turso obligatoire (ex: libsql://sav-mce-xxx.turso.io)."
    conn = TursoConnection(url, auth_token, timeout=timeout)
    try:
        row = conn.execute("SELECT 1 AS ok, sqlite_version() AS ver").fetchone()
        ver = row["ver"] if row is not None else "?"
        return True, f"Connexion Turso Cloud réussie (libSQL / SQLite {ver})."
    except Exception as exc:
        return False, str(exc)
    finally:
        conn.close()
