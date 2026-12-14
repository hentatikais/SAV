# -*- coding: utf-8 -*-
"""
ui/dialog_polysoft.py — Fenêtre de configuration et connexion lecture seule à l'ERP Polysoft.

Respecte les Hard Constraints :
  - Mot de passe chiffré localement via Windows DPAPI (`password_dpapi` dans `erp_config.json`),
    jamais stocké en clair (Hard Constraint #7).
  - Test de connexion exécuté en arrière-plan via `AsyncWorker` (Hard Constraint #4).
  - Connexion strictement lecture seule (`ApplicationIntent=ReadOnly`, `SET LOCK_TIMEOUT 3000`).
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

from PySide6.QtCore import QThreadPool
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from erp_gateway import ERPConfigError, PolysoftERPGateway
from sav_security import dpapi_decrypt, dpapi_encrypt
from ui.workers import AsyncWorker

try:
    import pyodbc  # type: ignore
except ImportError:  # pragma: no cover
    pyodbc = None


def _list_sql_server_drivers() -> List[str]:
    defaults = [
        "ODBC Driver 18 for SQL Server",
        "ODBC Driver 17 for SQL Server",
        "SQL Server",
    ]
    if pyodbc is None:
        return defaults
    try:
        installed = [d for d in pyodbc.drivers() if "sql server" in d.lower()]
        return installed or defaults
    except Exception:
        return defaults


_POLYSOFT_DEFAULT_SCHEMA: Dict[str, Any] = {
    "connection": {
        "driver": "ODBC Driver 17 for SQL Server",
        "server": "SERVEUR-ERP\\SQLEXPRESS",
        "database": "POLYSOFT",
        "uid": "sav_reader",
        "trusted_connection": False,
        "timeout_sec": 7,
        "lock_timeout_ms": 3000,
    },
    "tables": {
        "client": "CLIENT",
        "bc_entete": "BCDVCLI",
        "bc_lignes": "LIGBCDVCLI",
        "bl": "BLBR",
        "reglement": "REGCLI",
        "article": "ARTICLE",
    },
    "columns": {
        "client": {
            "code": "codcli",
            "nom": "raisoc",
            "telephone": "tel1",
            "telephone_2": "tel2",
            "adresse": "adr",
            "ville": "ville",
            "matricule_fiscal": "codtva",
            "cin": "cin",
        },
        "bc_entete": {
            "numero": "numfac",
            "type_facture": "typfac",
            "annuler": "annuler",
            "date_bc": "datBc",
            "date_facture": "datfac",
            "date_livraison": "DateLiv",
            "code_client": "codcli",
            "nom_client": "raisoc",
            "depot": "CodDep",
            "montant": "mntbon",
            "total_acompte": "TotAcmpt",
            "total_livre": "TotLivre",
        },
        "bc_lignes": {
            "numero_bc": "numfac",
            "code_article": "codart",
            "designation": "desart",
            "quantite": "quantite",
            "prix_ttc": "ttclig",
        },
        "bl": {
            "numero": "numfac",
            "numero_bc": "numcom",
            "type_facture": "typfac",
            "annuler": "annuler",
            "date_livraison": "datfac",
            "code_client": "codcli",
            "code_article": "",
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
            "famille": "famart",
            "fournisseur": "codfrs",
            "prix_vente_ht": "PUDHT",
            "taux_tva": "tautva",
            "duree_garantie_mois": "durgar",
        },
    },
}


def _is_legacy_broken_template(cfg: Dict[str, Any]) -> bool:
    """Détecte un `erp_config.json` généré par l'ancien fallback (`tel`/`gsm`/`matfisc`/`BCDVCLIL`)."""
    tables = cfg.get("tables") or {}
    cli_cols = (cfg.get("columns") or {}).get("client") or {}
    return (
        tables.get("bc_lignes") == "BCDVCLIL"
        and cli_cols.get("telephone") == "tel"
        and cli_cols.get("telephone_2") == "gsm"
        and cli_cols.get("matricule_fiscal") == "matfisc"
    )


def _load_template_schema(example_path: Path) -> Dict[str, Any]:
    candidates = [
        example_path,
        Path(__file__).resolve().parent.parent / "erp_config.example.json",
        Path(sys.executable).resolve().parent / "erp_config.example.json",
    ]
    for cand in candidates:
        if cand.is_file():
            try:
                return json.loads(cand.read_text(encoding="utf-8"))
            except Exception:
                continue
    return json.loads(json.dumps(_POLYSOFT_DEFAULT_SCHEMA))


def repair_erp_config_if_legacy(
    config_path: Path,
    example_path: Path = Path("erp_config.example.json"),
) -> bool:
    """
    Répare sur disque un `erp_config.json` créé par l'ancien template défectueux (`tel`/`gsm`/`matfisc`/`BCDVCLIL`)
    en mettant à jour `tables` et `columns` sans toucher à `connection` ni au mot de passe DPAPI.
    Retourne `True` si le fichier a été réparé.
    """
    if not config_path.is_file():
        return False
    try:
        cfg = json.loads(config_path.read_text(encoding="utf-8"))
        if not _is_legacy_broken_template(cfg):
            return False
        tpl = _load_template_schema(example_path)
        cfg["tables"] = json.loads(json.dumps(tpl["tables"]))
        cfg["columns"] = json.loads(json.dumps(tpl["columns"]))
        config_path.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
        return True
    except Exception:
        return False


def _load_base_config(config_path: Path, example_path: Path) -> Dict[str, Any]:
    if config_path.is_file():
        cfg = json.loads(config_path.read_text(encoding="utf-8"))
        if _is_legacy_broken_template(cfg):
            tpl = _load_template_schema(example_path)
            cfg["tables"] = json.loads(json.dumps(tpl["tables"]))
            cfg["columns"] = json.loads(json.dumps(tpl["columns"]))
        return cfg
    return _load_template_schema(example_path)


class DialogConnexionPolysoft(QDialog):
    """Fenêtre de paramétrage et de test de connexion SQL Server lecture seule vers Polysoft."""

    def __init__(
        self,
        config_path: str | Path = "erp_config.json",
        example_path: str | Path = "erp_config.example.json",
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.config_path = Path(config_path)
        self.example_path = Path(example_path)
        self.pool = QThreadPool.globalInstance()
        self._base_config = _load_base_config(self.config_path, self.example_path)
        self.gateway: Optional[PolysoftERPGateway] = None

        self.setWindowTitle("Connexion ERP Polysoft (Lecture seule)")
        self.setFixedWidth(500)
        self._build_ui()
        self._populate_fields()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)

        info = QLabel(
            "Connexion strictement en <b>lecture seule</b> (<code>ApplicationIntent=ReadOnly</code>, "
            "<code>LOCK_TIMEOUT</code>). Le mot de passe est chiffré localement par Windows DPAPI."
        )
        info.setWordWrap(True)
        root.addWidget(info)

        form = QFormLayout()
        self.cmb_driver = QComboBox()
        self.cmb_driver.setEditable(True)
        for drv in _list_sql_server_drivers():
            self.cmb_driver.addItem(drv)

        self.txt_server = QLineEdit()
        self.txt_server.setPlaceholderText(r"Ex: SERVEUR-ERP\SQLEXPRESS ou 192.168.1.10,1433")

        self.txt_database = QLineEdit()
        self.txt_database.setPlaceholderText("Ex: POLYSOFT")

        self.chk_trusted = QCheckBox("Authentification Windows (Trusted Connection)")
        self.chk_trusted.toggled.connect(self._toggle_sql_auth)

        self.txt_uid = QLineEdit()
        self.txt_uid.setPlaceholderText("sav_reader")

        self.txt_pwd = QLineEdit()
        self.txt_pwd.setEchoMode(QLineEdit.EchoMode.Password)
        self.txt_pwd.setPlaceholderText("Mot de passe SQL Server (chiffré DPAPI)")

        self.spn_timeout = QSpinBox()
        self.spn_timeout.setRange(2, 30)
        self.spn_timeout.setSuffix(" s")

        form.addRow("Pilote ODBC :", self.cmb_driver)
        form.addRow("Serveur SQL :", self.txt_server)
        form.addRow("Base Polysoft :", self.txt_database)
        form.addRow("", self.chk_trusted)
        form.addRow("Utilisateur SQL :", self.txt_uid)
        form.addRow("Mot de passe :", self.txt_pwd)
        form.addRow("Timeout :", self.spn_timeout)
        root.addLayout(form)

        self.lbl_status = QLabel("")
        self.lbl_status.setWordWrap(True)
        root.addWidget(self.lbl_status)

        hl = QHBoxLayout()
        self.btn_test = QPushButton("Tester la connexion")
        self.btn_test.setProperty("secondary", True)
        self.btn_test.clicked.connect(self._on_test)

        btn_cancel = QPushButton("Annuler")
        btn_cancel.setProperty("secondary", True)
        btn_cancel.clicked.connect(self.reject)

        self.btn_save = QPushButton("Enregistrer && Connecter")
        self.btn_save.clicked.connect(self._on_save)

        hl.addWidget(self.btn_test)
        hl.addStretch()
        hl.addWidget(btn_cancel)
        hl.addWidget(self.btn_save)
        root.addLayout(hl)

    def _populate_fields(self) -> None:
        conn = self._base_config.get("connection", {})
        driver = str(conn.get("driver", "ODBC Driver 17 for SQL Server"))
        idx = self.cmb_driver.findText(driver)
        if idx >= 0:
            self.cmb_driver.setCurrentIndex(idx)
        else:
            self.cmb_driver.setEditText(driver)

        self.txt_server.setText(str(conn.get("server", "")))
        self.txt_database.setText(str(conn.get("database", "")))
        trusted = bool(conn.get("trusted_connection", False))
        self.chk_trusted.setChecked(trusted)
        self.txt_uid.setText(str(conn.get("uid", "sav_reader")))
        self.spn_timeout.setValue(int(conn.get("timeout_sec", 5)))

        enc_pwd = conn.get("password_dpapi")
        if enc_pwd:
            try:
                self.txt_pwd.setText(dpapi_decrypt(str(enc_pwd)))
            except Exception:
                pass
        self._toggle_sql_auth(trusted)

    def _toggle_sql_auth(self, trusted: bool) -> None:
        self.txt_uid.setEnabled(not trusted)
        self.txt_pwd.setEnabled(not trusted)

    def build_config_dict(self, include_encrypted_password: bool = True) -> Dict[str, Any]:
        cfg = json.loads(json.dumps(self._base_config))
        conn = cfg.setdefault("connection", {})
        conn["driver"] = self.cmb_driver.currentText().strip()
        conn["server"] = self.txt_server.text().strip()
        conn["database"] = self.txt_database.text().strip()
        conn["trusted_connection"] = self.chk_trusted.isChecked()
        conn["uid"] = self.txt_uid.text().strip()
        conn["timeout_sec"] = self.spn_timeout.value()
        conn.setdefault("lock_timeout_ms", 3000)

        conn.pop("password", None)  # Jamais de mot de passe en clair (Hard Constraint #7)
        pwd = self.txt_pwd.text()
        if include_encrypted_password and pwd and not conn["trusted_connection"]:
            conn["password_dpapi"] = dpapi_encrypt(pwd)
        elif conn["trusted_connection"]:
            conn.pop("password_dpapi", None)
        return cfg

    def _on_test(self) -> None:
        if not self.txt_server.text().strip() or not self.txt_database.text().strip():
            QMessageBox.warning(self, "Validation", "Renseignez le serveur SQL et le nom de la base Polysoft.")
            return
        self.btn_test.setEnabled(False)
        self.lbl_status.setText("Test de connexion SQL Server en cours...")

        cfg = self.build_config_dict(include_encrypted_password=False)
        pwd = self.txt_pwd.text() if not self.chk_trusted.isChecked() else None

        def _run_test() -> Dict[str, Any]:
            with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as tmp:
                json.dump(cfg, tmp, ensure_ascii=False)
                tmp_path = Path(tmp.name)
            try:
                gw = PolysoftERPGateway(tmp_path, password=pwd)
                return gw.check_health()
            finally:
                tmp_path.unlink(missing_ok=True)

        worker = AsyncWorker(_run_test)
        worker.signals.finished.connect(self._on_test_done)
        worker.signals.error.connect(self._on_test_error)
        self.pool.start(worker)

    def _on_test_done(self, res: Dict[str, Any]) -> None:
        self.btn_test.setEnabled(True)
        if res.get("status") == "ONLINE":
            self.lbl_status.setStyleSheet("color: #16A34A; font-weight: 600;")
            self.lbl_status.setText(f"✅ Connexion Polysoft réussie (latence : {res.get('latency_ms', 0)} ms).")
        else:
            self.lbl_status.setStyleSheet("color: #DC2626; font-weight: 600;")
            self.lbl_status.setText(f"❌ Échec connexion : {res.get('error', 'Serveur injoignable')}")

    def _on_test_error(self, exc: Exception) -> None:
        self.btn_test.setEnabled(True)
        self.lbl_status.setStyleSheet("color: #DC2626; font-weight: 600;")
        self.lbl_status.setText(f"❌ Erreur : {exc}")

    def _on_save(self) -> None:
        if not self.txt_server.text().strip() or not self.txt_database.text().strip():
            QMessageBox.warning(self, "Validation", "Renseignez le serveur SQL et le nom de la base Polysoft.")
            return
        try:
            cfg = self.build_config_dict(include_encrypted_password=True)
            self.config_path.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
            self.gateway = PolysoftERPGateway(self.config_path)
            self.accept()
        except (ERPConfigError, OSError) as exc:
            QMessageBox.critical(self, "Erreur d'enregistrement", str(exc))
