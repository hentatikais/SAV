# -*- coding: utf-8 -*-
"""
sav_database.py — Couche de persistance indépendante de la Base SAV (v2.2).

Responsabilités :
  - Initialisation du schéma complet (tables de référence, `sav_ref_constats_rapides`,
    `sav_utilisateurs`, `sav_reclamations`, `sav_reclamation_lignes`, `sav_rendez_vous`,
    `sav_documents`, `sav_lignes_chiffrage`, `sav_reglements`, `sav_pieces_jointes`,
    `sav_pieces_consommees`, `sav_historique_statuts`).
  - Séquences atomiques transactionnelles (`sav_sequences`, RG-33).
  - Contrôle d'accès concurrent optimiste (`row_version`) sur `sav_reclamations` et `sav_documents`.
  - Validation stricte du workflow via `verifier_transition()` (RG-22, RG-24, RG-25).
  - Détection de doublons à l'ouverture (RG-17) et de conflits d'agenda technicien (RG-26).
  - Garde d'émission documentaire : aucun document (BE-, BR-, DEV-SAV-, BL-SAV-) n'est créé avant l'étape
    du workflow correspondante, ni en doublon dans un même cycle de vie du dossier.
  - Aucune suppression physique (`DELETE`) sur dossiers, documents ou règlements (RG-11).
  - Tous les montants stockés en texte décimal exact (`DECIMAL(15,3)` / `Decimal('0.001')`, RG-28).
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, Generator, List, Optional, Tuple

from models import (
    CanalReception,
    CanalSaisie,
    DOCUMENT_PREFIXES,
    LIBELLES_DOCUMENT,
    ModeIntervention,
    ModeReglement,
    Priorite,
    ROLES_DEROGATION,
    RoleUtilisateur,
    SAVAgent,
    SAVArticleExterne,
    SAVClient,
    SAVConstatRapide,
    SAVDocument,
    SAVHistoriqueStatut,
    SAVLigneChiffrage,
    SAVPieceConsommee,
    SAVPieceJointe,
    SAVReclamation,
    SAVReclamationLigne,
    SAVReglement,
    SAVRendezVous,
    SAVUtilisateur,
    SourceOrigine,
    STATUTS_DOCUMENT_INACTIFS,
    STATUTS_FINAUX,
    StatutDocument,
    StatutDossier,
    StatutRdv,
    StatutReglement,
    TRANSITIONS_AUTORISEES,
    TypeAgent,
    TypeDocument,
    TypeGarantie,
    TypeLigne,
    TypePieceJointe,
    TypePrestation,
    TypeRdv,
    ZERO_TND,
    to_decimal,
    to_tnd,
    verifier_creation_document,
    verifier_transition,
)
from sav_security import hash_password, utilisateur_a_permission, verify_password


class OptimisticLockError(RuntimeError):
    """Levée en cas de modification concurrente détectée par `row_version` (§1.5)."""


class WorkflowError(ValueError):
    """Levée lorsqu'une transition de statut ou règle métier (RG-22/24/25/30) échoue."""


class ScheduleConflictError(ValueError):
    """Levée en cas de chevauchement d'agenda pour un technicien (RG-26)."""


DEFAULT_CONSTATS_RAPIDES: List[Tuple[str, int]] = [
    ("Réglage effectué sur place", 10),
    ("Mécanisme bloqué / défectueux", 20),
    ("Tissu ou couture endommagé", 30),
    ("Structure / bois fissuré", 40),
    ("Pièce de rechange à commander", 50),
    ("Dommage client / hors garantie", 60),
    ("Retour atelier indispensable", 70),
]

DEFAULT_CAUSES_PANNE: List[Tuple[str, int]] = [
    ("Défaut de fabrication", 1),
    ("Défaut mécanisme / quincaillerie", 1),
    ("Défaut couture / revêtement", 1),
    ("Dommage accidentel client", 0),
    ("Usure normale / mauvaise utilisation", 0),
]


def _dt_to_str(val: Optional[datetime]) -> Optional[str]:
    return val.isoformat(sep=" ", timespec="seconds") if val else None


def _date_to_str(val: Optional[date]) -> Optional[str]:
    return val.isoformat() if val else None


def _parse_dt(val: Optional[str]) -> Optional[datetime]:
    if not val:
        return None
    return datetime.fromisoformat(val)


def _parse_d(val: Optional[str]) -> Optional[date]:
    if not val:
        return None
    return date.fromisoformat(val[:10])


def _last_id(cur: Any) -> int:
    assert cur.lastrowid is not None
    return int(cur.lastrowid)


class SAVDatabase:
    """
    Gestionnaire de persistance de la base SAV indépendante.
    Supporte :
      - SQLite local en mode WAL (`data/sav.db`, défaut pour mono-serveur & tests),
      - Turso Cloud / libSQL multi-utilisateurs via `db_backend.py` (Hrana v2 HTTPS).
    """

    SCHEMA_VERSION = "2026.12.08"

    def __init__(
        self,
        db_path: str | Path = "data/sav.db",
        *,
        db_config: Optional[Any] = None,
    ) -> None:
        self._db_config = db_config
        self.is_turso: bool = bool(db_config is not None and db_config.is_turso())
        self._cache_lock = threading.Lock()
        self._ref_cache: Dict[str, Tuple[float, Any]] = {}
        self._ref_cache_ttl: float = 60.0
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        resolved = self.db_path.resolve()
        self.media_dir = (resolved.parent.parent / "media") if resolved.parent.name == "data" else (resolved.parent / "media")
        if self.is_turso and self._remote_schema_is_current():
            return
        self._init_schema()
        self._seed_reference_data()
        self._normaliser_chemins_medias()
        self._mark_schema_version()

    def _remote_schema_is_current(self) -> bool:
        """Vérifie en 1 seule requête HTTPS si le schéma distant est déjà à jour (démarrage < 1 s)."""
        try:
            with self._connection() as conn:
                row = conn.execute(
                    "SELECT valeur FROM sav_parametres WHERE cle = ?",
                    ("schema_version",),
                ).fetchone()
                return row is not None and str(row["valeur"] or "") == self.SCHEMA_VERSION
        except Exception:
            return False

    def invalider_cache_referentiels(self, prefix: Optional[str] = None) -> None:
        """Vide le cache mémoire des référentiels (ou uniquement les clés commençant par `prefix`)."""
        with self._cache_lock:
            if not prefix:
                self._ref_cache.clear()
            else:
                for k in [k for k in self._ref_cache if k.startswith(prefix)]:
                    self._ref_cache.pop(k, None)

    def _cache_get(self, key: str) -> Any:
        if not self.is_turso:
            return None
        with self._cache_lock:
            item = self._ref_cache.get(key)
            if item is None:
                return None
            exp, val = item
            if time.monotonic() > exp:
                self._ref_cache.pop(key, None)
                return None
            return val

    def _cache_set(self, key: str, val: Any, ttl: Optional[float] = None) -> None:
        if not self.is_turso:
            return
        with self._cache_lock:
            self._ref_cache[key] = (time.monotonic() + (ttl or self._ref_cache_ttl), val)

    def _mark_schema_version(self) -> None:
        try:
            with self._connection() as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO sav_parametres (cle, valeur) VALUES (?, ?)",
                    ("schema_version", self.SCHEMA_VERSION),
                )
        except Exception:
            pass

    @classmethod
    def from_config(cls, config_path: Optional[str | Path] = None) -> "SAVDatabase":
        """Instancie `SAVDatabase` depuis `db_config.json` (SQLite local ou Turso Cloud)."""
        from db_backend import load_db_config

        cfg = load_db_config(config_path)
        return cls(cfg.sqlite_path, db_config=cfg)

    @contextmanager
    def _connection(self) -> Generator[Any, None, None]:
        if self.is_turso and self._db_config is not None:
            from db_backend import TursoConnection

            conn: Any = TursoConnection(
                self._db_config.get_turso_url(),
                self._db_config.get_turso_token(),
            )
            conn.execute("PRAGMA foreign_keys = ON")
        else:
            conn = sqlite3.connect(self.db_path, timeout=10.0)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA journal_mode = WAL")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connection() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS sav_sites (
                    id_site INTEGER PRIMARY KEY AUTOINCREMENT,
                    code_site TEXT NOT NULL UNIQUE,
                    libelle TEXT NOT NULL,
                    adresse TEXT DEFAULT '',
                    actif INTEGER NOT NULL DEFAULT 1
                );

                CREATE TABLE IF NOT EXISTS sav_ref_statuts (
                    code_statut TEXT PRIMARY KEY,
                    libelle TEXT NOT NULL,
                    est_final INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS sav_ref_transitions (
                    statut_source TEXT NOT NULL,
                    statut_cible TEXT NOT NULL,
                    PRIMARY KEY (statut_source, statut_cible)
                );

                CREATE TABLE IF NOT EXISTS sav_ref_causes_panne (
                    id_cause_panne INTEGER PRIMARY KEY AUTOINCREMENT,
                    libelle TEXT NOT NULL UNIQUE,
                    couvert_garantie INTEGER NOT NULL DEFAULT 1,
                    actif INTEGER NOT NULL DEFAULT 1
                );

                CREATE TABLE IF NOT EXISTS sav_ref_garantie (
                    id_garantie INTEGER PRIMARY KEY AUTOINCREMENT,
                    famille TEXT NOT NULL UNIQUE,
                    duree_mois INTEGER NOT NULL DEFAULT 12
                );

                CREATE TABLE IF NOT EXISTS sav_ref_constats_rapides (
                    id_constat INTEGER PRIMARY KEY AUTOINCREMENT,
                    libelle TEXT NOT NULL UNIQUE,
                    ordre INTEGER NOT NULL DEFAULT 0,
                    actif INTEGER NOT NULL DEFAULT 1
                );

                CREATE TABLE IF NOT EXISTS sav_parametres (
                    cle TEXT PRIMARY KEY,
                    valeur TEXT NOT NULL,
                    description TEXT DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS sav_sequences (
                    type_document TEXT NOT NULL,
                    annee INTEGER NOT NULL,
                    id_site INTEGER NOT NULL DEFAULT 1,
                    dernier_numero INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (type_document, annee, id_site)
                );

                CREATE TABLE IF NOT EXISTS sav_agents (
                    id_agent INTEGER PRIMARY KEY AUTOINCREMENT,
                    nom_complet TEXT NOT NULL,
                    specialite TEXT DEFAULT '',
                    type_agent TEXT NOT NULL DEFAULT 'INTERNE',
                    id_site INTEGER DEFAULT 1,
                    actif INTEGER NOT NULL DEFAULT 1
                );

                CREATE TABLE IF NOT EXISTS sav_camions (
                    id_camion INTEGER PRIMARY KEY AUTOINCREMENT,
                    matricule TEXT NOT NULL UNIQUE,
                    libelle TEXT DEFAULT '',
                    actif INTEGER NOT NULL DEFAULT 1
                );

                CREATE TABLE IF NOT EXISTS sav_chauffeurs (
                    id_chauffeur INTEGER PRIMARY KEY AUTOINCREMENT,
                    nom_complet TEXT NOT NULL UNIQUE,
                    telephone TEXT DEFAULT '',
                    id_camion_defaut INTEGER REFERENCES sav_camions(id_camion),
                    actif INTEGER NOT NULL DEFAULT 1
                );

                CREATE TABLE IF NOT EXISTS sav_utilisateurs (
                    id_utilisateur INTEGER PRIMARY KEY AUTOINCREMENT,
                    login TEXT NOT NULL UNIQUE,
                    mot_de_passe_hash TEXT NOT NULL,
                    nom_complet TEXT NOT NULL,
                    role TEXT NOT NULL,
                    id_agent INTEGER REFERENCES sav_agents(id_agent),
                    id_site INTEGER DEFAULT 1,
                    actif INTEGER NOT NULL DEFAULT 1,
                    doit_changer_mdp INTEGER NOT NULL DEFAULT 0,
                    date_creation TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS sav_clients (
                    id_client_sav INTEGER PRIMARY KEY AUTOINCREMENT,
                    code_client_erp TEXT,
                    est_externe INTEGER NOT NULL DEFAULT 0,
                    nom_raison_sociale TEXT NOT NULL,
                    telephone TEXT DEFAULT '',
                    telephone_2 TEXT DEFAULT '',
                    email TEXT,
                    adresse TEXT DEFAULT '',
                    ville TEXT DEFAULT '',
                    gouvernorat TEXT DEFAULT '',
                    matricule_fiscal TEXT,
                    cin TEXT,
                    date_snapshot_erp TEXT,
                    a_rapprocher_erp INTEGER NOT NULL DEFAULT 0
                );
                CREATE UNIQUE INDEX IF NOT EXISTS ux_sav_clients_code_erp
                    ON sav_clients(code_client_erp)
                    WHERE code_client_erp IS NOT NULL;

                CREATE TABLE IF NOT EXISTS sav_articles_externes (
                    id_article_ext INTEGER PRIMARY KEY AUTOINCREMENT,
                    designation TEXT NOT NULL,
                    marque_fournisseur TEXT DEFAULT '',
                    numero_serie TEXT,
                    date_achat_declaree TEXT,
                    date_creation TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS sav_reclamations (
                    id_reclamation INTEGER PRIMARY KEY AUTOINCREMENT,
                    numero_dossier TEXT NOT NULL UNIQUE,
                    id_site INTEGER NOT NULL DEFAULT 1,
                    date_creation TEXT NOT NULL,
                    cree_par TEXT NOT NULL,
                    date_modification TEXT NOT NULL,
                    modifie_par TEXT NOT NULL,
                    canal_reception TEXT NOT NULL,
                    priorite TEXT NOT NULL DEFAULT 'NORMALE',
                    source_origine TEXT NOT NULL,
                    id_client_sav INTEGER NOT NULL REFERENCES sav_clients(id_client_sav),
                    numero_bc_erp TEXT,
                    date_bc_erp TEXT,
                    magasin_bc_erp TEXT,
                    mode_intervention TEXT NOT NULL,
                    adresse_intervention TEXT DEFAULT '',
                    statut_global TEXT NOT NULL DEFAULT 'PRISE_EN_CHARGE',
                    id_agent_affecte INTEGER REFERENCES sav_agents(id_agent),
                    date_reception_usine TEXT,
                    date_fin_reparation TEXT,
                    date_cloture TEXT,
                    nb_reouvertures INTEGER NOT NULL DEFAULT 0,
                    motif_annulation TEXT,
                    row_version INTEGER NOT NULL DEFAULT 1
                );

                CREATE TABLE IF NOT EXISTS sav_reclamation_lignes (
                    id_ligne INTEGER PRIMARY KEY AUTOINCREMENT,
                    id_reclamation INTEGER NOT NULL REFERENCES sav_reclamations(id_reclamation),
                    type_ligne TEXT NOT NULL,
                    code_article_erp TEXT,
                    id_article_ext INTEGER REFERENCES sav_articles_externes(id_article_ext),
                    designation TEXT NOT NULL,
                    famille TEXT DEFAULT '',
                    fournisseur TEXT DEFAULT '',
                    numero_serie TEXT,
                    quantite TEXT NOT NULL DEFAULT '1.000',
                    date_livraison_origine TEXT,
                    date_fin_garantie TEXT,
                    est_partie_libre INTEGER NOT NULL DEFAULT 0,
                    libelle_partie TEXT,
                    description_partie TEXT,
                    id_cause_panne INTEGER REFERENCES sav_ref_causes_panne(id_cause_panne),
                    description_panne TEXT DEFAULT '',
                    diagnostic_technique TEXT,
                    type_garantie_calcule TEXT NOT NULL,
                    type_garantie_retenu TEXT NOT NULL,
                    derogation INTEGER NOT NULL DEFAULT 0,
                    motif_derogation TEXT,
                    derogation_validee_par TEXT,
                    date_derogation TEXT,
                    CHECK (
                        type_ligne != 'ARTICLE_EXTERNE'
                        OR type_garantie_retenu = 'EXTERNE_PAYANT'
                    ),
                    CHECK (
                        est_partie_libre = 0
                        OR (libelle_partie IS NOT NULL AND length(trim(libelle_partie)) > 0)
                    ),
                    CHECK (
                        derogation = 0
                        OR (
                            motif_derogation IS NOT NULL AND length(trim(motif_derogation)) > 0
                            AND derogation_validee_par IS NOT NULL AND length(trim(derogation_validee_par)) > 0
                        )
                    )
                );

                CREATE TABLE IF NOT EXISTS sav_rendez_vous (
                    id_rdv INTEGER PRIMARY KEY AUTOINCREMENT,
                    id_reclamation INTEGER NOT NULL REFERENCES sav_reclamations(id_reclamation),
                    type_rdv TEXT NOT NULL,
                    date_debut TEXT NOT NULL,
                    date_fin TEXT,
                    date_passage_reelle TEXT,
                    id_agent INTEGER REFERENCES sav_agents(id_agent),
                    adresse TEXT DEFAULT '',
                    statut_rdv TEXT NOT NULL DEFAULT 'PLANIFIE',
                    constats_rapides TEXT DEFAULT '[]',
                    compte_rendu TEXT,
                    compte_rendu_transcription_brute TEXT,
                    chemin_audio_cr TEXT,
                    signature_client_chemin TEXT,
                    canal_saisie TEXT NOT NULL DEFAULT 'DESKTOP'
                );

                CREATE TABLE IF NOT EXISTS sav_documents (
                    id_document INTEGER PRIMARY KEY AUTOINCREMENT,
                    id_reclamation INTEGER NOT NULL REFERENCES sav_reclamations(id_reclamation),
                    id_site INTEGER NOT NULL DEFAULT 1,
                    type_document TEXT NOT NULL,
                    numero_document TEXT NOT NULL UNIQUE,
                    version INTEGER NOT NULL DEFAULT 1,
                    id_document_remplace INTEGER REFERENCES sav_documents(id_document),
                    date_emission TEXT NOT NULL,
                    date_validite TEXT,
                    date_retour_previsionnelle TEXT,
                    droit_timbre TEXT NOT NULL DEFAULT '0.000',
                    montant_ht TEXT NOT NULL DEFAULT '0.000',
                    montant_fodec TEXT NOT NULL DEFAULT '0.000',
                    montant_tva TEXT NOT NULL DEFAULT '0.000',
                    montant_ttc TEXT NOT NULL DEFAULT '0.000',
                    statut_document TEXT NOT NULL DEFAULT 'EMIS',
                    statut_reglement TEXT NOT NULL DEFAULT 'SANS_OBJET',
                    motif_annulation TEXT,
                    chemin_pdf TEXT,
                    signature_client_chemin TEXT,
                    chauffeur TEXT,
                    camion TEXT,
                    canal_emission TEXT NOT NULL DEFAULT 'DESKTOP',
                    row_version INTEGER NOT NULL DEFAULT 1,
                    cycle_reouverture INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS sav_lignes_chiffrage (
                    id_ligne_chiffrage INTEGER PRIMARY KEY AUTOINCREMENT,
                    id_document INTEGER NOT NULL REFERENCES sav_documents(id_document),
                    type_prestation TEXT NOT NULL,
                    designation_prestation TEXT NOT NULL,
                    code_piece_erp TEXT,
                    quantite TEXT NOT NULL DEFAULT '1.000',
                    prix_unitaire_ht TEXT NOT NULL DEFAULT '0.000',
                    remise_pct TEXT NOT NULL DEFAULT '0.00',
                    taux_fodec TEXT NOT NULL DEFAULT '0.00',
                    taux_tva TEXT NOT NULL DEFAULT '19.00',
                    cout_revient TEXT
                );

                CREATE TABLE IF NOT EXISTS sav_reglements (
                    id_reglement INTEGER PRIMARY KEY AUTOINCREMENT,
                    id_document INTEGER NOT NULL REFERENCES sav_documents(id_document),
                    date_reglement TEXT NOT NULL,
                    montant TEXT NOT NULL,
                    mode_reglement TEXT NOT NULL,
                    reference TEXT,
                    encaisse_par TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS sav_pieces_jointes (
                    id_piece_jointe INTEGER PRIMARY KEY AUTOINCREMENT,
                    id_reclamation INTEGER NOT NULL REFERENCES sav_reclamations(id_reclamation),
                    id_ligne INTEGER REFERENCES sav_reclamation_lignes(id_ligne),
                    type TEXT NOT NULL,
                    chemin_fichier TEXT NOT NULL,
                    nom_original TEXT NOT NULL,
                    date_ajout TEXT NOT NULL,
                    ajoute_par TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS sav_pieces_consommees (
                    id_consommation INTEGER PRIMARY KEY AUTOINCREMENT,
                    id_reclamation INTEGER NOT NULL REFERENCES sav_reclamations(id_reclamation),
                    id_ligne INTEGER NOT NULL REFERENCES sav_reclamation_lignes(id_ligne),
                    code_piece_erp TEXT,
                    designation TEXT NOT NULL,
                    quantite TEXT NOT NULL,
                    cout_unitaire TEXT NOT NULL,
                    id_agent INTEGER NOT NULL REFERENCES sav_agents(id_agent),
                    date_sortie TEXT NOT NULL,
                    reporte_dans_erp INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS sav_historique_statuts (
                    id_log INTEGER PRIMARY KEY AUTOINCREMENT,
                    id_reclamation INTEGER NOT NULL REFERENCES sav_reclamations(id_reclamation),
                    id_ligne INTEGER REFERENCES sav_reclamation_lignes(id_ligne),
                    ancien_statut TEXT,
                    nouveau_statut TEXT NOT NULL,
                    date_changement TEXT NOT NULL,
                    utilisateur_action TEXT NOT NULL,
                    commentaire_technique TEXT
                );
                """
            )
            # Migration douce pour les bases existantes sans colonne `cin` ou `chauffeur`/`camion`
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(sav_clients)").fetchall()}
            if "cin" not in cols:
                conn.execute("ALTER TABLE sav_clients ADD COLUMN cin TEXT")
            doc_cols = {r["name"] for r in conn.execute("PRAGMA table_info(sav_documents)").fetchall()}
            if "cycle_reouverture" not in doc_cols:
                conn.execute("ALTER TABLE sav_documents ADD COLUMN cycle_reouverture INTEGER NOT NULL DEFAULT 0")
            # Fusion OUVERT -> PRISE_EN_CHARGE (migration idempotente des dossiers existants)
            conn.execute("UPDATE sav_reclamations SET statut_global = 'PRISE_EN_CHARGE' WHERE statut_global = 'OUVERT'")
            if "chauffeur" not in doc_cols:
                conn.execute("ALTER TABLE sav_documents ADD COLUMN chauffeur TEXT")
            if "camion" not in doc_cols:
                conn.execute("ALTER TABLE sav_documents ADD COLUMN camion TEXT")
            if "montant_fodec" not in doc_cols:
                conn.execute("ALTER TABLE sav_documents ADD COLUMN montant_fodec TEXT NOT NULL DEFAULT '0.000'")
            ch_cols = {r["name"] for r in conn.execute("PRAGMA table_info(sav_lignes_chiffrage)").fetchall()}
            if "taux_fodec" not in ch_cols:
                conn.execute("ALTER TABLE sav_lignes_chiffrage ADD COLUMN taux_fodec TEXT NOT NULL DEFAULT '0.00'")
            ag_cols = {r["name"] for r in conn.execute("PRAGMA table_info(sav_agents)").fetchall()}
            if "profil_technicien" not in ag_cols:
                conn.execute("ALTER TABLE sav_agents ADD COLUMN profil_technicien TEXT NOT NULL DEFAULT 'POLYVALENT'")
            rec_cols = {r["name"] for r in conn.execute("PRAGMA table_info(sav_reclamations)").fetchall()}
            if "id_agent_atelier" not in rec_cols:
                conn.execute("ALTER TABLE sav_reclamations ADD COLUMN id_agent_atelier INTEGER REFERENCES sav_agents(id_agent)")
            if "remarques_client" not in rec_cols:
                conn.execute("ALTER TABLE sav_reclamations ADD COLUMN remarques_client TEXT DEFAULT ''")
            if "date_visite_predictive" not in rec_cols:
                conn.execute("ALTER TABLE sav_reclamations ADD COLUMN date_visite_predictive TEXT")
            usr_cols = {r["name"] for r in conn.execute("PRAGMA table_info(sav_utilisateurs)").fetchall()}
            if "permissions_json" not in usr_cols:
                conn.execute("ALTER TABLE sav_utilisateurs ADD COLUMN permissions_json TEXT")
            if "doit_changer_mdp" not in usr_cols:
                conn.execute("ALTER TABLE sav_utilisateurs ADD COLUMN doit_changer_mdp INTEGER NOT NULL DEFAULT 0")
            rdv_cols = {r["name"] for r in conn.execute("PRAGMA table_info(sav_rendez_vous)").fetchall()}
            if "date_passage_reelle" not in rdv_cols:
                conn.execute("ALTER TABLE sav_rendez_vous ADD COLUMN date_passage_reelle TEXT")
            if "chauffeur" not in rdv_cols:
                conn.execute("ALTER TABLE sav_rendez_vous ADD COLUMN chauffeur TEXT")
            if "camion" not in rdv_cols:
                conn.execute("ALTER TABLE sav_rendez_vous ADD COLUMN camion TEXT")
            chf_cols = {r["name"] for r in conn.execute("PRAGMA table_info(sav_chauffeurs)").fetchall()}
            if "id_camion_defaut" not in chf_cols:
                conn.execute("ALTER TABLE sav_chauffeurs ADD COLUMN id_camion_defaut INTEGER REFERENCES sav_camions(id_camion)")
            conn.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS ux_sav_chauffeurs_camion_defaut
                    ON sav_chauffeurs(id_camion_defaut)
                    WHERE actif = 1 AND id_camion_defaut IS NOT NULL
                """
            )

            # Index SQLite sur les colonnes fréquemment filtrées / jointes
            conn.executescript(
                """
                CREATE INDEX IF NOT EXISTS ix_sav_reclamations_statut_date
                    ON sav_reclamations(statut_global, date_creation DESC);
                CREATE INDEX IF NOT EXISTS ix_sav_reclamations_agent_dom
                    ON sav_reclamations(id_agent_affecte);
                CREATE INDEX IF NOT EXISTS ix_sav_reclamations_agent_at
                    ON sav_reclamations(id_agent_atelier);
                CREATE INDEX IF NOT EXISTS ix_sav_reclamations_bc
                    ON sav_reclamations(numero_bc_erp);
                CREATE INDEX IF NOT EXISTS ix_sav_reclamations_client
                    ON sav_reclamations(id_client_sav);
                CREATE INDEX IF NOT EXISTS ix_sav_lignes_reclamation
                    ON sav_reclamation_lignes(id_reclamation);
                CREATE INDEX IF NOT EXISTS ix_sav_documents_rec_type_cycle
                    ON sav_documents(id_reclamation, type_document, cycle_reouverture);
                CREATE INDEX IF NOT EXISTS ix_sav_rdv_agent_statut_debut
                    ON sav_rendez_vous(id_agent, statut_rdv, date_debut);
                CREATE INDEX IF NOT EXISTS ix_sav_rdv_rec_type
                    ON sav_rendez_vous(id_reclamation, type_rdv);
                CREATE INDEX IF NOT EXISTS ix_sav_pj_reclamation
                    ON sav_pieces_jointes(id_reclamation);
                CREATE INDEX IF NOT EXISTS ix_sav_hist_reclamation
                    ON sav_historique_statuts(id_reclamation);
                """
            )

    def _seed_reference_data(self) -> None:
        with self._connection() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO sav_sites (id_site, code_site, libelle, adresse) VALUES (1, 'PRINCIPAL', 'Site Principal / Usine', 'Tunis')"
            )
            for st in StatutDossier:
                conn.execute(
                    "INSERT OR IGNORE INTO sav_ref_statuts (code_statut, libelle, est_final) VALUES (?, ?, ?)",
                    (st.value, st.value.replace("_", " ").title(), 1 if st in STATUTS_FINAUX else 0),
                )
            for src, targets in TRANSITIONS_AUTORISEES.items():
                for dst in targets:
                    conn.execute(
                        "INSERT OR IGNORE INTO sav_ref_transitions (statut_source, statut_cible) VALUES (?, ?)",
                        (src.value, dst.value),
                    )
            for lib, ordre in DEFAULT_CONSTATS_RAPIDES:
                conn.execute(
                    "INSERT OR IGNORE INTO sav_ref_constats_rapides (libelle, ordre, actif) VALUES (?, ?, 1)",
                    (lib, ordre),
                )
            for lib, couvert in DEFAULT_CAUSES_PANNE:
                conn.execute(
                    "INSERT OR IGNORE INTO sav_ref_causes_panne (libelle, couvert_garantie, actif) VALUES (?, ?, 1)",
                    (lib, couvert),
                )
            defaults_params = [
                ("tva_taux_defaut", "19.00", "Taux TVA par défaut (%)"),
                ("tva_taux_disponibles", "7.00,13.00,19.00", "Taux TVA tunisiens autorisés"),
                ("droit_timbre_tnd", "1.000", "Droit de timbre fiscal en TND"),
                ("duree_garantie_defaut_mois", "12", "Durée de garantie par défaut (mois)"),
                ("alerte_seuil_br_jours", "2", "Seuil alerte Bon de Retour non effectué (jours)"),
                ("alerte_seuil_reparation_jours", "7", "Seuil alerte retard de réparation atelier (jours)"),
                ("alerte_seuil_livraison_jours", "3", "Seuil alerte retard de livraison client (jours)"),
                ("alerte_active_br", "1", "Activer alerte BR non effectué (1/0)"),
                ("alerte_active_reparation", "1", "Activer alerte retard réparation (1/0)"),
                ("alerte_active_livraison", "1", "Activer alerte retard livraison (1/0)"),
                ("alerte_active_visite", "1", "Activer alerte visite à domicile dépassée (1/0)"),
                ("alerte_active_devis", "1", "Activer alerte devis en attente / expiré (1/0)"),
                ("alerte_seuil_devis_jours", "5", "Seuil alerte devis sans réponse client (jours)"),
                ("alerte_intervalle_min", "5", "Intervalle de vérification des alertes (minutes)"),
            ]
            for cle, val, desc in defaults_params:
                conn.execute(
                    "INSERT OR IGNORE INTO sav_parametres (cle, valeur, description) VALUES (?, ?, ?)",
                    (cle, val, desc),
                )

    def _resoudre_chemin_media_existant(self, raw_path: Optional[str], subdirs: Tuple[str, ...]) -> Optional[str]:
        """Convertit un chemin média relatif ou déplacé en chemin absolu uniquement si le fichier existe sur disque."""
        raw = (raw_path or "").strip()
        if not raw:
            return None
        p_direct = Path(raw)
        if p_direct.is_absolute():
            try:
                if p_direct.is_file():
                    return str(p_direct.resolve())
            except OSError:
                pass
        norm = Path(raw.replace("\\", "/"))
        m = self.media_dir.resolve()
        candidates: List[Path] = [
            p_direct,
            norm,
            m / norm,
            m.parent / norm,
        ]
        for sub in subdirs:
            candidates.append(m / sub / norm.name)
        candidates.append(m / norm.name)
        for cand in candidates:
            try:
                if cand.is_file():
                    return str(cand.resolve())
            except OSError:
                continue
        return None

    def _normaliser_chemins_medias(self) -> int:
        """
        Passe de maintenance au démarrage : normalise en chemins absolus les chemins relatifs
        (ex: `media\\signatures\\...`) enregistrés dans `sav_pieces_jointes`, `sav_documents` et `sav_rendez_vous`.
        Ne modifie une ligne que si le fichier résolu existe réellement sur disque.
        """
        targets = [
            ("sav_pieces_jointes", "id_piece_jointe", "chemin_fichier", ("photos", "signatures", "audio")),
            ("sav_documents", "id_document", "chemin_pdf", ("pdfs",)),
            ("sav_documents", "id_document", "signature_client_chemin", ("signatures",)),
            ("sav_rendez_vous", "id_rdv", "chemin_audio_cr", ("audio",)),
            ("sav_rendez_vous", "id_rdv", "signature_client_chemin", ("signatures",)),
        ]
        updated = 0
        with self._connection() as conn:
            for table, id_col, path_col, subdirs in targets:
                rows = conn.execute(
                    f"SELECT {id_col}, {path_col} FROM {table} WHERE {path_col} IS NOT NULL AND trim({path_col}) != ''"
                ).fetchall()
                for r in rows:
                    cur_val = str(r[path_col])
                    resolved = self._resoudre_chemin_media_existant(cur_val, subdirs)
                    if resolved and resolved != cur_val:
                        conn.execute(
                            f"UPDATE {table} SET {path_col} = ? WHERE {id_col} = ?",
                            (resolved, int(r[id_col])),
                        )
                        updated += 1
        return updated

    # -------------------------------------------------------------------------
    # SÉQUENCES ATOMIQUES (RG-33)
    # -------------------------------------------------------------------------

    def _next_sequence_in_tx(
        self,
        conn: sqlite3.Connection,
        prefix: str,
        id_site: int = 1,
        annee: Optional[int] = None,
    ) -> str:
        year = annee or datetime.now().year
        conn.execute(
            "INSERT OR IGNORE INTO sav_sequences (type_document, annee, id_site, dernier_numero) VALUES (?, ?, ?, 0)",
            (prefix, year, id_site),
        )
        conn.execute(
            "UPDATE sav_sequences SET dernier_numero = dernier_numero + 1 WHERE type_document = ? AND annee = ? AND id_site = ?",
            (prefix, year, id_site),
        )
        row = conn.execute(
            "SELECT dernier_numero FROM sav_sequences WHERE type_document = ? AND annee = ? AND id_site = ?",
            (prefix, year, id_site),
        ).fetchone()
        num = int(row["dernier_numero"])
        return f"{prefix}-{year}-{num:04d}"

    def prochain_numero(self, prefix: str, id_site: int = 1, annee: Optional[int] = None) -> str:
        """Génère un numéro séquentiel atomique (SAV-, BE-, BR-, DEV-SAV-, BL-SAV-) (RG-33)."""
        with self._connection() as conn:
            return self._next_sequence_in_tx(conn, prefix, id_site=id_site, annee=annee)

    # -------------------------------------------------------------------------
    # UTILISATEURS, AGENTS & RÉFÉRENTIELS
    # -------------------------------------------------------------------------

    def creer_agent(self, agent: SAVAgent) -> SAVAgent:
        profil = (agent.profil_technicien or "POLYVALENT").strip().upper()
        if profil not in ("DOMICILE", "USINE", "POLYVALENT"):
            profil = "POLYVALENT"
        agent.profil_technicien = profil
        with self._connection() as conn:
            cur = conn.execute(
                """
                INSERT INTO sav_agents (nom_complet, specialite, type_agent, profil_technicien, id_site, actif)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (agent.nom_complet, agent.specialite, agent.type_agent.value, profil, agent.id_site or 1, int(agent.actif)),
            )
            agent.id_agent = _last_id(cur)
        return agent

    def modifier_agent(
        self,
        id_agent: int,
        nom_complet: str,
        specialite: str = "",
        profil_technicien: str = "POLYVALENT",
        actif: bool = True,
    ) -> None:
        nom = nom_complet.strip()
        if not nom:
            raise ValueError("Le nom du technicien est obligatoire.")
        profil = (profil_technicien or "POLYVALENT").strip().upper()
        if profil not in ("DOMICILE", "USINE", "POLYVALENT"):
            profil = "POLYVALENT"
        with self._connection() as conn:
            if profil == "USINE":
                linked = conn.execute(
                    "SELECT login FROM sav_utilisateurs WHERE id_agent = ? ORDER BY login",
                    (id_agent,),
                ).fetchall()
                if linked:
                    logins = ", ".join(str(r["login"]) for r in linked)
                    raise ValueError(
                        f"Impossible de passer ce technicien en profil USINE uniquement : "
                        f"il est lié au(x) compte(s) utilisateur ({logins}). "
                        "Choisissez DOMICILE ou POLYVALENT (Domicile/Usine), ou déliez d'abord le compte."
                    )
            conn.execute(
                """
                UPDATE sav_agents
                SET nom_complet = ?, specialite = ?, profil_technicien = ?, actif = ?
                WHERE id_agent = ?
                """,
                (nom, specialite.strip(), profil, int(actif), id_agent),
            )

    def lister_agents(
        self,
        actifs_seulement: bool = True,
        profil: Optional[str] = None,
    ) -> List[SAVAgent]:
        ckey = f"agents:{int(actifs_seulement)}:{(profil or '').strip().upper()}"
        cached = self._cache_get(ckey)
        if cached is not None:
            return list(cached)
        conds: List[str] = []
        params: List[Any] = []
        if actifs_seulement:
            conds.append("actif = 1")
        if profil and profil.strip().upper() in ("DOMICILE", "USINE"):
            conds.append("profil_technicien IN (?, 'POLYVALENT')")
            params.append(profil.strip().upper())
        where = (" WHERE " + " AND ".join(conds)) if conds else ""
        sql = f"SELECT * FROM sav_agents{where} ORDER BY nom_complet"
        with self._connection() as conn:
            rows = conn.execute(sql, params).fetchall()
        res = [
            SAVAgent(
                id_agent=r["id_agent"],
                nom_complet=r["nom_complet"],
                specialite=r["specialite"],
                type_agent=TypeAgent(r["type_agent"]),
                profil_technicien=r["profil_technicien"] if "profil_technicien" in r.keys() and r["profil_technicien"] else "POLYVALENT",
                id_site=r["id_site"],
                actif=bool(r["actif"]),
            )
            for r in rows
        ]
        self._cache_set(ckey, res)
        return list(res)

    def _verifier_unicite_camion_defaut_in_tx(
        self,
        conn: Any,
        id_camion_defaut: Optional[int],
        *,
        exclude_id_chauffeur: Optional[int] = None,
    ) -> None:
        """Vérifie qu'aucun autre chauffeur actif ne possède déjà ce camion par défaut."""
        if id_camion_defaut is None:
            return
        if exclude_id_chauffeur is not None:
            row = conn.execute(
                "SELECT nom_complet FROM sav_chauffeurs WHERE actif = 1 AND id_camion_defaut = ? AND id_chauffeur != ?",
                (id_camion_defaut, exclude_id_chauffeur),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT nom_complet FROM sav_chauffeurs WHERE actif = 1 AND id_camion_defaut = ?",
                (id_camion_defaut,),
            ).fetchone()
        if row is not None:
            raise ValueError(
                f"Ce camion est déjà attribué par défaut au chauffeur « {row['nom_complet']} ». "
                "Deux chauffeurs ne peuvent pas avoir le même camion par défaut."
            )

    def lister_chauffeurs(self, actifs_seulement: bool = True) -> List[Dict[str, Any]]:
        ckey = f"chauffeurs:{int(actifs_seulement)}"
        cached = self._cache_get(ckey)
        if cached is not None:
            return [dict(r) for r in cached]
        sql = (
            "SELECT ch.*, cm.matricule AS camion_matricule, cm.libelle AS camion_libelle "
            "FROM sav_chauffeurs ch "
            "LEFT JOIN sav_camions cm ON cm.id_camion = ch.id_camion_defaut AND cm.actif = 1 "
            + ("WHERE ch.actif = 1 " if actifs_seulement else "")
            + "ORDER BY ch.nom_complet"
        )
        with self._connection() as conn:
            rows = [dict(r) for r in conn.execute(sql).fetchall()]
        for r in rows:
            mat = str(r.get("camion_matricule") or "").strip()
            lib = str(r.get("camion_libelle") or "").strip()
            r["camion_label"] = f"{mat} ({lib})" if (mat and lib) else mat
        self._cache_set(ckey, rows)
        return [dict(r) for r in rows]

    def get_camion_defaut_chauffeur(self, nom_chauffeur: str) -> Optional[str]:
        """Retourne le libellé formaté (`MATRICULE (Libellé)`) du camion par défaut d'un chauffeur, ou None."""
        nom = (nom_chauffeur or "").strip()
        if not nom:
            return None
        if self.is_turso:
            cible = nom.lower()
            for ch in self.lister_chauffeurs(actifs_seulement=True):
                if str(ch.get("nom_complet") or "").strip().lower() == cible:
                    lbl = str(ch.get("camion_label") or "").strip()
                    return lbl or None
            return None
        with self._connection() as conn:
            row = conn.execute(
                """
                SELECT cm.matricule, cm.libelle
                FROM sav_chauffeurs ch
                JOIN sav_camions cm ON cm.id_camion = ch.id_camion_defaut AND cm.actif = 1
                WHERE ch.actif = 1 AND LOWER(TRIM(ch.nom_complet)) = LOWER(?)
                """,
                (nom,),
            ).fetchone()
        if row is None:
            return None
        mat = str(row["matricule"] or "").strip()
        lib = str(row["libelle"] or "").strip()
        return f"{mat} ({lib})" if (mat and lib) else (mat or None)

    def ajouter_chauffeur(
        self,
        nom_complet: str,
        telephone: str = "",
        id_camion_defaut: Optional[int] = None,
    ) -> int:
        nom = nom_complet.strip()
        if not nom:
            raise ValueError("Le nom du chauffeur est obligatoire.")
        with self._connection() as conn:
            self._verifier_unicite_camion_defaut_in_tx(conn, id_camion_defaut)
            cur = conn.execute(
                "INSERT INTO sav_chauffeurs (nom_complet, telephone, id_camion_defaut, actif) VALUES (?, ?, ?, 1)",
                (nom, telephone.strip(), id_camion_defaut),
            )
            return _last_id(cur)

    def supprimer_chauffeur(self, id_chauffeur: int) -> None:
        with self._connection() as conn:
            conn.execute(
                "UPDATE sav_chauffeurs SET actif = 0, id_camion_defaut = NULL WHERE id_chauffeur = ?",
                (id_chauffeur,),
            )

    def modifier_chauffeur(
        self,
        id_chauffeur: int,
        nom_complet: str,
        telephone: str = "",
        id_camion_defaut: Optional[int] = None,
    ) -> None:
        nom = nom_complet.strip()
        if not nom:
            raise ValueError("Le nom du chauffeur est obligatoire.")
        with self._connection() as conn:
            self._verifier_unicite_camion_defaut_in_tx(
                conn, id_camion_defaut, exclude_id_chauffeur=id_chauffeur
            )
            conn.execute(
                "UPDATE sav_chauffeurs SET nom_complet = ?, telephone = ?, id_camion_defaut = ? WHERE id_chauffeur = ?",
                (nom, telephone.strip(), id_camion_defaut, id_chauffeur),
            )

    def lister_fournisseurs_connus(self) -> List[str]:
        """Retourne la liste triée des fournisseurs déjà saisis (pour auto-complétion UI)."""
        cached = self._cache_get("fournisseurs")
        if cached is not None:
            return list(cached)
        with self._connection() as conn:
            rows = conn.execute(
                """
                SELECT DISTINCT TRIM(fournisseur) AS f FROM sav_reclamation_lignes
                WHERE fournisseur IS NOT NULL AND TRIM(fournisseur) != ''
                UNION
                SELECT DISTINCT TRIM(marque_fournisseur) AS f FROM sav_articles_externes
                WHERE marque_fournisseur IS NOT NULL AND TRIM(marque_fournisseur) != ''
                ORDER BY f COLLATE NOCASE
                """
            ).fetchall()
        res = [str(r["f"]) for r in rows if r["f"]]
        self._cache_set("fournisseurs", res)
        return list(res)

    def lister_camions(self, actifs_seulement: bool = True) -> List[Dict[str, Any]]:
        ckey = f"camions:{int(actifs_seulement)}"
        cached = self._cache_get(ckey)
        if cached is not None:
            return [dict(r) for r in cached]
        sql = "SELECT * FROM sav_camions" + (" WHERE actif = 1" if actifs_seulement else "") + " ORDER BY matricule"
        with self._connection() as conn:
            rows = [dict(r) for r in conn.execute(sql).fetchall()]
        self._cache_set(ckey, rows)
        return [dict(r) for r in rows]

    def ajouter_camion(self, matricule: str, libelle: str = "") -> int:
        mat = matricule.strip().upper()
        if not mat:
            raise ValueError("Le matricule du camion est obligatoire.")
        with self._connection() as conn:
            cur = conn.execute(
                "INSERT INTO sav_camions (matricule, libelle, actif) VALUES (?, ?, 1)",
                (mat, libelle.strip()),
            )
            return _last_id(cur)

    def supprimer_camion(self, id_camion: int) -> None:
        with self._connection() as conn:
            conn.execute("UPDATE sav_chauffeurs SET id_camion_defaut = NULL WHERE id_camion_defaut = ?", (id_camion,))
            conn.execute("UPDATE sav_camions SET actif = 0 WHERE id_camion = ?", (id_camion,))

    def modifier_camion(self, id_camion: int, matricule: str, libelle: str = "") -> None:
        mat = matricule.strip().upper()
        if not mat:
            raise ValueError("Le matricule du camion est obligatoire.")
        with self._connection() as conn:
            conn.execute(
                "UPDATE sav_camions SET matricule = ?, libelle = ? WHERE id_camion = ?",
                (mat, libelle.strip(), id_camion),
            )

    def compter_utilisateurs(self) -> int:
        """Retourne le nombre total de comptes applicatifs présents en base."""
        with self._connection() as conn:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM sav_utilisateurs").fetchone()
        return int(row["cnt"]) if row else 0

    def utilisateur_doit_changer_mdp(self, id_utilisateur: Optional[int]) -> bool:
        """Indique si l'utilisateur doit changer son mot de passe avant d'accéder à l'application."""
        if id_utilisateur is None:
            return False
        with self._connection() as conn:
            row = conn.execute(
                "SELECT doit_changer_mdp FROM sav_utilisateurs WHERE id_utilisateur = ?",
                (id_utilisateur,),
            ).fetchone()
        return bool(row and int(row["doit_changer_mdp"]))

    def _verifier_agent_utilisateur_in_tx(
        self,
        conn: sqlite3.Connection,
        id_agent: Optional[int],
    ) -> None:
        """Vérifie qu'un technicien lié à un compte utilisateur est bien DOMICILE ou POLYVALENT (Domicile/Usine)."""
        if id_agent is None:
            return
        row = conn.execute(
            "SELECT nom_complet, profil_technicien FROM sav_agents WHERE id_agent = ?",
            (id_agent,),
        ).fetchone()
        if row is None:
            raise ValueError(f"Technicien lié introuvable (id_agent={id_agent}).")
        profil = str(row["profil_technicien"] or "POLYVALENT").strip().upper()
        if profil == "USINE":
            raise ValueError(
                f"Le technicien « {row['nom_complet']} » a un profil USINE uniquement : "
                "dans Utilisateurs, le technicien lié doit être de profil DOMICILE ou Domicile/Usine (POLYVALENT)."
            )

    def creer_utilisateur(
        self,
        utilisateur: SAVUtilisateur,
        mot_de_passe_clair: str,
        *,
        doit_changer_mdp: bool = False,
    ) -> SAVUtilisateur:
        pwd_hash = hash_password(mot_de_passe_clair)
        perms_json = (
            json.dumps(utilisateur.permissions, ensure_ascii=False)
            if utilisateur.permissions is not None
            else None
        )
        with self._connection() as conn:
            self._verifier_agent_utilisateur_in_tx(conn, utilisateur.id_agent)
            cur = conn.execute(
                """
                INSERT INTO sav_utilisateurs (
                    login, mot_de_passe_hash, nom_complet, role, id_agent, id_site, actif,
                    permissions_json, doit_changer_mdp, date_creation
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    utilisateur.login,
                    pwd_hash,
                    utilisateur.nom_complet,
                    utilisateur.role.value,
                    utilisateur.id_agent,
                    utilisateur.id_site or 1,
                    int(utilisateur.actif),
                    perms_json,
                    int(doit_changer_mdp),
                    _dt_to_str(utilisateur.date_creation),
                ),
            )
            utilisateur.id_utilisateur = _last_id(cur)
            utilisateur.mot_de_passe_hash = pwd_hash
        return utilisateur

    @staticmethod
    def _row_to_utilisateur(row: sqlite3.Row) -> SAVUtilisateur:
        perms: Optional[List[str]] = None
        if "permissions_json" in row.keys() and row["permissions_json"]:
            try:
                perms = list(json.loads(row["permissions_json"]))
            except (ValueError, TypeError):
                perms = None
        return SAVUtilisateur(
            id_utilisateur=row["id_utilisateur"],
            login=row["login"],
            nom_complet=row["nom_complet"],
            role=RoleUtilisateur(row["role"]),
            mot_de_passe_hash=row["mot_de_passe_hash"],
            id_agent=row["id_agent"],
            id_site=row["id_site"],
            actif=bool(row["actif"]),
            permissions=perms,
            date_creation=_parse_dt(row["date_creation"]) or datetime.now(),
        )

    def get_utilisateur(
        self,
        id_utilisateur: Optional[int] = None,
        login: Optional[str] = None,
    ) -> Optional[SAVUtilisateur]:
        """Relit un compte utilisateur depuis la base (vérification statut actif, rôle, id_agent en temps réel)."""
        with self._connection() as conn:
            if id_utilisateur is not None:
                row = conn.execute(
                    "SELECT * FROM sav_utilisateurs WHERE id_utilisateur = ?",
                    (id_utilisateur,),
                ).fetchone()
            elif login and login.strip():
                row = conn.execute(
                    "SELECT * FROM sav_utilisateurs WHERE login = ?",
                    (login.strip().lower(),),
                ).fetchone()
            else:
                return None
        return self._row_to_utilisateur(row) if row else None

    def authentifier_utilisateur(self, login: str, mot_de_passe_clair: str) -> Optional[SAVUtilisateur]:
        with self._connection() as conn:
            row = conn.execute(
                "SELECT * FROM sav_utilisateurs WHERE login = ? AND actif = 1",
                (login.strip().lower(),),
            ).fetchone()
        if not row or not verify_password(mot_de_passe_clair, row["mot_de_passe_hash"]):
            return None
        return self._row_to_utilisateur(row)

    def lister_utilisateurs(self) -> List[Dict[str, Any]]:
        """Liste les comptes applicatifs (sans jamais exposer les hashes de mot de passe)."""
        with self._connection() as conn:
            rows = conn.execute(
                """
                SELECT u.id_utilisateur, u.login, u.nom_complet, u.role, u.id_agent, u.actif,
                       u.permissions_json, a.nom_complet AS nom_agent
                FROM sav_utilisateurs u
                LEFT JOIN sav_agents a ON a.id_agent = u.id_agent
                ORDER BY u.login ASC
                """
            ).fetchall()
        res: List[Dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            pj = item.pop("permissions_json", None)
            if pj:
                try:
                    item["permissions"] = list(json.loads(pj))
                except (ValueError, TypeError):
                    item["permissions"] = None
            else:
                item["permissions"] = None
            res.append(item)
        return res

    def modifier_utilisateur(
        self,
        id_utilisateur: int,
        login: str,
        nom_complet: str,
        role: RoleUtilisateur,
        id_agent: Optional[int] = None,
        nouveau_mdp: Optional[str] = None,
        permissions: Optional[List[str]] = None,
    ) -> None:
        """Modifie les informations d'un compte utilisateur (login, nom, rôle, technicien, droits, mdp)."""
        clean_login = login.strip().lower()
        clean_nom = nom_complet.strip()
        if not clean_login:
            raise ValueError("L'identifiant utilisateur est obligatoire.")
        if not clean_nom:
            raise ValueError("Le nom complet de l'utilisateur est obligatoire.")
        perms_json = json.dumps(permissions, ensure_ascii=False) if permissions is not None else None
        with self._connection() as conn:
            self._verifier_agent_utilisateur_in_tx(conn, id_agent)
            conn.execute(
                """
                UPDATE sav_utilisateurs
                SET login = ?, nom_complet = ?, role = ?, id_agent = ?, permissions_json = ?
                WHERE id_utilisateur = ?
                """,
                (clean_login, clean_nom, role.value, id_agent, perms_json, id_utilisateur),
            )
            if nouveau_mdp and nouveau_mdp.strip():
                pwd_hash = hash_password(nouveau_mdp)
                conn.execute(
                    "UPDATE sav_utilisateurs SET mot_de_passe_hash = ?, doit_changer_mdp = 0 WHERE id_utilisateur = ?",
                    (pwd_hash, id_utilisateur),
                )

    def changer_mot_de_passe_utilisateur(
        self,
        id_utilisateur: int,
        nouveau_mdp: str,
        *,
        doit_changer_mdp: bool = False,
    ) -> None:
        pwd_hash = hash_password(nouveau_mdp)
        with self._connection() as conn:
            conn.execute(
                "UPDATE sav_utilisateurs SET mot_de_passe_hash = ?, doit_changer_mdp = ? WHERE id_utilisateur = ?",
                (pwd_hash, int(doit_changer_mdp), id_utilisateur),
            )

    def set_utilisateur_actif(self, id_utilisateur: int, actif: bool) -> None:
        with self._connection() as conn:
            conn.execute(
                "UPDATE sav_utilisateurs SET actif = ? WHERE id_utilisateur = ?",
                (int(actif), id_utilisateur),
            )

    def get_backup_dir(self) -> str:
        """Retourne le dossier de sauvegarde configuré (local ou disque externe / NAS)."""
        with self._connection() as conn:
            row = conn.execute("SELECT valeur FROM sav_parametres WHERE cle = 'backup_dir'").fetchone()
        val = str(row["valeur"]).strip() if row and row["valeur"] else ""
        return val or "data/backups"

    def get_or_create_db_sync_token(self) -> str:
        """Retourne (ou génère une fois) la clé d'accès Hrana v2 pour les postes clients distants."""
        import secrets

        with self._connection() as conn:
            row = conn.execute("SELECT valeur FROM sav_parametres WHERE cle = 'db_sync_token'").fetchone()
            if row and row["valeur"] and str(row["valeur"]).strip():
                return str(row["valeur"]).strip()
            tok = "sav_db_" + secrets.token_urlsafe(32)
            conn.execute(
                """
                INSERT INTO sav_parametres (cle, valeur, description)
                VALUES ('db_sync_token', ?, 'Clé d''accès Hrana v2 HTTPS pour postes SAV distants')
                ON CONFLICT(cle) DO UPDATE SET valeur = excluded.valeur
                """,
                (tok,),
            )
            return tok

    def set_backup_dir(self, backup_dir: str) -> None:
        val = backup_dir.strip() or "data/backups"
        with self._connection() as conn:
            conn.execute(
                """
                INSERT INTO sav_parametres (cle, valeur, description)
                VALUES ('backup_dir', ?, 'Dossier de sauvegarde SQLite (ex: D:\\SAV_Backups)')
                ON CONFLICT(cle) DO UPDATE SET valeur = excluded.valeur
                """,
                (val,),
            )

    def sauvegarder_base_sqlite(
        self,
        backup_dir: Optional[str | Path] = None,
        max_backups: int = 14,
    ) -> Path:
        """
        Effectue une sauvegarde atomique à chaud (compatible WAL) de la base SAV
        dans `backup_dir/sav_YYYY-MM-DD.db` et conserve les `max_backups` plus récentes.
        """
        bdir = Path(backup_dir if backup_dir is not None else self.get_backup_dir())
        bdir.mkdir(parents=True, exist_ok=True)
        dest = bdir / f"sav_{date.today().isoformat()}.db"
        src_conn = sqlite3.connect(self.db_path, timeout=10.0)
        dst_conn = sqlite3.connect(dest)
        try:
            src_conn.backup(dst_conn)
        finally:
            dst_conn.close()
            src_conn.close()

        backups = sorted(bdir.glob("sav_*.db"), key=lambda p: p.name, reverse=True)
        for old in backups[max_backups:]:
            old.unlink(missing_ok=True)
        return dest

    def _resolve_app_root(self, app_root: Optional[str | Path] = None) -> Path:
        if app_root is not None:
            return Path(app_root).resolve()
        db_parent = self.db_path.resolve().parent
        if db_parent.name.lower() == "data":
            return db_parent.parent
        return db_parent

    def sauvegarder_complet_zip(
        self,
        backup_dir: Optional[str | Path] = None,
        *,
        app_root: Optional[str | Path] = None,
        max_backups: int = 14,
        prefix: str = "sav_complet",
    ) -> Path:
        """
        Crée une archive ZIP complète (WAL-safe) contenant :
          - `sav.db` (sauvegarde SQLite à chaud : dossiers + utilisateurs, agents, transport, paramètres & référentiels)
          - `config/erp_config.json` (si présent)
          - `config/data/*.dpapi` et `config/data/*.key` (secrets JWT / ERP locaux, si présents)
          - `manifest.json` (horodatage et inventaire des fichiers sauvegardés)
        """
        import tempfile
        import zipfile

        bdir = Path(backup_dir if backup_dir is not None else self.get_backup_dir())
        bdir.mkdir(parents=True, exist_ok=True)
        root = self._resolve_app_root(app_root)
        data_dir = self.db_path.resolve().parent

        stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
        dest = bdir / f"{prefix}_{stamp}.zip"

        included_files: List[str] = ["sav.db"]
        with tempfile.TemporaryDirectory(prefix="sav_bkp_") as tmp_dir:
            tmp_db = Path(tmp_dir) / "sav.db"
            src_conn = sqlite3.connect(self.db_path, timeout=10.0)
            dst_conn = sqlite3.connect(tmp_db)
            try:
                src_conn.backup(dst_conn)
            finally:
                dst_conn.close()
                src_conn.close()

            with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.write(tmp_db, arcname="sav.db")

                for cfg_name in ("erp_config.json", "db_config.json"):
                    cfg_file = root / cfg_name
                    if cfg_file.is_file():
                        arc = f"config/{cfg_name}"
                        zf.write(cfg_file, arcname=arc)
                        included_files.append(arc)

                for secret_name in ("jwt_secret.dpapi", "erp_secret.dpapi", "jwt_secret.key"):
                    sec_file = data_dir / secret_name
                    if sec_file.is_file():
                        arc = f"config/data/{secret_name}"
                        zf.write(sec_file, arcname=arc)
                        included_files.append(arc)

                manifest = {
                    "format": "sav_backup_v1",
                    "created_at": datetime.now().isoformat(timespec="seconds"),
                    "db_filename": self.db_path.name,
                    "files": included_files,
                }
                zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))

        if prefix == "sav_complet":
            zips = sorted(bdir.glob("sav_complet_*.zip"), key=lambda p: p.name, reverse=True)
            for old in zips[max_backups:]:
                old.unlink(missing_ok=True)
        return dest

    def restaurer_sauvegarde(
        self,
        source_path: str | Path,
        *,
        app_root: Optional[str | Path] = None,
        create_safety_backup: bool = True,
    ) -> Dict[str, Any]:
        """
        Restaure la base SQLite (à chaud, compatible WAL) et les fichiers de configuration
        depuis une archive `.zip` complète (créée par `sauvegarder_complet_zip`) ou un fichier `.db`.
        Crée automatiquement une sauvegarde de sécurité préalable avant toute écriture.
        """
        import shutil
        import tempfile
        import zipfile

        src = Path(source_path).resolve()
        if not src.is_file():
            raise FileNotFoundError(f"Fichier de sauvegarde introuvable : {src}")

        root = self._resolve_app_root(app_root)
        data_dir = self.db_path.resolve().parent
        restored_configs: List[str] = []

        with tempfile.TemporaryDirectory(prefix="sav_restore_") as tmp_dir:
            tmp_root = Path(tmp_dir)
            tmp_db = tmp_root / "sav.db"
            staged_configs: List[Tuple[Path, Path, str]] = []

            ext = src.suffix.lower()
            if ext == ".zip":
                with zipfile.ZipFile(src, "r") as zf:
                    names = set(zf.namelist())
                    if "sav.db" not in names:
                        raise ValueError("Archive invalide : le fichier 'sav.db' est absent du .zip.")
                    tmp_db.write_bytes(zf.read("sav.db"))

                    for cfg_name in ("erp_config.json", "db_config.json"):
                        arc = f"config/{cfg_name}"
                        if arc in names:
                            st_cfg = tmp_root / cfg_name
                            st_cfg.write_bytes(zf.read(arc))
                            staged_configs.append((st_cfg, root / cfg_name, cfg_name))

                    for secret_name in ("jwt_secret.dpapi", "erp_secret.dpapi", "jwt_secret.key"):
                        arc = f"config/data/{secret_name}"
                        if arc in names:
                            st_sec = tmp_root / secret_name
                            st_sec.write_bytes(zf.read(arc))
                            staged_configs.append((st_sec, data_dir / secret_name, f"data/{secret_name}"))
            elif ext == ".db":
                shutil.copy2(src, tmp_db)
            else:
                raise ValueError(f"Format de sauvegarde non supporté ({ext}). Utilisez un fichier .zip ou .db.")

            # Vérifier l'intégrité SQLite + présence des tables SAV avant d'écraser quoi que ce soit
            check_conn = sqlite3.connect(tmp_db, timeout=10.0)
            try:
                integ = check_conn.execute("PRAGMA integrity_check").fetchone()
                if not integ or str(integ[0]).lower() != "ok":
                    raise ValueError(f"Base corrompue dans la sauvegarde : {integ}")
                tables = {
                    r[0]
                    for r in check_conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                }
                if "sav_reclamations" not in tables or "sav_parametres" not in tables:
                    raise ValueError("Le fichier sélectionné n'est pas une base SAV valide.")
            finally:
                check_conn.close()

            safety_backup: Optional[Path] = None
            if create_safety_backup and self.db_path.is_file():
                safety_backup = self.sauvegarder_complet_zip(
                    backup_dir=data_dir / "backups",
                    app_root=root,
                    prefix="sav_avant_restauration",
                )

            # Restauration SQLite à chaud (WAL-safe) via sqlite3.Connection.backup
            bkp_src = sqlite3.connect(tmp_db, timeout=10.0)
            bkp_dst = sqlite3.connect(self.db_path, timeout=10.0)
            try:
                bkp_src.backup(bkp_dst)
                bkp_dst.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            finally:
                bkp_dst.close()
                bkp_src.close()

            # Restauration des fichiers de configuration externes (erp_config.json, secrets)
            for st_file, target_file, label in staged_configs:
                target_file.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(st_file, target_file)
                restored_configs.append(label)

        # Ré-appliquer les migrations idempotentes si la sauvegarde provient d'une version antérieure
        self._init_schema()

        return {
            "source": str(src),
            "db_restored": True,
            "config_files": restored_configs,
            "safety_backup": str(safety_backup) if safety_backup else None,
        }

    def lister_constats_rapides(self, actifs_seulement: bool = True) -> List[SAVConstatRapide]:
        ckey = f"constats:{int(actifs_seulement)}"
        cached = self._cache_get(ckey)
        if cached is not None:
            return list(cached)
        sql = "SELECT * FROM sav_ref_constats_rapides" + (" WHERE actif = 1" if actifs_seulement else "") + " ORDER BY ordre, libelle"
        with self._connection() as conn:
            rows = conn.execute(sql).fetchall()
        res = [
            SAVConstatRapide(
                id_constat=r["id_constat"],
                libelle=r["libelle"],
                ordre=r["ordre"],
                actif=bool(r["actif"]),
            )
            for r in rows
        ]
        self._cache_set(ckey, res)
        return list(res)

    def get_duree_garantie_defaut_mois(self) -> int:
        """Retourne la durée de garantie par défaut configurable (en mois)."""
        with self._connection() as conn:
            row = conn.execute(
                "SELECT valeur FROM sav_parametres WHERE cle = 'duree_garantie_defaut_mois'"
            ).fetchone()
        try:
            return max(1, int(row["valeur"])) if row else 12
        except (ValueError, TypeError):
            return 12

    def set_duree_garantie_defaut_mois(self, duree_mois: int) -> None:
        if duree_mois < 0 or duree_mois > 120:
            raise ValueError("La durée de garantie doit être comprise entre 0 et 120 mois.")
        with self._connection() as conn:
            conn.execute(
                """
                INSERT INTO sav_parametres (cle, valeur, description)
                VALUES ('duree_garantie_defaut_mois', ?, 'Durée de garantie par défaut (mois)')
                ON CONFLICT(cle) DO UPDATE SET valeur = excluded.valeur
                """,
                (str(duree_mois),),
            )

    def lister_garanties_familles(self) -> List[Dict[str, Any]]:
        with self._connection() as conn:
            rows = conn.execute("SELECT id_garantie, famille, duree_mois FROM sav_ref_garantie ORDER BY famille").fetchall()
        return [dict(r) for r in rows]

    def definir_garantie_famille(self, famille: str, duree_mois: int) -> None:
        fam = famille.strip().upper()
        if not fam:
            raise ValueError("Le nom de la famille d'articles est obligatoire.")
        if duree_mois < 0 or duree_mois > 120:
            raise ValueError("La durée de garantie doit être comprise entre 0 et 120 mois.")
        with self._connection() as conn:
            conn.execute(
                """
                INSERT INTO sav_ref_garantie (famille, duree_mois) VALUES (?, ?)
                ON CONFLICT(famille) DO UPDATE SET duree_mois = excluded.duree_mois
                """,
                (fam, duree_mois),
            )

    def supprimer_garantie_famille(self, famille: str) -> None:
        with self._connection() as conn:
            conn.execute("DELETE FROM sav_ref_garantie WHERE famille = ?", (famille.strip().upper(),))

    def resoudre_duree_garantie_mois(self, famille: Optional[str] = None, duree_erp: Optional[int] = None) -> int:
        """Priorité : 1) règle famille `sav_ref_garantie`, 2) durée Polysoft `ARTICLE.durgar`, 3) défaut configurable."""
        if famille and famille.strip():
            with self._connection() as conn:
                row = conn.execute(
                    "SELECT duree_mois FROM sav_ref_garantie WHERE upper(famille) = upper(?)",
                    (famille.strip(),),
                ).fetchone()
            if row is not None:
                return int(row["duree_mois"])
        if duree_erp is not None and duree_erp > 0:
            return duree_erp
        return self.get_duree_garantie_defaut_mois()

    def sauvegarder_info_dossier_polysoft(self, info: Dict[str, Any]) -> None:
        """Enregistre le snapshot de la fiche dossier Polysoft (`PSDOSSIER.dbo.DOSSIER`)."""
        payload = json.dumps(info, ensure_ascii=False)
        with self._connection() as conn:
            conn.execute(
                """
                INSERT INTO sav_parametres (cle, valeur, description)
                VALUES ('polysoft_info_dossier', ?, 'Snapshot fiche dossier PSDOSSIER.dbo.DOSSIER')
                ON CONFLICT(cle) DO UPDATE SET valeur = excluded.valeur
                """,
                (payload,),
            )
        self.invalider_cache_referentiels("polysoft_info_dossier")

    def _get_polysoft_info_dossier(self) -> Dict[str, Any]:
        cached = self._cache_get("polysoft_info_dossier")
        if cached is not None:
            return dict(cached)
        with self._connection() as conn:
            row = conn.execute(
                "SELECT valeur FROM sav_parametres WHERE cle = 'polysoft_info_dossier'"
            ).fetchone()
        info: Dict[str, Any] = {}
        if row and row["valeur"]:
            try:
                parsed = json.loads(row["valeur"])
                if isinstance(parsed, dict):
                    info = parsed
            except ValueError:
                info = {}
        self._cache_set("polysoft_info_dossier", info, ttl=300.0)
        return dict(info)

    def get_nom_societe_polysoft(self, defaut: str = "SERVICE APRÈS-VENTE (SAV)") -> str:
        """Retourne le nom officiel du dossier Polysoft (ex: 'MEUBLES CINQ ETOILES') depuis le snapshot."""
        info = self._get_polysoft_info_dossier()
        nom = str(info.get("nom_societe", "")).strip()
        return nom or defaut

    def get_taux_fodec_dossier(self) -> Decimal:
        """Retourne le taux FODEC (%) du dossier Polysoft (ex: Decimal('1.00') si assujetti)."""
        info = self._get_polysoft_info_dossier()
        if info.get("taux_fodec") is not None:
            try:
                return to_decimal(info["taux_fodec"], "0.01")
            except (ValueError, TypeError):
                pass
        return Decimal("0.00")

    def sauvegarder_entetes_polysoft(self, entetes: List[Dict[str, Any]]) -> None:
        """Enregistre le snapshot des entêtes dossier/magasins téléchargés depuis Polysoft (RG-10)."""
        payload = json.dumps(entetes, ensure_ascii=False)
        with self._connection() as conn:
            conn.execute(
                """
                INSERT INTO sav_parametres (cle, valeur, description)
                VALUES ('polysoft_entetes_magasins', ?, 'Snapshot des entêtes ParamMagasin Polysoft')
                ON CONFLICT(cle) DO UPDATE SET valeur = excluded.valeur
                """,
                (payload,),
            )
        self.invalider_cache_referentiels("polysoft_entetes_magasins")

    def get_entete_polysoft(self, code_depot: Optional[str] = None) -> List[str]:
        """Retourne les lignes d'entête du dossier depuis le snapshot local (utilisable hors-ligne & mobile)."""
        entetes = self._cache_get("polysoft_entetes_magasins")
        if entetes is None:
            with self._connection() as conn:
                row = conn.execute(
                    "SELECT valeur FROM sav_parametres WHERE cle = 'polysoft_entetes_magasins'"
                ).fetchone()
            entetes = []
            if row and row["valeur"]:
                try:
                    parsed = json.loads(row["valeur"])
                    if isinstance(parsed, list):
                        entetes = parsed
                except ValueError:
                    entetes = []
            self._cache_set("polysoft_entetes_magasins", entetes, ttl=300.0)
        if not entetes:
            return []
        if code_depot and code_depot.strip():
            cible = code_depot.strip().upper()
            for e in entetes:
                if str(e.get("cod_dep", "")).upper() == cible:
                    return list(e.get("lignes") or [])
        for e in entetes:
            if str(e.get("cod_dep", "")).upper() == "DC":
                return list(e.get("lignes") or [])
        return list(entetes[0].get("lignes") or [])

    # -------------------------------------------------------------------------
    # CLIENTS & DOUBLONS (RG-10, RG-17)
    # -------------------------------------------------------------------------

    def _upsert_client_in_tx(self, conn: sqlite3.Connection, client: SAVClient) -> int:
        if client.id_client_sav:
            return client.id_client_sav
        if client.code_client_erp:
            existing = conn.execute(
                "SELECT id_client_sav FROM sav_clients WHERE code_client_erp = ?",
                (client.code_client_erp,),
            ).fetchone()
            if existing:
                client.id_client_sav = int(existing["id_client_sav"])
                conn.execute(
                    """
                    UPDATE sav_clients
                    SET telephone = COALESCE(NULLIF(?, ''), telephone),
                        adresse = COALESCE(NULLIF(?, ''), adresse),
                        matricule_fiscal = COALESCE(NULLIF(?, ''), matricule_fiscal),
                        cin = COALESCE(NULLIF(?, ''), cin)
                    WHERE id_client_sav = ?
                    """,
                    (
                        client.telephone,
                        client.adresse,
                        client.matricule_fiscal or "",
                        client.cin or "",
                        client.id_client_sav,
                    ),
                )
                return client.id_client_sav

        cur = conn.execute(
            """
            INSERT INTO sav_clients (
                code_client_erp, est_externe, nom_raison_sociale, telephone, telephone_2,
                email, adresse, ville, gouvernorat, matricule_fiscal, cin, date_snapshot_erp, a_rapprocher_erp
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                client.code_client_erp,
                int(client.est_externe),
                client.nom_raison_sociale,
                client.telephone,
                client.telephone_2,
                client.email,
                client.adresse,
                client.ville,
                client.gouvernorat,
                client.matricule_fiscal,
                client.cin,
                _dt_to_str(client.date_snapshot_erp),
                int(client.a_rapprocher_erp),
            ),
        )
        client.id_client_sav = _last_id(cur)
        return client.id_client_sav

    def verifier_doublon_ouvert(
        self,
        id_client_sav: Optional[int] = None,
        code_client_erp: Optional[str] = None,
        code_article_erp: Optional[str] = None,
        designation: Optional[str] = None,
        nom_client: Optional[str] = None,
        telephone: Optional[str] = None,
    ) -> List[str]:
        """
        Retourne les numéros de dossiers non clôturés existants pour le même client et article (RG-17).
        Prend en charge les clients ERP (`code_client_erp`) ET les clients externes (`nom_client` / `telephone`).
        """
        with self._connection() as conn:
            client_ids: List[int] = []
            if id_client_sav is not None:
                client_ids = [id_client_sav]
            elif code_client_erp:
                rows_c = conn.execute(
                    "SELECT id_client_sav FROM sav_clients WHERE code_client_erp = ?",
                    (code_client_erp,),
                ).fetchall()
                client_ids = [int(r["id_client_sav"]) for r in rows_c]
            else:
                nom_clean = (nom_client or "").strip()
                tel_digits = "".join(ch for ch in (telephone or "") if ch.isdigit())
                if nom_clean and len(tel_digits) >= 6:
                    rows_c = conn.execute(
                        "SELECT id_client_sav, telephone, telephone_2 FROM sav_clients WHERE lower(trim(nom_raison_sociale)) = lower(?)",
                        (nom_clean,),
                    ).fetchall()
                    for rc in rows_c:
                        t1 = "".join(ch for ch in str(rc["telephone"] or "") if ch.isdigit())
                        t2 = "".join(ch for ch in str(rc["telephone_2"] or "") if ch.isdigit())
                        if tel_digits in (t1, t2) or (not t1 and not t2):
                            client_ids.append(int(rc["id_client_sav"]))
                    if not client_ids:
                        for rc in conn.execute("SELECT id_client_sav, telephone, telephone_2 FROM sav_clients").fetchall():
                            t1 = "".join(ch for ch in str(rc["telephone"] or "") if ch.isdigit())
                            t2 = "".join(ch for ch in str(rc["telephone_2"] or "") if ch.isdigit())
                            if tel_digits in (t1, t2):
                                client_ids.append(int(rc["id_client_sav"]))
                elif nom_clean:
                    rows_c = conn.execute(
                        "SELECT id_client_sav FROM sav_clients WHERE lower(trim(nom_raison_sociale)) = lower(?)",
                        (nom_clean,),
                    ).fetchall()
                    client_ids = [int(r["id_client_sav"]) for r in rows_c]
                elif len(tel_digits) >= 6:
                    for rc in conn.execute("SELECT id_client_sav, telephone, telephone_2 FROM sav_clients").fetchall():
                        t1 = "".join(ch for ch in str(rc["telephone"] or "") if ch.isdigit())
                        t2 = "".join(ch for ch in str(rc["telephone_2"] or "") if ch.isdigit())
                        if tel_digits in (t1, t2):
                            client_ids.append(int(rc["id_client_sav"]))

            if not client_ids:
                return []

            placeholders_c = ",".join("?" for _ in client_ids)
            params: List[Any] = list(client_ids)
            if code_article_erp:
                art_cond = "AND l.code_article_erp = ?"
                params.append(code_article_erp)
            elif designation:
                art_cond = "AND lower(trim(l.designation)) = lower(?)"
                params.append(designation.strip())
            else:
                return []

            rows = conn.execute(
                f"""
                SELECT DISTINCT r.numero_dossier
                FROM sav_reclamations r
                JOIN sav_reclamation_lignes l ON l.id_reclamation = r.id_reclamation
                WHERE r.id_client_sav IN ({placeholders_c})
                  AND r.statut_global NOT IN ('CLOTURE_LIVRE', 'ANNULE')
                  {art_cond}
                """,
                params,
            ).fetchall()
            return [r["numero_dossier"] for r in rows]

    # -------------------------------------------------------------------------
    # RÉCLAMATIONS & WORKFLOW (RG-12 à RG-25)
    # -------------------------------------------------------------------------

    def _verifier_profil_agent_domicile_in_tx(
        self,
        conn: sqlite3.Connection,
        id_agent: Optional[int],
    ) -> None:
        """Interdit l'affectation d'un technicien de profil USINE uniquement à une visite à domicile."""
        if id_agent is None:
            return
        row = conn.execute(
            "SELECT nom_complet, profil_technicien FROM sav_agents WHERE id_agent = ?",
            (id_agent,),
        ).fetchone()
        if row is None:
            return
        profil = str(row["profil_technicien"] or "POLYVALENT").strip().upper()
        if profil == "USINE":
            raise WorkflowError(
                f"Le technicien « {row['nom_complet']} » a un profil USINE uniquement : "
                "une visite à domicile exige un technicien DOMICILE ou DOMICILE/USINE."
            )

    def _creer_reclamation_in_tx(
        self,
        conn: sqlite3.Connection,
        reclamation: SAVReclamation,
        utilisateur: str,
        articles_externes: Optional[Dict[int, SAVArticleExterne]] = None,
    ) -> SAVReclamation:
        now = datetime.now()
        self._verifier_profil_agent_domicile_in_tx(conn, reclamation.id_agent_affecte)
        id_client = self._upsert_client_in_tx(conn, reclamation.client)
        if not reclamation.numero_dossier:
            reclamation.numero_dossier = self._next_sequence_in_tx(conn, "SAV", id_site=reclamation.id_site)

        cur = conn.execute(
            """
            INSERT INTO sav_reclamations (
                numero_dossier, id_site, date_creation, cree_par, date_modification, modifie_par,
                canal_reception, priorite, source_origine, id_client_sav,
                numero_bc_erp, date_bc_erp, magasin_bc_erp, mode_intervention,
                adresse_intervention, remarques_client, date_visite_predictive, statut_global, id_agent_affecte, id_agent_atelier, row_version
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
            """,
            (
                reclamation.numero_dossier,
                reclamation.id_site,
                _dt_to_str(now),
                utilisateur,
                _dt_to_str(now),
                utilisateur,
                reclamation.canal_reception.value,
                reclamation.priorite.value,
                reclamation.source_origine.value,
                id_client,
                reclamation.numero_bc_erp,
                _date_to_str(reclamation.date_bc_erp),
                reclamation.magasin_bc_erp,
                reclamation.mode_intervention.value,
                reclamation.adresse_intervention,
                reclamation.remarques_client,
                _date_to_str(reclamation.date_visite_predictive),
                reclamation.statut_global.value,
                reclamation.id_agent_affecte,
                reclamation.id_agent_atelier,
            ),
        )
        id_rec = _last_id(cur)
        reclamation.id_reclamation = id_rec
        reclamation.date_creation = now
        reclamation.cree_par = utilisateur
        reclamation.row_version = 1

        for idx, ligne in enumerate(reclamation.lignes):
            if ligne.type_ligne == TypeLigne.ARTICLE_EXTERNE and ligne.id_article_ext is None:
                art_ext = (articles_externes or {}).get(idx) or SAVArticleExterne(
                    designation=ligne.designation,
                    marque_fournisseur=ligne.fournisseur,
                    numero_serie=ligne.numero_serie,
                )
                c_ext = conn.execute(
                    """
                    INSERT INTO sav_articles_externes (designation, marque_fournisseur, numero_serie, date_achat_declaree, date_creation)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        art_ext.designation,
                        art_ext.marque_fournisseur,
                        art_ext.numero_serie,
                        _date_to_str(art_ext.date_achat_declaree),
                        _dt_to_str(now),
                    ),
                )
                ligne.id_article_ext = _last_id(c_ext)

            c_lig = conn.execute(
                """
                INSERT INTO sav_reclamation_lignes (
                    id_reclamation, type_ligne, code_article_erp, id_article_ext,
                    designation, famille, fournisseur, numero_serie, quantite,
                    date_livraison_origine, date_fin_garantie,
                    est_partie_libre, libelle_partie, description_partie,
                    id_cause_panne, description_panne, diagnostic_technique,
                    type_garantie_calcule, type_garantie_retenu,
                    derogation, motif_derogation, derogation_validee_par, date_derogation
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    id_rec,
                    ligne.type_ligne.value,
                    ligne.code_article_erp,
                    ligne.id_article_ext,
                    ligne.designation,
                    ligne.famille,
                    ligne.fournisseur,
                    ligne.numero_serie,
                    str(ligne.quantite),
                    _date_to_str(ligne.date_livraison_origine),
                    _date_to_str(ligne.date_fin_garantie),
                    int(ligne.est_partie_libre),
                    ligne.libelle_partie,
                    ligne.description_partie,
                    ligne.id_cause_panne,
                    ligne.description_panne,
                    ligne.diagnostic_technique,
                    ligne.type_garantie_calcule.value,
                    ligne.type_garantie_retenu.value,
                    int(ligne.derogation),
                    ligne.motif_derogation,
                    ligne.derogation_validee_par,
                    _dt_to_str(ligne.date_derogation),
                ),
            )
            ligne.id_ligne = _last_id(c_lig)
            ligne.id_reclamation = id_rec

        conn.execute(
            """
            INSERT INTO sav_historique_statuts (id_reclamation, ancien_statut, nouveau_statut, date_changement, utilisateur_action, commentaire_technique)
            VALUES (?, NULL, ?, ?, ?, ?)
            """,
            (id_rec, reclamation.statut_global.value, _dt_to_str(now), utilisateur, "Ouverture du dossier SAV"),
        )
        return reclamation

    def creer_reclamation(
        self,
        reclamation: SAVReclamation,
        utilisateur: str,
        articles_externes: Optional[Dict[int, SAVArticleExterne]] = None,
    ) -> SAVReclamation:
        """Crée un dossier SAV complet (client, articles externes, lignes, historique initial)."""
        if not reclamation.lignes:
            raise ValueError("Une réclamation doit contenir au moins une ligne d'article.")

        with self._connection() as conn:
            self._creer_reclamation_in_tx(conn, reclamation, utilisateur, articles_externes=articles_externes)
        assert reclamation.id_reclamation is not None
        return self.get_reclamation(reclamation.id_reclamation)  # type: ignore[return-value]

    def creer_reclamation_complete(
        self,
        reclamation: SAVReclamation,
        utilisateur: str,
        role: RoleUtilisateur,
        articles_externes: Optional[Dict[int, SAVArticleExterne]] = None,
        photos_sources: Optional[List[Path]] = None,
        media_dir: Optional[Path] = None,
        auto_transition: bool = False,
        br_chauffeur: Optional[str] = None,
        br_camion: Optional[str] = None,
        generer_pdf_fn: Optional[Any] = None,
    ) -> Tuple[SAVReclamation, Optional[Path]]:
        """
        Création STRICTEMENT ATOMIQUE en une seule transaction SQLite :
          1. Compression EXIF-safe + validation préalable des photos (rejette toute image corrompue),
          2. Création dossier + client + lignes + pièces jointes,
          3. Transition automatique (RDV_VISITE_PLANIFIE ou BON_RETOUR_EMIS),
          4. Création + génération PDF du Bon de Retour (BR-) avant commit.
        En cas d'erreur (ex. échec PDF), rollback complet en base ET nettoyage des fichiers créés.
        """
        import uuid
        from PIL import Image, ImageOps

        if not reclamation.lignes:
            raise ValueError("Une réclamation doit contenir au moins une ligne d'article.")

        base_media = Path(media_dir) if media_dir is not None else self.media_dir
        photos_dir = base_media / "photos"
        pdfs_dir = base_media / "pdfs"

        prepared_photos: List[Tuple[Path, str]] = []
        created_files: List[Path] = []
        try:
            if photos_sources:
                photos_dir.mkdir(parents=True, exist_ok=True)
                for src_p in photos_sources:
                    dest = photos_dir / f"rec_tmp_{uuid.uuid4().hex[:10]}.jpg"
                    try:
                        with Image.open(src_p) as im:
                            transposed = ImageOps.exif_transpose(im)
                            if transposed is not None:
                                im = transposed
                            if im.mode != "RGB":
                                im = im.convert("RGB")
                            im.thumbnail((1920, 1920), Image.Resampling.LANCZOS)
                            im.save(dest, format="JPEG", quality=82, optimize=True)
                    except Exception as exc:
                        dest.unlink(missing_ok=True)
                        raise ValueError(f"Photo invalide ou illisible ({src_p.name}) : {exc}") from exc
                    created_files.append(dest)
                    prepared_photos.append((dest, src_p.name))

            pdf_path: Optional[Path] = None
            with self._connection() as conn:
                self._creer_reclamation_in_tx(conn, reclamation, utilisateur, articles_externes=articles_externes)
                assert reclamation.id_reclamation is not None
                id_rec = reclamation.id_reclamation
                now_str = _dt_to_str(datetime.now())

                for dest, orig_name in prepared_photos:
                    conn.execute(
                        """
                        INSERT INTO sav_pieces_jointes (id_reclamation, id_ligne, type, chemin_fichier, nom_original, date_ajout, ajoute_par)
                        VALUES (?, NULL, ?, ?, ?, ?, ?)
                        """,
                        (id_rec, TypePieceJointe.PHOTO_DEFAUT.value, str(dest), orig_name, now_str, utilisateur),
                    )

                if auto_transition:
                    if reclamation.mode_intervention == ModeIntervention.VISITE_DOMICILE:
                        self._changer_statut_in_tx(
                            conn,
                            reclamation,
                            StatutDossier.RDV_VISITE_PLANIFIE,
                            utilisateur=utilisateur,
                            role=role,
                            row_version=reclamation.row_version,
                            commentaire="Transition automatique : visite à domicile planifiée",
                        )
                    else:
                        self._changer_statut_in_tx(
                            conn,
                            reclamation,
                            StatutDossier.BON_RETOUR_EMIS,
                            utilisateur=utilisateur,
                            role=role,
                            row_version=reclamation.row_version,
                            commentaire="Transition automatique : Bon de Retour émis",
                        )
                        doc = self._creer_document_in_tx(
                            conn,
                            SAVDocument(
                                id_reclamation=id_rec,
                                id_site=reclamation.id_site,
                                type_document=TypeDocument.BON_RETOUR,
                                numero_document="",
                                date_retour_previsionnelle=None,
                                chauffeur=br_chauffeur,
                                camion=br_camion,
                            ),
                            utilisateur=utilisateur,
                        )
                        pdfs_dir.mkdir(parents=True, exist_ok=True)
                        out_path = pdfs_dir / f"{doc.numero_document}.pdf"
                        created_files.append(out_path)
                        if generer_pdf_fn is not None:
                            generer_pdf_fn(reclamation, doc, out_path)
                        conn.execute(
                            "UPDATE sav_documents SET chemin_pdf = ? WHERE id_document = ?",
                            (str(out_path), doc.id_document),
                        )
                        pdf_path = out_path

            full = self.get_reclamation(reclamation.id_reclamation)
            assert full is not None
            return full, pdf_path
        except Exception:
            for f in created_files:
                f.unlink(missing_ok=True)
            raise

    def creer_reclamation_parcours_atomique(
        self,
        reclamation: SAVReclamation,
        utilisateur: str,
        role: RoleUtilisateur,
        parcours: str = "OUVERT",
        *,
        articles_externes: Optional[Dict[int, SAVArticleExterne]] = None,
        photos_sources: Optional[List[Path]] = None,
        media_dir: Optional[Path] = None,
        constats_rapides: Optional[List[str]] = None,
        compte_rendu: Optional[str] = None,
        chauffeur: Optional[str] = None,
        camion: Optional[str] = None,
        dt_rdv_debut: Optional[datetime] = None,
        dt_rdv_fin: Optional[datetime] = None,
        dt_passage_reelle: Optional[datetime] = None,
        emettre_document: bool = True,
        generer_pdf_pc_fn: Optional[Any] = None,
        generer_pdf_visite_fn: Optional[Any] = None,
        generer_pdf_be_fn: Optional[Any] = None,
        generer_pdf_br_fn: Optional[Any] = None,
        generer_pdf_bl_fn: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """
        Exécute la création d'un dossier SAV ET son parcours métier complet dans UNE SEULE
        transaction SQLite `BEGIN IMMEDIATE` (tout ou rien) :
          - `OUVERT`            : dossier ouvert uniquement (+ photos).
          - `RETOUR_BR`         : `BON_RETOUR_EMIS` (+ `BR-` & PDF optionnel).
          - `RETOUR_BE`         : RDV `ENLEVEMENT` (RG-26) + `ENLEVEMENT_PLANIFIE` (+ `BE-` & PDF optionnel).
          - `CLOTURE_SUR_PLACE` : `RDV_VISITE_PLANIFIE` → `VISITE_EFFECTUEE` → CR réalisé → `CLOTURE_LIVRE` (+ `BL-SAV-` & PDF).
          - `DEVIS`             : `RDV_VISITE_PLANIFIE` → `VISITE_EFFECTUEE` → CR réalisé → `ATTENTE_ACCORD_DEVIS`.
          - `NOUVELLE_VISITE`   : RDV `VISITE` (RG-26 + profil DOMICILE) + `RDV_VISITE_PLANIFIE` (+ Fiche Visite PDF).
        En cas d'erreur (conflit d'agenda RG-26, profil USINE, photo invalide, erreur PDF),
        la base est intégralement annulée (rollback) et tous les fichiers disque créés sont supprimés.
        """
        import uuid
        from PIL import Image, ImageOps

        if not reclamation.lignes:
            raise ValueError("Une réclamation doit contenir au moins une ligne d'article.")

        parcours_norm = (parcours or "OUVERT").strip().upper()
        if parcours_norm not in ("OUVERT", "PRISE_EN_CHARGE", "RETOUR_BR", "RETOUR_BE", "CLOTURE_SUR_PLACE", "DEVIS", "NOUVELLE_VISITE"):
            raise WorkflowError(f"Parcours de création inconnu : {parcours!r}")

        base_media = Path(media_dir).resolve() if media_dir is not None else self.media_dir.resolve()
        photos_dir = base_media / "photos"
        pdfs_dir = base_media / "pdfs"
        constats = [c.strip() for c in (constats_rapides or []) if c and c.strip()]
        cr_clean = (compte_rendu or "").strip() or None

        prepared_photos: List[Tuple[Path, str]] = []
        created_files: List[Path] = []
        result: Dict[str, Any] = {
            "rec": None,
            "pdf_pc": None,
            "pdf_visite": None,
            "pdf_be": None,
            "pdf_br": None,
            "pdf_bl": None,
            "ouvrir_devis": False,
        }

        try:
            # 1. Validation & compression EXIF des photos AVANT la transaction DB
            if photos_sources:
                photos_dir.mkdir(parents=True, exist_ok=True)
                for src_p in photos_sources:
                    dest = photos_dir / f"rec_tmp_{uuid.uuid4().hex[:10]}.jpg"
                    try:
                        with Image.open(src_p) as im:
                            transposed = ImageOps.exif_transpose(im)
                            if transposed is not None:
                                im = transposed
                            if im.mode != "RGB":
                                im = im.convert("RGB")
                            im.thumbnail((1920, 1920), Image.Resampling.LANCZOS)
                            im.save(dest, format="JPEG", quality=82, optimize=True)
                    except Exception as exc:
                        dest.unlink(missing_ok=True)
                        raise ValueError(f"Photo invalide ou illisible ({src_p.name}) : {exc}") from exc
                    created_files.append(dest)
                    prepared_photos.append((dest.resolve(), src_p.name))

            with self._connection() as conn:
                conn.execute("BEGIN IMMEDIATE")
                self._creer_reclamation_in_tx(conn, reclamation, utilisateur, articles_externes=articles_externes)
                assert reclamation.id_reclamation is not None
                id_rec = reclamation.id_reclamation
                now = datetime.now()
                now_str = _dt_to_str(now)

                for dest, orig_name in prepared_photos:
                    conn.execute(
                        """
                        INSERT INTO sav_pieces_jointes (id_reclamation, id_ligne, type, chemin_fichier, nom_original, date_ajout, ajoute_par)
                        VALUES (?, NULL, ?, ?, ?, ?, ?)
                        """,
                        (id_rec, TypePieceJointe.PHOTO_DEFAUT.value, str(dest), orig_name, now_str, utilisateur),
                    )

                if parcours_norm == "PRISE_EN_CHARGE":
                    if reclamation.statut_global != StatutDossier.PRISE_EN_CHARGE:
                        self._changer_statut_in_tx(
                            conn,
                            reclamation,
                            StatutDossier.PRISE_EN_CHARGE,
                            utilisateur=utilisateur,
                            role=role,
                            row_version=reclamation.row_version,
                            commentaire="Prise en charge initiale sans planification (date prédictive)",
                        )
                    if emettre_document:
                        doc_pc = self._creer_document_in_tx(
                            conn,
                            SAVDocument(
                                id_reclamation=id_rec,
                                id_site=reclamation.id_site,
                                type_document=TypeDocument.FICHE_PRISE_EN_CHARGE,
                                numero_document="",
                                date_retour_previsionnelle=reclamation.date_visite_predictive,
                            ),
                            utilisateur=utilisateur,
                        )
                        if generer_pdf_pc_fn is not None:
                            pdfs_dir.mkdir(parents=True, exist_ok=True)
                            out_pc = (pdfs_dir / f"{doc_pc.numero_document}.pdf").resolve()
                            created_files.append(out_pc)
                            generer_pdf_pc_fn(reclamation, doc_pc, out_pc)
                            conn.execute(
                                "UPDATE sav_documents SET chemin_pdf = ? WHERE id_document = ?",
                                (str(out_pc), doc_pc.id_document),
                            )
                            result["pdf_pc"] = out_pc

                elif parcours_norm == "RETOUR_BR":
                    self._changer_statut_in_tx(
                        conn,
                        reclamation,
                        StatutDossier.BON_RETOUR_EMIS,
                        utilisateur=utilisateur,
                        role=role,
                        row_version=reclamation.row_version,
                        commentaire="Transition automatique : Bon de Retour émis",
                    )
                    if emettre_document:
                        doc_br = self._creer_document_in_tx(
                            conn,
                            SAVDocument(
                                id_reclamation=id_rec,
                                id_site=reclamation.id_site,
                                type_document=TypeDocument.BON_RETOUR,
                                numero_document="",
                                date_retour_previsionnelle=None,
                                chauffeur=chauffeur,
                                camion=camion,
                            ),
                            utilisateur=utilisateur,
                        )
                        if generer_pdf_br_fn is not None:
                            pdfs_dir.mkdir(parents=True, exist_ok=True)
                            out_br = (pdfs_dir / f"{doc_br.numero_document}.pdf").resolve()
                            created_files.append(out_br)
                            generer_pdf_br_fn(reclamation, doc_br, out_br)
                            conn.execute(
                                "UPDATE sav_documents SET chemin_pdf = ? WHERE id_document = ?",
                                (str(out_br), doc_br.id_document),
                            )
                            result["pdf_br"] = out_br

                elif parcours_norm == "RETOUR_BE":
                    dt_deb = dt_rdv_debut or now
                    dt_fin = dt_rdv_fin
                    rdv_be = self._planifier_rdv_in_tx(
                        conn,
                        SAVRendezVous(
                            id_reclamation=id_rec,
                            type_rdv=TypeRdv.ENLEVEMENT,
                            date_debut=dt_deb,
                            date_fin=dt_fin,
                            id_agent=reclamation.id_agent_affecte,
                            adresse=reclamation.adresse_intervention or reclamation.client.adresse,
                            constats_rapides=constats,
                            compte_rendu=cr_clean,
                            canal_saisie=CanalSaisie.DESKTOP,
                        ),
                    )
                    reclamation.rendez_vous.append(rdv_be)
                    self._changer_statut_in_tx(
                        conn,
                        reclamation,
                        StatutDossier.ENLEVEMENT_PLANIFIE,
                        utilisateur=utilisateur,
                        role=role,
                        row_version=reclamation.row_version,
                        commentaire="Retour atelier par enlèvement camion",
                    )
                    if emettre_document:
                        doc_be = self._creer_document_in_tx(
                            conn,
                            SAVDocument(
                                id_reclamation=id_rec,
                                id_site=reclamation.id_site,
                                type_document=TypeDocument.BON_ENLEVEMENT,
                                numero_document="",
                                chauffeur=chauffeur,
                                camion=camion,
                            ),
                            utilisateur=utilisateur,
                        )
                        if generer_pdf_be_fn is not None:
                            pdfs_dir.mkdir(parents=True, exist_ok=True)
                            out_be = (pdfs_dir / f"{doc_be.numero_document}.pdf").resolve()
                            created_files.append(out_be)
                            generer_pdf_be_fn(reclamation, doc_be, out_be)
                            conn.execute(
                                "UPDATE sav_documents SET chemin_pdf = ? WHERE id_document = ?",
                                (str(out_be), doc_be.id_document),
                            )
                            result["pdf_be"] = out_be

                elif parcours_norm == "CLOTURE_SUR_PLACE":
                    dt_reel = dt_passage_reelle or now
                    self._changer_statut_in_tx(
                        conn,
                        reclamation,
                        StatutDossier.RDV_VISITE_PLANIFIE,
                        utilisateur=utilisateur,
                        role=role,
                        row_version=reclamation.row_version,
                        commentaire="Visite à domicile effectuée",
                    )
                    self._changer_statut_in_tx(
                        conn,
                        reclamation,
                        StatutDossier.VISITE_EFFECTUEE,
                        utilisateur=utilisateur,
                        role=role,
                        row_version=reclamation.row_version,
                        commentaire="Réglage effectué sur place",
                        date_passage_reelle=dt_reel,
                    )
                    self._enregistrer_cr_visite_in_tx(
                        conn,
                        id_reclamation=id_rec,
                        id_agent=reclamation.id_agent_affecte,
                        statut_rdv=StatutRdv.REALISE,
                        constats_rapides=constats,
                        compte_rendu=cr_clean or "Réglage effectué sur place",
                        canal_saisie=CanalSaisie.DESKTOP,
                        date_passage_reelle=dt_reel,
                    )
                    rdv_mem = SAVRendezVous(
                        id_reclamation=id_rec,
                        type_rdv=TypeRdv.VISITE,
                        date_debut=dt_reel,
                        id_agent=reclamation.id_agent_affecte,
                        adresse=reclamation.adresse_intervention or reclamation.client.adresse,
                        statut_rdv=StatutRdv.REALISE,
                        constats_rapides=constats,
                        compte_rendu=cr_clean or "Réglage effectué sur place",
                        canal_saisie=CanalSaisie.DESKTOP,
                    )
                    setattr(rdv_mem, "date_passage_reelle", dt_reel)
                    reclamation.rendez_vous.append(rdv_mem)
                    self._changer_statut_in_tx(
                        conn,
                        reclamation,
                        StatutDossier.CLOTURE_LIVRE,
                        utilisateur=utilisateur,
                        role=role,
                        row_version=reclamation.row_version,
                        commentaire="Clôture directe : réglage effectué sur place",
                    )
                    if emettre_document:
                        doc_bl = self._creer_document_in_tx(
                            conn,
                            SAVDocument(
                                id_reclamation=id_rec,
                                id_site=reclamation.id_site,
                                type_document=TypeDocument.BL_REPARATION,
                                numero_document="",
                                chauffeur=chauffeur,
                                camion=camion,
                            ),
                            utilisateur=utilisateur,
                        )
                        if generer_pdf_bl_fn is not None:
                            pdfs_dir.mkdir(parents=True, exist_ok=True)
                            out_bl = (pdfs_dir / f"{doc_bl.numero_document}.pdf").resolve()
                            created_files.append(out_bl)
                            generer_pdf_bl_fn(reclamation, doc_bl, out_bl)
                            conn.execute(
                                "UPDATE sav_documents SET chemin_pdf = ? WHERE id_document = ?",
                                (str(out_bl), doc_bl.id_document),
                            )
                            result["pdf_bl"] = out_bl

                elif parcours_norm == "DEVIS":
                    self._changer_statut_in_tx(
                        conn,
                        reclamation,
                        StatutDossier.RDV_VISITE_PLANIFIE,
                        utilisateur=utilisateur,
                        role=role,
                        row_version=reclamation.row_version,
                        commentaire="Constat hors garantie",
                    )
                    self._changer_statut_in_tx(
                        conn,
                        reclamation,
                        StatutDossier.VISITE_EFFECTUEE,
                        utilisateur=utilisateur,
                        role=role,
                        row_version=reclamation.row_version,
                        commentaire="Dommage client / hors garantie",
                    )
                    self._enregistrer_cr_visite_in_tx(
                        conn,
                        id_reclamation=id_rec,
                        id_agent=reclamation.id_agent_affecte,
                        statut_rdv=StatutRdv.REALISE,
                        constats_rapides=constats,
                        compte_rendu=cr_clean or "Dommage client / hors garantie",
                        canal_saisie=CanalSaisie.DESKTOP,
                    )
                    self._changer_statut_in_tx(
                        conn,
                        reclamation,
                        StatutDossier.ATTENTE_ACCORD_DEVIS,
                        utilisateur=utilisateur,
                        role=role,
                        row_version=reclamation.row_version,
                        commentaire="Dommage client / hors garantie — devis SAV à générer",
                    )
                    result["ouvrir_devis"] = emettre_document

                elif parcours_norm == "NOUVELLE_VISITE":
                    dt_deb = dt_rdv_debut or now
                    dt_fin = dt_rdv_fin
                    rdv_vis = self._planifier_rdv_in_tx(
                        conn,
                        SAVRendezVous(
                            id_reclamation=id_rec,
                            type_rdv=TypeRdv.VISITE,
                            date_debut=dt_deb,
                            date_fin=dt_fin,
                            id_agent=reclamation.id_agent_affecte,
                            adresse=reclamation.adresse_intervention or reclamation.client.adresse,
                            constats_rapides=constats,
                            compte_rendu=cr_clean,
                            canal_saisie=CanalSaisie.DESKTOP,
                        ),
                    )
                    reclamation.rendez_vous.append(rdv_vis)
                    commentaire_vis = (
                        "Pièce de rechange à commander — nouvelle visite à domicile à pourvoir"
                        if "Pièce de rechange à commander" in constats
                        else "Visite à domicile planifiée"
                    )
                    self._changer_statut_in_tx(
                        conn,
                        reclamation,
                        StatutDossier.RDV_VISITE_PLANIFIE,
                        utilisateur=utilisateur,
                        role=role,
                        row_version=reclamation.row_version,
                        commentaire=commentaire_vis,
                    )
                    if emettre_document and generer_pdf_visite_fn is not None:
                        pdfs_dir.mkdir(parents=True, exist_ok=True)
                        out_vis = (pdfs_dir / f"VISITE-{reclamation.numero_dossier}.pdf").resolve()
                        created_files.append(out_vis)
                        generer_pdf_visite_fn(reclamation, out_vis)
                        result["pdf_visite"] = out_vis

            full = self.get_reclamation(reclamation.id_reclamation)
            assert full is not None
            result["rec"] = full
            if parcours_norm in ("RETOUR_BR", "RETOUR_BE") and "Dommage client / hors garantie" in constats:
                result["ouvrir_devis"] = True
            return result
        except Exception:
            for f in created_files:
                f.unlink(missing_ok=True)
            raise

    def get_reclamation(self, id_reclamation: int) -> Optional[SAVReclamation]:
        stmts = [
            ("SELECT * FROM sav_reclamations WHERE id_reclamation = ?", (id_reclamation,)),
            (
                "SELECT c.* FROM sav_clients c JOIN sav_reclamations r ON r.id_client_sav = c.id_client_sav WHERE r.id_reclamation = ?",
                (id_reclamation,),
            ),
            ("SELECT * FROM sav_reclamation_lignes WHERE id_reclamation = ? ORDER BY id_ligne", (id_reclamation,)),
            ("SELECT * FROM sav_rendez_vous WHERE id_reclamation = ? ORDER BY date_debut", (id_reclamation,)),
            ("SELECT * FROM sav_documents WHERE id_reclamation = ? ORDER BY id_document", (id_reclamation,)),
            (
                "SELECT * FROM sav_lignes_chiffrage WHERE id_document IN (SELECT id_document FROM sav_documents WHERE id_reclamation = ?) ORDER BY id_ligne_chiffrage",
                (id_reclamation,),
            ),
            (
                "SELECT * FROM sav_reglements WHERE id_document IN (SELECT id_document FROM sav_documents WHERE id_reclamation = ?) ORDER BY date_reglement",
                (id_reclamation,),
            ),
            ("SELECT * FROM sav_pieces_jointes WHERE id_reclamation = ? ORDER BY date_ajout", (id_reclamation,)),
            ("SELECT * FROM sav_historique_statuts WHERE id_reclamation = ? ORDER BY id_log", (id_reclamation,)),
        ]
        with self._connection() as conn:
            if hasattr(conn, "execute_batch"):
                curs = conn.execute_batch(stmts)
                r = curs[0].fetchone()
                if not r:
                    return None
                c = curs[1].fetchone()
                lignes_rows = curs[2].fetchall()
                rdv_rows = curs[3].fetchall()
                doc_rows = curs[4].fetchall()
                all_ch_rows = curs[5].fetchall()
                all_reg_rows = curs[6].fetchall()
                pj_rows = curs[7].fetchall()
                hist_rows = curs[8].fetchall()
            else:
                r = conn.execute(stmts[0][0], stmts[0][1]).fetchone()
                if not r:
                    return None
                c = conn.execute("SELECT * FROM sav_clients WHERE id_client_sav = ?", (r["id_client_sav"],)).fetchone()
                lignes_rows = conn.execute(stmts[2][0], stmts[2][1]).fetchall()
                rdv_rows = conn.execute(stmts[3][0], stmts[3][1]).fetchall()
                doc_rows = conn.execute(stmts[4][0], stmts[4][1]).fetchall()
                all_ch_rows = conn.execute(stmts[5][0], stmts[5][1]).fetchall() if doc_rows else []
                all_reg_rows = conn.execute(stmts[6][0], stmts[6][1]).fetchall() if doc_rows else []
                pj_rows = conn.execute(stmts[7][0], stmts[7][1]).fetchall()
                hist_rows = conn.execute(stmts[8][0], stmts[8][1]).fetchall()

        client = SAVClient(
            id_client_sav=c["id_client_sav"],
            code_client_erp=c["code_client_erp"],
            est_externe=bool(c["est_externe"]),
            nom_raison_sociale=c["nom_raison_sociale"],
            telephone=c["telephone"],
            telephone_2=c["telephone_2"],
            email=c["email"],
            adresse=c["adresse"],
            ville=c["ville"],
            gouvernorat=c["gouvernorat"],
            matricule_fiscal=c["matricule_fiscal"],
            cin=c["cin"] if "cin" in c.keys() else None,
            date_snapshot_erp=_parse_dt(c["date_snapshot_erp"]),
            a_rapprocher_erp=bool(c["a_rapprocher_erp"]),
        )

        lignes = [
            SAVReclamationLigne(
                id_ligne=lr["id_ligne"],
                id_reclamation=lr["id_reclamation"],
                type_ligne=TypeLigne(lr["type_ligne"]),
                code_article_erp=lr["code_article_erp"],
                id_article_ext=lr["id_article_ext"],
                designation=lr["designation"],
                famille=lr["famille"],
                fournisseur=lr["fournisseur"],
                numero_serie=lr["numero_serie"],
                quantite=to_decimal(lr["quantite"], "0.001"),
                date_livraison_origine=_parse_d(lr["date_livraison_origine"]),
                date_fin_garantie=_parse_d(lr["date_fin_garantie"]),
                est_partie_libre=bool(lr["est_partie_libre"]),
                libelle_partie=lr["libelle_partie"],
                description_partie=lr["description_partie"],
                id_cause_panne=lr["id_cause_panne"],
                description_panne=lr["description_panne"],
                diagnostic_technique=lr["diagnostic_technique"],
                type_garantie_calcule=TypeGarantie(lr["type_garantie_calcule"]),
                type_garantie_retenu=TypeGarantie(lr["type_garantie_retenu"]),
                derogation=bool(lr["derogation"]),
                motif_derogation=lr["motif_derogation"],
                derogation_validee_par=lr["derogation_validee_par"],
                date_derogation=_parse_dt(lr["date_derogation"]),
            )
            for lr in lignes_rows
        ]

        rdvs: List[SAVRendezVous] = []
        for rr in rdv_rows:
            rdv_obj = SAVRendezVous(
                id_rdv=rr["id_rdv"],
                id_reclamation=rr["id_reclamation"],
                type_rdv=TypeRdv(rr["type_rdv"]),
                date_debut=_parse_dt(rr["date_debut"]) or datetime.now(),
                date_fin=_parse_dt(rr["date_fin"]),
                id_agent=rr["id_agent"],
                adresse=rr["adresse"],
                statut_rdv=StatutRdv(rr["statut_rdv"]),
                constats_rapides=json.loads(rr["constats_rapides"] or "[]"),
                compte_rendu=rr["compte_rendu"],
                compte_rendu_transcription_brute=rr["compte_rendu_transcription_brute"],
                chemin_audio_cr=rr["chemin_audio_cr"],
                signature_client_chemin=rr["signature_client_chemin"],
                canal_saisie=CanalSaisie(rr["canal_saisie"]),
                chauffeur=rr["chauffeur"] if "chauffeur" in rr.keys() else None,
                camion=rr["camion"] if "camion" in rr.keys() else None,
            )
            setattr(
                rdv_obj,
                "date_passage_reelle",
                _parse_dt(rr["date_passage_reelle"]) if "date_passage_reelle" in rr.keys() else None,
            )
            rdvs.append(rdv_obj)

        ch_by_doc: Dict[int, List[SAVLigneChiffrage]] = {}
        for cr in all_ch_rows:
            ch_by_doc.setdefault(int(cr["id_document"]), []).append(
                SAVLigneChiffrage(
                    id_ligne_chiffrage=cr["id_ligne_chiffrage"],
                    id_document=cr["id_document"],
                    type_prestation=TypePrestation(cr["type_prestation"]),
                    designation_prestation=cr["designation_prestation"],
                    code_piece_erp=cr["code_piece_erp"],
                    quantite=to_decimal(cr["quantite"], "0.001"),
                    prix_unitaire_ht=to_tnd(cr["prix_unitaire_ht"]),
                    remise_pct=to_decimal(cr["remise_pct"], "0.01"),
                    taux_fodec=to_decimal(cr["taux_fodec"], "0.01") if "taux_fodec" in cr.keys() else Decimal("0.00"),
                    taux_tva=to_decimal(cr["taux_tva"], "0.01"),
                    cout_revient=to_tnd(cr["cout_revient"]) if cr["cout_revient"] is not None else None,
                )
            )

        reg_by_doc: Dict[int, List[SAVReglement]] = {}
        for rgr in all_reg_rows:
            reg_by_doc.setdefault(int(rgr["id_document"]), []).append(
                SAVReglement(
                    id_reglement=rgr["id_reglement"],
                    id_document=rgr["id_document"],
                    date_reglement=_parse_dt(rgr["date_reglement"]) or datetime.now(),
                    montant=to_tnd(rgr["montant"]),
                    mode_reglement=ModeReglement(rgr["mode_reglement"]),
                    reference=rgr["reference"],
                    encaisse_par=rgr["encaisse_par"],
                )
            )

        documents: List[SAVDocument] = []
        for dr in doc_rows:
            doc_id = int(dr["id_document"])
            documents.append(
                SAVDocument(
                    id_document=dr["id_document"],
                    id_reclamation=dr["id_reclamation"],
                    id_site=dr["id_site"],
                    type_document=TypeDocument(dr["type_document"]),
                    numero_document=dr["numero_document"],
                    version=dr["version"],
                    id_document_remplace=dr["id_document_remplace"],
                    date_emission=_parse_dt(dr["date_emission"]) or datetime.now(),
                    date_validite=_parse_d(dr["date_validite"]),
                    date_retour_previsionnelle=_parse_d(dr["date_retour_previsionnelle"]),
                    droit_timbre=to_tnd(dr["droit_timbre"]),
                    montant_ht=to_tnd(dr["montant_ht"]),
                    montant_fodec=to_tnd(dr["montant_fodec"]) if "montant_fodec" in dr.keys() else ZERO_TND,
                    montant_tva=to_tnd(dr["montant_tva"]),
                    montant_ttc=to_tnd(dr["montant_ttc"]),
                    statut_document=StatutDocument(dr["statut_document"]),
                    statut_reglement=StatutReglement(dr["statut_reglement"]),
                    motif_annulation=dr["motif_annulation"],
                    chemin_pdf=dr["chemin_pdf"],
                    signature_client_chemin=dr["signature_client_chemin"],
                    chauffeur=dr["chauffeur"] if "chauffeur" in dr.keys() else None,
                    camion=dr["camion"] if "camion" in dr.keys() else None,
                    canal_emission=CanalSaisie(dr["canal_emission"]),
                    cycle_reouverture=int(dr["cycle_reouverture"] or 0) if "cycle_reouverture" in dr.keys() else 0,
                    row_version=dr["row_version"],
                    lignes=ch_by_doc.get(doc_id, []),
                    reglements=reg_by_doc.get(doc_id, []),
                )
            )

        pjs = [
            SAVPieceJointe(
                id_piece_jointe=pr["id_piece_jointe"],
                id_reclamation=pr["id_reclamation"],
                id_ligne=pr["id_ligne"],
                type_piece=TypePieceJointe(pr["type"]),
                chemin_fichier=pr["chemin_fichier"],
                nom_original=pr["nom_original"],
                date_ajout=_parse_dt(pr["date_ajout"]) or datetime.now(),
                ajoute_par=pr["ajoute_par"],
            )
            for pr in pj_rows
        ]

        hist = [
            SAVHistoriqueStatut(
                id_log=hr["id_log"],
                id_reclamation=hr["id_reclamation"],
                id_ligne=hr["id_ligne"],
                ancien_statut=StatutDossier(hr["ancien_statut"]) if hr["ancien_statut"] else None,
                nouveau_statut=StatutDossier(hr["nouveau_statut"]),
                date_changement=_parse_dt(hr["date_changement"]) or datetime.now(),
                utilisateur_action=hr["utilisateur_action"],
                commentaire_technique=hr["commentaire_technique"],
            )
            for hr in hist_rows
        ]

        return SAVReclamation(
            id_reclamation=r["id_reclamation"],
            numero_dossier=r["numero_dossier"],
            id_site=r["id_site"],
            date_creation=_parse_dt(r["date_creation"]) or datetime.now(),
            cree_par=r["cree_par"],
            canal_reception=CanalReception(r["canal_reception"]),
            priorite=Priorite(r["priorite"]),
            source_origine=SourceOrigine(r["source_origine"]),
            client=client,
            numero_bc_erp=r["numero_bc_erp"],
            date_bc_erp=_parse_d(r["date_bc_erp"]),
            magasin_bc_erp=r["magasin_bc_erp"],
            mode_intervention=ModeIntervention(r["mode_intervention"]),
            adresse_intervention=r["adresse_intervention"],
            remarques_client=(r["remarques_client"] or "") if "remarques_client" in r.keys() else "",
            date_visite_predictive=_parse_d(r["date_visite_predictive"]) if "date_visite_predictive" in r.keys() else None,
            statut_global=StatutDossier(r["statut_global"]),
            id_agent_affecte=r["id_agent_affecte"],
            id_agent_atelier=r["id_agent_atelier"] if "id_agent_atelier" in r.keys() else None,
            date_reception_usine=_parse_dt(r["date_reception_usine"]),
            date_fin_reparation=_parse_dt(r["date_fin_reparation"]),
            date_cloture=_parse_dt(r["date_cloture"]),
            nb_reouvertures=r["nb_reouvertures"],
            motif_annulation=r["motif_annulation"],
            row_version=r["row_version"],
            lignes=lignes,
            rendez_vous=rdvs,
            documents=documents,
            pieces_jointes=pjs,
            historique=hist,
        )

    def get_reclamation_by_numero(self, numero_dossier: str) -> Optional[SAVReclamation]:
        """Recherche exacte (insensible à la casse) d'un dossier SAV par son numéro (scan QR / douchette)."""
        num = (numero_dossier or "").strip().upper()
        if not num:
            return None
        with self._connection() as conn:
            row = conn.execute(
                "SELECT id_reclamation FROM sav_reclamations WHERE upper(trim(numero_dossier)) = ?",
                (num,),
            ).fetchone()
        return self.get_reclamation(int(row["id_reclamation"])) if row else None

    def _build_reclamations_where(
        self,
        statut: Optional[StatutDossier] = None,
        id_agent_affecte: Optional[int] = None,
        recherche: Optional[str] = None,
        mode_intervention: Optional[ModeIntervention] = None,
        garantie_filtre: Optional[str] = None,
        date_debut: Optional[date] = None,
        date_fin: Optional[date] = None,
        priorite: Optional[Priorite] = None,
    ) -> Tuple[str, List[Any]]:
        conditions: List[str] = []
        params: List[Any] = []
        if statut:
            conditions.append("r.statut_global = ?")
            params.append(statut.value)
        if id_agent_affecte is not None:
            conditions.append(
                "(r.id_agent_affecte = ? OR r.id_agent_atelier = ? "
                "OR EXISTS (SELECT 1 FROM sav_rendez_vous v WHERE v.id_reclamation = r.id_reclamation AND v.id_agent = ?))"
            )
            params.extend([id_agent_affecte, id_agent_affecte, id_agent_affecte])
        if mode_intervention:
            conditions.append("r.mode_intervention = ?")
            params.append(mode_intervention.value)
        if priorite:
            conditions.append("r.priorite = ?")
            params.append(priorite.value)
        if date_debut:
            conditions.append("substr(r.date_creation, 1, 10) >= ?")
            params.append(date_debut.isoformat())
        if date_fin:
            conditions.append("substr(r.date_creation, 1, 10) <= ?")
            params.append(date_fin.isoformat())
        if garantie_filtre:
            gf = garantie_filtre.strip().upper()
            if gf == "PAYANT":
                conditions.append(
                    "EXISTS (SELECT 1 FROM sav_reclamation_lignes l "
                    "WHERE l.id_reclamation = r.id_reclamation "
                    "AND l.type_garantie_retenu IN ('HORS_GARANTIE', 'EXTERNE_PAYANT'))"
                )
            elif gf == "SOUS_GARANTIE":
                conditions.append(
                    "NOT EXISTS (SELECT 1 FROM sav_reclamation_lignes l "
                    "WHERE l.id_reclamation = r.id_reclamation "
                    "AND l.type_garantie_retenu IN ('HORS_GARANTIE', 'EXTERNE_PAYANT'))"
                )
            elif gf in ("HORS_GARANTIE", "EXTERNE_PAYANT"):
                conditions.append(
                    "EXISTS (SELECT 1 FROM sav_reclamation_lignes l "
                    "WHERE l.id_reclamation = r.id_reclamation AND l.type_garantie_retenu = ?)"
                )
                params.append(gf)
        if recherche and recherche.strip():
            q = f"%{recherche.strip()}%"
            conditions.append(
                "(r.numero_dossier LIKE ? OR COALESCE(r.numero_bc_erp, '') LIKE ? "
                "OR c.nom_raison_sociale LIKE ? OR c.telephone LIKE ?)"
            )
            params.extend([q, q, q, q])
        where = ("WHERE " + " AND ".join(conditions)) if conditions else ""
        return where, params

    def compter_reclamations(
        self,
        statut: Optional[StatutDossier] = None,
        id_agent_affecte: Optional[int] = None,
        recherche: Optional[str] = None,
        mode_intervention: Optional[ModeIntervention] = None,
        garantie_filtre: Optional[str] = None,
        date_debut: Optional[date] = None,
        date_fin: Optional[date] = None,
        priorite: Optional[Priorite] = None,
    ) -> int:
        """Retourne le nombre total de dossiers correspondant aux filtres (pour pagination desktop)."""
        where, params = self._build_reclamations_where(
            statut=statut,
            id_agent_affecte=id_agent_affecte,
            recherche=recherche,
            mode_intervention=mode_intervention,
            garantie_filtre=garantie_filtre,
            date_debut=date_debut,
            date_fin=date_fin,
            priorite=priorite,
        )
        sql = f"""
            SELECT COUNT(*) AS cnt
            FROM sav_reclamations r
            JOIN sav_clients c ON c.id_client_sav = r.id_client_sav
            {where}
        """
        with self._connection() as conn:
            row = conn.execute(sql, params).fetchone()
        return int(row["cnt"]) if row else 0

    def lister_reclamations(
        self,
        statut: Optional[StatutDossier] = None,
        id_agent_affecte: Optional[int] = None,
        recherche: Optional[str] = None,
        limit: int = 100,
        *,
        mode_intervention: Optional[ModeIntervention] = None,
        garantie_filtre: Optional[str] = None,
        date_debut: Optional[date] = None,
        date_fin: Optional[date] = None,
        priorite: Optional[Priorite] = None,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        """Liste résumée des dossiers SAV avec filtres avancés et pagination."""
        where, params = self._build_reclamations_where(
            statut=statut,
            id_agent_affecte=id_agent_affecte,
            recherche=recherche,
            mode_intervention=mode_intervention,
            garantie_filtre=garantie_filtre,
            date_debut=date_debut,
            date_fin=date_fin,
            priorite=priorite,
        )
        sql = f"""
            SELECT r.id_reclamation, r.numero_dossier, r.numero_bc_erp, r.date_creation, r.statut_global,
                   r.priorite, r.mode_intervention, r.id_agent_affecte, r.id_agent_atelier, r.row_version,
                   r.adresse_intervention,
                   c.nom_raison_sociale, c.telephone,
                   a.nom_complet AS nom_agent,
                   a2.nom_complet AS nom_agent_atelier,
                   EXISTS (
                       SELECT 1 FROM sav_reclamation_lignes l
                       WHERE l.id_reclamation = r.id_reclamation
                         AND l.type_garantie_retenu IN ('HORS_GARANTIE', 'EXTERNE_PAYANT')
                   ) AS est_payant,
                   (
                       SELECT GROUP_CONCAT(DISTINCT NULLIF(trim(l.fournisseur), ''))
                       FROM sav_reclamation_lignes l
                       WHERE l.id_reclamation = r.id_reclamation
                   ) AS fournisseurs
            FROM sav_reclamations r
            JOIN sav_clients c ON c.id_client_sav = r.id_client_sav
            LEFT JOIN sav_agents a ON a.id_agent = r.id_agent_affecte
            LEFT JOIN sav_agents a2 ON a2.id_agent = r.id_agent_atelier
            {where}
            ORDER BY r.date_creation DESC, r.id_reclamation DESC
            LIMIT ? OFFSET ?
        """
        params.extend([max(1, limit), max(0, offset)])
        with self._connection() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def lister_reclamations_paginees(
        self,
        statut: Optional[StatutDossier] = None,
        id_agent_affecte: Optional[int] = None,
        recherche: Optional[str] = None,
        limit: int = 100,
        *,
        mode_intervention: Optional[ModeIntervention] = None,
        garantie_filtre: Optional[str] = None,
        date_debut: Optional[date] = None,
        date_fin: Optional[date] = None,
        priorite: Optional[Priorite] = None,
        offset: int = 0,
    ) -> Tuple[List[Dict[str, Any]], int]:
        """
        Retourne `(rows, total)` en UNE SEULE requête SQL (`COUNT(*) OVER()`)
        pour diviser par 2 le temps de réponse des postes distants lors des filtres et paginations.
        """
        where, params = self._build_reclamations_where(
            statut=statut,
            id_agent_affecte=id_agent_affecte,
            recherche=recherche,
            mode_intervention=mode_intervention,
            garantie_filtre=garantie_filtre,
            date_debut=date_debut,
            date_fin=date_fin,
            priorite=priorite,
        )
        sql = f"""
            SELECT r.id_reclamation, r.numero_dossier, r.numero_bc_erp, r.date_creation, r.statut_global,
                   r.priorite, r.mode_intervention, r.id_agent_affecte, r.id_agent_atelier, r.row_version,
                   r.adresse_intervention,
                   c.nom_raison_sociale, c.telephone,
                   a.nom_complet AS nom_agent,
                   a2.nom_complet AS nom_agent_atelier,
                   EXISTS (
                       SELECT 1 FROM sav_reclamation_lignes l
                       WHERE l.id_reclamation = r.id_reclamation
                         AND l.type_garantie_retenu IN ('HORS_GARANTIE', 'EXTERNE_PAYANT')
                   ) AS est_payant,
                   (
                       SELECT GROUP_CONCAT(DISTINCT NULLIF(trim(l.fournisseur), ''))
                       FROM sav_reclamation_lignes l
                       WHERE l.id_reclamation = r.id_reclamation
                   ) AS fournisseurs,
                   COUNT(*) OVER() AS _total_count
            FROM sav_reclamations r
            JOIN sav_clients c ON c.id_client_sav = r.id_client_sav
            LEFT JOIN sav_agents a ON a.id_agent = r.id_agent_affecte
            LEFT JOIN sav_agents a2 ON a2.id_agent = r.id_agent_atelier
            {where}
            ORDER BY r.date_creation DESC, r.id_reclamation DESC
            LIMIT ? OFFSET ?
        """
        params.extend([max(1, limit), max(0, offset)])
        with self._connection() as conn:
            raw_rows = conn.execute(sql, params).fetchall()
        if not raw_rows:
            if offset > 0:
                total = self.compter_reclamations(
                    statut=statut,
                    id_agent_affecte=id_agent_affecte,
                    recherche=recherche,
                    mode_intervention=mode_intervention,
                    garantie_filtre=garantie_filtre,
                    date_debut=date_debut,
                    date_fin=date_fin,
                    priorite=priorite,
                )
                return [], total
            return [], 0
        total = int(raw_rows[0]["_total_count"] or 0)
        rows = []
        for r in raw_rows:
            d = dict(r)
            d.pop("_total_count", None)
            rows.append(d)
        return rows, total

    def _nom_agent_in_tx(self, conn: sqlite3.Connection, id_agent: Optional[int]) -> str:
        if id_agent is None:
            return "Non affecté"
        row = conn.execute("SELECT nom_complet FROM sav_agents WHERE id_agent = ?", (id_agent,)).fetchone()
        return str(row["nom_complet"]) if row else f"Agent #{id_agent}"

    def _etat_verrou_techniciens_in_tx(
        self,
        conn: sqlite3.Connection,
        rec: SAVReclamation,
    ) -> Dict[str, bool]:
        """
        Détermine l'état de verrouillage et de rattrapage unique (write-once) des techniciens :
          - `visite_passee` : True après passage du technicien visite à domicile dans le cycle courant.
          - `reparation_passee` : True après la réparation atelier (`REPARE`) dans le cycle courant.
          - `domicile_verrouille` : True si le dossier est final OU si `visite_passee` et technicien déjà renseigné.
          - `domicile_rattrapage` : True si `visite_passee` mais champ resté vide (complétable 1 seule fois).
          - `atelier_verrouille` : True si le dossier est final OU si `reparation_passee` et technicien déjà renseigné.
          - `atelier_rattrapage` : True si `reparation_passee` mais champ resté vide (complétable 1 seule fois).
        À l'état `OUVERT` (création ou réouverture RG-24), tous les verrous sont levés.
        """
        if rec.id_reclamation is None or rec.statut_global in (StatutDossier.PRISE_EN_CHARGE, StatutDossier.OUVERT):
            return {
                "visite_passee": False,
                "reparation_passee": False,
                "domicile_verrouille": False,
                "domicile_rattrapage": False,
                "atelier_verrouille": False,
                "atelier_rattrapage": False,
            }

        row_open = conn.execute(
            """
            SELECT id_log, date_changement
            FROM sav_historique_statuts
            WHERE id_reclamation = ? AND nouveau_statut IN ('PRISE_EN_CHARGE', 'OUVERT')
            ORDER BY id_log DESC LIMIT 1
            """,
            (rec.id_reclamation,),
        ).fetchone()
        min_log_id = int(row_open["id_log"]) if row_open else 0
        min_open_dt = row_open["date_changement"] if row_open else None

        hist_cycle = {
            r["nouveau_statut"]
            for r in conn.execute(
                """
                SELECT DISTINCT nouveau_statut
                FROM sav_historique_statuts
                WHERE id_reclamation = ? AND id_log > ?
                """,
                (rec.id_reclamation, min_log_id),
            ).fetchall()
        }

        if rec.nb_reouvertures > 0 and min_open_dt:
            visite_realisee = (
                conn.execute(
                    """
                    SELECT 1 FROM sav_rendez_vous
                    WHERE id_reclamation = ? AND type_rdv = 'VISITE' AND statut_rdv = 'REALISE'
                      AND date_debut >= ?
                    LIMIT 1
                    """,
                    (rec.id_reclamation, min_open_dt),
                ).fetchone()
                is not None
            )
        else:
            visite_realisee = (
                conn.execute(
                    """
                    SELECT 1 FROM sav_rendez_vous
                    WHERE id_reclamation = ? AND type_rdv = 'VISITE' AND statut_rdv = 'REALISE'
                    LIMIT 1
                    """,
                    (rec.id_reclamation,),
                ).fetchone()
                is not None
            )

        est_final = rec.statut_global in STATUTS_FINAUX
        visite_passee = (
            rec.statut_global == StatutDossier.VISITE_EFFECTUEE
            or StatutDossier.VISITE_EFFECTUEE.value in hist_cycle
            or visite_realisee
        )
        reparation_passee = (
            rec.statut_global in (StatutDossier.REPARE, StatutDossier.RDV_LIVRAISON_PLANIFIE)
            or StatutDossier.REPARE.value in hist_cycle
        )

        domicile_verrouille = est_final or (visite_passee and rec.id_agent_affecte is not None)
        domicile_rattrapage = (not est_final) and visite_passee and (rec.id_agent_affecte is None)
        atelier_verrouille = est_final or (reparation_passee and rec.id_agent_atelier is not None)
        atelier_rattrapage = (not est_final) and reparation_passee and (rec.id_agent_atelier is None)

        return {
            "visite_passee": visite_passee,
            "reparation_passee": reparation_passee,
            "domicile_verrouille": domicile_verrouille,
            "domicile_rattrapage": domicile_rattrapage,
            "atelier_verrouille": atelier_verrouille,
            "atelier_rattrapage": atelier_rattrapage,
        }

    @staticmethod
    def _etat_verrou_techniciens_from_rec(rec: SAVReclamation) -> Dict[str, bool]:
        """Évalue les verrous techniciens 100 % en mémoire depuis un `SAVReclamation` déjà hydraté (0 RTT)."""
        if rec.id_reclamation is None or rec.statut_global in (StatutDossier.PRISE_EN_CHARGE, StatutDossier.OUVERT):
            return {
                "visite_passee": False,
                "reparation_passee": False,
                "domicile_verrouille": False,
                "domicile_rattrapage": False,
                "atelier_verrouille": False,
                "atelier_rattrapage": False,
            }
        min_log_id = 0
        min_open_dt: Optional[datetime] = None
        for h in rec.historique:
            if h.nouveau_statut in (StatutDossier.PRISE_EN_CHARGE, StatutDossier.OUVERT):
                lid = h.id_log or 0
                if lid >= min_log_id:
                    min_log_id = lid
                    min_open_dt = h.date_changement
        hist_cycle = {
            h.nouveau_statut.value
            for h in rec.historique
            if (h.id_log or 0) > min_log_id
        }
        visite_realisee = False
        for rdv in rec.rendez_vous:
            if rdv.type_rdv == TypeRdv.VISITE and rdv.statut_rdv == StatutRdv.REALISE:
                if rec.nb_reouvertures > 0 and min_open_dt is not None:
                    if rdv.date_debut >= min_open_dt:
                        visite_realisee = True
                        break
                else:
                    visite_realisee = True
                    break

        est_final = rec.statut_global in STATUTS_FINAUX
        visite_passee = (
            rec.statut_global == StatutDossier.VISITE_EFFECTUEE
            or StatutDossier.VISITE_EFFECTUEE.value in hist_cycle
            or visite_realisee
        )
        reparation_passee = (
            rec.statut_global in (StatutDossier.REPARE, StatutDossier.RDV_LIVRAISON_PLANIFIE)
            or StatutDossier.REPARE.value in hist_cycle
        )
        return {
            "visite_passee": visite_passee,
            "reparation_passee": reparation_passee,
            "domicile_verrouille": est_final or (visite_passee and rec.id_agent_affecte is not None),
            "domicile_rattrapage": (not est_final) and visite_passee and (rec.id_agent_affecte is None),
            "atelier_verrouille": est_final or (reparation_passee and rec.id_agent_atelier is not None),
            "atelier_rattrapage": (not est_final) and reparation_passee and (rec.id_agent_atelier is None),
        }

    def statut_verrou_techniciens(
        self,
        id_reclamation: int,
        *,
        reclamation: Optional[SAVReclamation] = None,
    ) -> Dict[str, Any]:
        """Contrôle sans écriture indiquant l'état de verrouillage ou de rattrapage unique des techniciens."""
        if reclamation is not None:
            rec = reclamation
            st = self._etat_verrou_techniciens_from_rec(rec)
        else:
            rec = self.get_reclamation(id_reclamation)
            if rec is None:
                return {
                    "domicile_verrouille": False,
                    "domicile_rattrapage": False,
                    "atelier_verrouille": False,
                    "atelier_rattrapage": False,
                    "motif_domicile": "",
                    "motif_atelier": "",
                }
            with self._connection() as conn:
                st = self._etat_verrou_techniciens_in_tx(conn, rec)

        if st["domicile_verrouille"]:
            motif_dom = (
                "Verrouillé : dossier clôturé ou annulé."
                if rec.statut_global in STATUTS_FINAUX
                else "Verrouillé : le technicien visite à domicile ne peut plus être modifié après son passage (régularisation réservée au Responsable SAV / Admin)."
            )
        elif st["domicile_rattrapage"]:
            motif_dom = "Saisie manquante après visite : complétable une seule fois, puis verrouillage immédiat."
        else:
            motif_dom = ""

        if st["atelier_verrouille"]:
            motif_at = (
                "Verrouillé : dossier clôturé ou annulé."
                if rec.statut_global in STATUTS_FINAUX
                else "Verrouillé : le technicien usine / atelier ne peut plus être modifié après la réparation (régularisation réservée au Responsable SAV / Admin)."
            )
        elif st["atelier_rattrapage"]:
            motif_at = "Saisie manquante après réparation : complétable une seule fois, puis verrouillage immédiat."
        else:
            motif_at = ""

        return {
            "domicile_verrouille": st["domicile_verrouille"],
            "domicile_rattrapage": st["domicile_rattrapage"],
            "atelier_verrouille": st["atelier_verrouille"],
            "atelier_rattrapage": st["atelier_rattrapage"],
            "motif_domicile": motif_dom,
            "motif_atelier": motif_at,
        }

    def _changer_statut_in_tx(
        self,
        conn: sqlite3.Connection,
        rec: SAVReclamation,
        nouveau_statut: StatutDossier,
        utilisateur: str,
        role: RoleUtilisateur,
        row_version: int,
        motif: Optional[str] = None,
        commentaire: Optional[str] = None,
        derogation_remise: bool = False,
        id_agent_affecte: Optional[int] = None,
        id_agent_atelier: Optional[int] = None,
        exiger_techniciens: bool = False,
        date_passage_reelle: Optional[datetime] = None,
        exiger_devis_pour_accord: bool = False,
    ) -> None:
        assert rec.id_reclamation is not None
        if rec.row_version != row_version:
            raise OptimisticLockError(
                f"Conflit de modification concurrente sur le dossier {rec.numero_dossier} "
                f"(version attendue {row_version}, version actuelle {rec.row_version})."
            )

        row_u = conn.execute(
            "SELECT * FROM sav_utilisateurs WHERE lower(login) = lower(?)",
            (utilisateur.strip(),),
        ).fetchone()
        user_obj = self._row_to_utilisateur(row_u) if row_u is not None else None
        autorise_reouv = (
            (utilisateur_a_permission(user_obj, "reclamation:reouvrir") or utilisateur_a_permission(user_obj, "reclamation:annuler"))
            if user_obj is not None
            else None
        )
        autorise_annul = utilisateur_a_permission(user_obj, "reclamation:annuler") if user_obj is not None else None

        ok, msg = verifier_transition(
            rec.statut_global,
            nouveau_statut,
            role,
            motif=motif,
            autorise_reouverture=autorise_reouv,
            autorise_annulation=autorise_annul,
        )
        if not ok:
            raise WorkflowError(msg)

        est_payant_db = (
            conn.execute(
                "SELECT 1 FROM sav_reclamation_lignes WHERE id_reclamation = ? "
                "AND type_garantie_retenu IN ('HORS_GARANTIE', 'EXTERNE_PAYANT') LIMIT 1",
                (rec.id_reclamation,),
            ).fetchone()
            is not None
        )

        if nouveau_statut == StatutDossier.ATTENTE_ACCORD_DEVIS and not est_payant_db:
            raise WorkflowError(
                "Transition vers ATTENTE_ACCORD_DEVIS impossible : ce dossier est 100 % SOUS_GARANTIE "
                "(requalifiez d'abord au moins une ligne en HORS_GARANTIE si un devis est nécessaire)."
            )

        if nouveau_statut == StatutDossier.CLOTURE_LIVRE:
            if derogation_remise:
                autorise_derog = (
                    utilisateur_a_permission(user_obj, "remise:derogation")
                    if user_obj is not None
                    else (role in ROLES_DEROGATION)
                )
                if not autorise_derog:
                    raise WorkflowError("Dérogation de remise réservée au Responsable SAV ou Administrateur (RG-30).")
            ok_remise, msg_remise = rec.peut_remettre_article(derogation_responsable=derogation_remise)
            if not ok_remise:
                raise WorkflowError(msg_remise)

        now = datetime.now()
        updates = [
            "statut_global = ?",
            "date_modification = ?",
            "modifie_par = ?",
            "row_version = row_version + 1",
        ]
        params: List[Any] = [nouveau_statut.value, _dt_to_str(now), utilisateur]

        etat_locks = self._etat_verrou_techniciens_in_tx(conn, rec)
        est_reouverture = nouveau_statut in (StatutDossier.PRISE_EN_CHARGE, StatutDossier.OUVERT)
        dom_lock = False if est_reouverture else etat_locks["domicile_verrouille"]
        at_lock = False if est_reouverture else etat_locks["atelier_verrouille"]
        dom_rattrapage = False if est_reouverture else etat_locks["domicile_rattrapage"]
        at_rattrapage = False if est_reouverture else etat_locks["atelier_rattrapage"]

        if dom_lock and id_agent_affecte is not None and id_agent_affecte != rec.id_agent_affecte:
            raise WorkflowError(
                "Le technicien visite à domicile ne peut plus être modifié après son passage."
            )
        if at_lock and id_agent_atelier is not None and id_agent_atelier != rec.id_agent_atelier:
            raise WorkflowError(
                "Le technicien usine / atelier ne peut plus être modifié après la réparation."
            )

        if (
            rec.statut_global == StatutDossier.PRISE_EN_CHARGE
            and nouveau_statut == StatutDossier.RDV_VISITE_PLANIFIE
            and (id_agent_affecte or rec.id_agent_affecte) is None
        ):
            raise WorkflowError(
                "Un technicien visite à domicile doit être affecté pour passer de PRISE_EN_CHARGE à RDV_VISITE_PLANIFIE."
            )

        if exiger_techniciens:
            if (
                nouveau_statut in (StatutDossier.RDV_VISITE_PLANIFIE, StatutDossier.VISITE_EFFECTUEE)
                and (id_agent_affecte or rec.id_agent_affecte) is None
            ):
                raise WorkflowError(
                    f"Un technicien visite à domicile doit être affecté avant de valider {nouveau_statut.value}."
                )
            if nouveau_statut == StatutDossier.REPARE and (id_agent_atelier or rec.id_agent_atelier) is None:
                raise WorkflowError(
                    "Un technicien usine / atelier doit être affecté avant de valider REPARE."
                )

        # Garde retour usine depuis EN_REPARATION / ATTENTE_ACCORD_DEVIS : interdit si déjà en atelier (BR actif)
        if rec.statut_global in (StatutDossier.EN_REPARATION, StatutDossier.ATTENTE_ACCORD_DEVIS) and nouveau_statut in (
            StatutDossier.ENLEVEMENT_PLANIFIE,
            StatutDossier.BON_RETOUR_EMIS,
        ):
            cycle_cur = rec.nb_reouvertures or 0
            br_actif = conn.execute(
                """
                SELECT numero_document FROM sav_documents
                WHERE id_reclamation = ? AND type_document = 'BON_RETOUR' AND cycle_reouverture = ?
                  AND statut_document NOT IN ('ANNULE', 'REFUSE', 'EXPIRE')
                LIMIT 1
                """,
                (rec.id_reclamation, cycle_cur),
            ).fetchone()
            if br_actif is not None:
                raise WorkflowError(
                    f"L'article dispose déjà d'un Bon de Retour actif ({br_actif['numero_document']}) dans ce cycle : "
                    "il est déjà pris en charge à l'usine."
                )

        # Synchronisation du Devis SAV lors de la sortie d'ATTENTE_ACCORD_DEVIS
        devis_a_maj: Optional[Tuple[int, str, StatutDocument]] = None
        if rec.statut_global == StatutDossier.ATTENTE_ACCORD_DEVIS and nouveau_statut in (
            StatutDossier.EN_REPARATION,
            StatutDossier.ENLEVEMENT_PLANIFIE,
            StatutDossier.BON_RETOUR_EMIS,
            StatutDossier.RDV_LIVRAISON_PLANIFIE,
            StatutDossier.CLOTURE_LIVRE,
            StatutDossier.RESTITUTION_SANS_REPARATION,
        ):
            cycle_cur = rec.nb_reouvertures or 0
            row_dev = conn.execute(
                """
                SELECT id_document, numero_document, statut_document
                FROM sav_documents
                WHERE id_reclamation = ? AND type_document = 'DEVIS_SAV' AND cycle_reouverture = ?
                  AND statut_document IN ('EMIS', 'ACCEPTE')
                ORDER BY id_document DESC LIMIT 1
                """,
                (rec.id_reclamation, cycle_cur),
            ).fetchone()
            if nouveau_statut in (
                StatutDossier.EN_REPARATION,
                StatutDossier.ENLEVEMENT_PLANIFIE,
                StatutDossier.BON_RETOUR_EMIS,
                StatutDossier.RDV_LIVRAISON_PLANIFIE,
                StatutDossier.CLOTURE_LIVRE,
            ):
                if row_dev is None and exiger_devis_pour_accord and est_payant_db:
                    raise WorkflowError(
                        "Aucun devis actif n'a été émis pour ce dossier : créez le Devis SAV avant d'enregistrer l'accord client."
                    )
                if row_dev is not None and row_dev["statut_document"] == StatutDocument.EMIS.value:
                    devis_a_maj = (int(row_dev["id_document"]), str(row_dev["numero_document"]), StatutDocument.ACCEPTE)
            elif nouveau_statut == StatutDossier.RESTITUTION_SANS_REPARATION:
                if row_dev is not None and row_dev["statut_document"] == StatutDocument.EMIS.value:
                    devis_a_maj = (int(row_dev["id_document"]), str(row_dev["numero_document"]), StatutDocument.REFUSE)

        if id_agent_affecte is not None and not dom_lock:
            self._verifier_profil_agent_domicile_in_tx(conn, id_agent_affecte)
        if nouveau_statut in (StatutDossier.RDV_VISITE_PLANIFIE, StatutDossier.VISITE_EFFECTUEE):
            self._verifier_profil_agent_domicile_in_tx(
                conn,
                id_agent_affecte if (id_agent_affecte is not None and not dom_lock) else rec.id_agent_affecte,
            )

        notes_rattrapage: List[str] = []
        if (
            rec.statut_global == StatutDossier.ATTENTE_ACCORD_DEVIS
            and nouveau_statut == StatutDossier.EN_REPARATION
            and not est_payant_db
        ):
            notes_rattrapage.append("Sortie sans devis (dossier 100 % sous garantie)")
        if id_agent_affecte is not None and not dom_lock:
            updates.append("id_agent_affecte = ?")
            params.append(id_agent_affecte)
            if dom_rattrapage:
                notes_rattrapage.append(
                    f"Complément a posteriori Tech. domicile = {self._nom_agent_in_tx(conn, id_agent_affecte)}"
                )
        agent_atelier_cible = None if at_lock else id_agent_atelier
        if (
            agent_atelier_cible is None
            and rec.id_agent_atelier is None
            and nouveau_statut in (StatutDossier.BON_RETOUR_EMIS, StatutDossier.RECU_USINE)
        ):
            row_us = conn.execute(
                "SELECT id_agent FROM sav_agents WHERE actif = 1 AND profil_technicien = 'USINE' ORDER BY id_agent LIMIT 1"
            ).fetchone()
            if row_us is not None:
                agent_atelier_cible = int(row_us["id_agent"])
        if agent_atelier_cible is not None:
            updates.append("id_agent_atelier = ?")
            params.append(agent_atelier_cible)
            if at_rattrapage:
                notes_rattrapage.append(
                    f"Complément a posteriori Tech. usine = {self._nom_agent_in_tx(conn, agent_atelier_cible)}"
                )
        if nouveau_statut == StatutDossier.RECU_USINE:
            updates.append("date_reception_usine = ?")
            params.append(_dt_to_str(now))
        elif nouveau_statut == StatutDossier.REPARE:
            updates.append("date_fin_reparation = ?")
            params.append(_dt_to_str(now))
        elif nouveau_statut == StatutDossier.CLOTURE_LIVRE:
            updates.append("date_cloture = ?")
            params.append(_dt_to_str(now))
        elif nouveau_statut == StatutDossier.ANNULE:
            updates.append("motif_annulation = ?")
            params.append(motif)
        elif rec.statut_global in (StatutDossier.CLOTURE_LIVRE, StatutDossier.RDV_LIVRAISON_PLANIFIE) and nouveau_statut in (StatutDossier.PRISE_EN_CHARGE, StatutDossier.OUVERT):
            updates.append("nb_reouvertures = nb_reouvertures + 1")

        params.extend([rec.id_reclamation, row_version])
        cur = conn.execute(
            f"UPDATE sav_reclamations SET {', '.join(updates)} WHERE id_reclamation = ? AND row_version = ?",
            params,
        )
        if cur.rowcount == 0:
            raise OptimisticLockError("Conflit de concurrence détecté lors de la mise à jour.")

        if devis_a_maj is not None:
            dev_id, dev_num, dev_st = devis_a_maj
            if dev_st == StatutDocument.ACCEPTE:
                conn.execute(
                    "UPDATE sav_documents SET statut_document = 'ACCEPTE', row_version = row_version + 1 WHERE id_document = ?",
                    (dev_id,),
                )
                notes_rattrapage.append(f"Devis {dev_num} accepté par le client")
            else:
                conn.execute(
                    """
                    UPDATE sav_documents
                    SET statut_document = 'REFUSE', statut_reglement = 'SANS_OBJET',
                        motif_annulation = COALESCE(NULLIF(?, ''), motif_annulation, 'Refusé / expiré par le client'),
                        row_version = row_version + 1
                    WHERE id_document = ?
                    """,
                    (motif or commentaire or "", dev_id),
                )
                notes_rattrapage.append(f"Devis {dev_num} refusé / expiré")

        conn.execute(
            """
            INSERT INTO sav_historique_statuts (
                id_reclamation, ancien_statut, nouveau_statut, date_changement, utilisateur_action, commentaire_technique
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                rec.id_reclamation,
                rec.statut_global.value,
                nouveau_statut.value,
                _dt_to_str(now),
                utilisateur,
                " | ".join(p for p in [commentaire or motif or "", "; ".join(notes_rattrapage)] if p),
            ),
        )
        if nouveau_statut == StatutDossier.VISITE_EFFECTUEE:
            self._enregistrer_cr_visite_in_tx(
                conn,
                id_reclamation=rec.id_reclamation,
                id_agent=id_agent_affecte if (id_agent_affecte is not None and not dom_lock) else rec.id_agent_affecte,
                statut_rdv=StatutRdv.REALISE,
                constats_rapides=None,
                compte_rendu=None,
                canal_saisie=CanalSaisie.DESKTOP,
                date_passage_reelle=date_passage_reelle or now,
            )

        rec.statut_global = nouveau_statut
        rec.row_version = row_version + 1
        if id_agent_affecte is not None and not dom_lock:
            rec.id_agent_affecte = id_agent_affecte
        if agent_atelier_cible is not None:
            rec.id_agent_atelier = agent_atelier_cible

    def changer_statut(
        self,
        id_reclamation: int,
        nouveau_statut: StatutDossier,
        utilisateur: str,
        role: RoleUtilisateur,
        row_version: int,
        motif: Optional[str] = None,
        commentaire: Optional[str] = None,
        derogation_remise: bool = False,
        id_agent_affecte: Optional[int] = None,
        id_agent_atelier: Optional[int] = None,
        exiger_techniciens: bool = False,
        date_passage_reelle: Optional[datetime] = None,
        exiger_devis_pour_accord: bool = False,
    ) -> SAVReclamation:
        """
        Fait évoluer le statut d'un dossier avec :
          - contrôle optimiste `row_version` (§1.5),
          - validation `verifier_transition()` (RG-22, RG-24, RG-25),
          - verrou de remise `RG-30` avant `CLOTURE_LIVRE`,
          - journalisation dans `sav_historique_statuts`.
        """
        rec = self.get_reclamation(id_reclamation)
        if rec is None:
            raise WorkflowError(f"Dossier SAV introuvable : {id_reclamation}")

        with self._connection() as conn:
            self._changer_statut_in_tx(
                conn,
                rec,
                nouveau_statut=nouveau_statut,
                utilisateur=utilisateur,
                role=role,
                row_version=row_version,
                motif=motif,
                commentaire=commentaire,
                derogation_remise=derogation_remise,
                id_agent_affecte=id_agent_affecte,
                id_agent_atelier=id_agent_atelier,
                exiger_techniciens=exiger_techniciens,
                date_passage_reelle=date_passage_reelle,
                exiger_devis_pour_accord=exiger_devis_pour_accord,
            )
        return self.get_reclamation(id_reclamation)  # type: ignore[return-value]

    def cloturer_rapide(
        self,
        id_reclamation: int,
        utilisateur: str,
        role: RoleUtilisateur,
        row_version: int,
        *,
        commentaire: Optional[str] = None,
        chauffeur: Optional[str] = None,
        camion: Optional[str] = None,
        derogation_remise: bool = False,
        motif: Optional[str] = None,
        id_agent_affecte: Optional[int] = None,
        id_agent_atelier: Optional[int] = None,
        emettre_bl: bool = True,
    ) -> Tuple[SAVReclamation, Optional[SAVDocument]]:
        """
        Clôture rapide en 1 étape (Option C) :
          - Enchaîne atomiquement les transitions techniques minimales jusqu'à `CLOTURE_LIVRE`
            (traçabilité complète dans `sav_historique_statuts` pour les KPIs).
          - Applique strictement le contrôle optimiste `row_version` et le verrou de règlement `RG-30`
            (rollback complet si `RG-30` bloque).
          - Émet (ou met à jour) le Bon de Livraison `BL-SAV-` si `emettre_bl=True`.
        """
        rec = self.get_reclamation(id_reclamation)
        if rec is None:
            raise WorkflowError(f"Dossier SAV introuvable : {id_reclamation}")
        if rec.statut_global in (StatutDossier.CLOTURE_LIVRE, StatutDossier.ANNULE):
            raise WorkflowError(f"Le dossier {rec.numero_dossier} est déjà en statut final ({rec.statut_global.value}).")

        cur = rec.statut_global
        if cur in (StatutDossier.OUVERT, StatutDossier.PRISE_EN_CHARGE):
            has_dom_agent = (id_agent_affecte or rec.id_agent_affecte) is not None
            if rec.mode_intervention == ModeIntervention.RETOUR_USINE or not has_dom_agent:
                etapes = [StatutDossier.BON_RETOUR_EMIS, StatutDossier.RECU_USINE, StatutDossier.CLOTURE_LIVRE]
            else:
                etapes = [StatutDossier.RDV_VISITE_PLANIFIE, StatutDossier.CLOTURE_LIVRE]
        elif cur == StatutDossier.ENLEVEMENT_PLANIFIE:
            etapes = [StatutDossier.BON_RETOUR_EMIS, StatutDossier.RECU_USINE, StatutDossier.CLOTURE_LIVRE]
        elif cur == StatutDossier.BON_RETOUR_EMIS:
            etapes = [StatutDossier.RECU_USINE, StatutDossier.CLOTURE_LIVRE]
        elif cur in (StatutDossier.EN_DIAGNOSTIC, StatutDossier.ATTENTE_PIECES):
            etapes = [StatutDossier.EN_REPARATION, StatutDossier.REPARE, StatutDossier.CLOTURE_LIVRE]
        elif cur == StatutDossier.EN_REPARATION:
            etapes = [StatutDossier.REPARE, StatutDossier.CLOTURE_LIVRE]
        else:
            etapes = [StatutDossier.CLOTURE_LIVRE]

        with self._connection() as conn:
            cur_rv = row_version
            for idx, st_cible in enumerate(etapes):
                est_final = idx == len(etapes) - 1
                self._changer_statut_in_tx(
                    conn,
                    rec,
                    nouveau_statut=st_cible,
                    utilisateur=utilisateur,
                    role=role,
                    row_version=cur_rv,
                    motif=motif if est_final else None,
                    commentaire=(
                        (commentaire or "Clôture rapide 1-clic")
                        if est_final
                        else "Transition automatique (clôture rapide 1-clic)"
                    ),
                    derogation_remise=derogation_remise if est_final else False,
                    id_agent_affecte=id_agent_affecte if idx == 0 else None,
                    id_agent_atelier=id_agent_atelier if idx == 0 else None,
                )
                cur_rv = rec.row_version

        rec_maj = self.get_reclamation(id_reclamation)
        assert rec_maj is not None
        doc_bl: Optional[SAVDocument] = None
        if emettre_bl:
            ch = (chauffeur or "").strip() or None
            cm = (camion or "").strip() or None
            doc_bl = self.get_document_actif(id_reclamation, TypeDocument.BL_REPARATION)
            if doc_bl is None:
                lignes_bl: List[SAVLigneChiffrage] = []
                timbre_bl = ZERO_TND
                devis_actifs = [
                    d
                    for d in rec_maj.documents
                    if d.type_document == TypeDocument.DEVIS_SAV
                    and d.statut_document not in STATUTS_DOCUMENT_INACTIFS
                    and d.lignes
                ]
                if devis_actifs:
                    dernier_dev = devis_actifs[-1]
                    timbre_bl = dernier_dev.droit_timbre
                    lignes_bl = [
                        SAVLigneChiffrage(
                            type_prestation=l.type_prestation,
                            designation_prestation=l.designation_prestation,
                            code_piece_erp=l.code_piece_erp,
                            quantite=l.quantite,
                            prix_unitaire_ht=l.prix_unitaire_ht,
                            remise_pct=l.remise_pct,
                            taux_fodec=l.taux_fodec,
                            taux_tva=l.taux_tva,
                            cout_revient=l.cout_revient,
                        )
                        for l in dernier_dev.lignes
                    ]
                doc_bl = self.creer_document(
                    SAVDocument(
                        id_reclamation=id_reclamation,
                        type_document=TypeDocument.BL_REPARATION,
                        numero_document="",
                        droit_timbre=timbre_bl,
                        chauffeur=ch,
                        camion=cm,
                        lignes=lignes_bl,
                    ),
                    utilisateur=utilisateur,
                )
            elif (ch is not None or cm is not None) and doc_bl.id_document is not None:
                if (ch or "") != (doc_bl.chauffeur or "") or (cm or "") != (doc_bl.camion or ""):
                    self.maj_transport_document(doc_bl.id_document, ch or doc_bl.chauffeur, cm or doc_bl.camion)
                    doc_bl = self.get_document_actif(id_reclamation, TypeDocument.BL_REPARATION) or doc_bl
            rec_maj = self.get_reclamation(id_reclamation) or rec_maj
        return rec_maj, doc_bl

    def regulariser_dossier(
        self,
        id_reclamation: int,
        utilisateur: str,
        role: RoleUtilisateur,
        row_version: int,
        motif: Optional[str] = None,
        lignes_maj: Optional[List[Dict[str, Any]]] = None,
        doc_transport_maj: Optional[Dict[str, Any]] = None,
        id_agent_affecte: Optional[int] = None,
        id_agent_atelier: Optional[int] = None,
        debloquer_techniciens: bool = False,
        date_passage_reelle: Optional[datetime] = None,
    ) -> SAVReclamation:
        """
        Régularisation / complément tracé des saisies manquantes sans changer le statut du dossier :
          - Complément de `description_panne` / `diagnostic_technique` sur les lignes d'articles.
          - Complément de `chauffeur` / `camion` sur un document actif (BE-/BR- avant réception usine,
            ou après réception usine uniquement par Responsable SAV / Admin avec motif écrit).
          - Complément unique (write-once) d'un technicien domicile ou usine resté vide.
          - Déblocage exceptionnel d'un technicien déjà verrouillé réservé à Responsable SAV / Admin
            avec motif écrit obligatoire.
        Toute modification est auditée dans `sav_historique_statuts` avec incrément de `row_version`.
        """
        rec = self.get_reclamation(id_reclamation)
        if rec is None:
            raise WorkflowError(f"Dossier SAV introuvable : {id_reclamation}")
        if rec.statut_global == StatutDossier.ANNULE:
            raise WorkflowError(
                f"Impossible de régulariser un dossier {rec.statut_global.value} (annulé)."
            )
        if rec.row_version != row_version:
            raise OptimisticLockError(
                f"Conflit de modification concurrente sur le dossier {rec.numero_dossier} "
                f"(version attendue {row_version}, version actuelle {rec.row_version})."
            )

        motif_clean = (motif or "").strip()

        with self._connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row_u = conn.execute(
                "SELECT * FROM sav_utilisateurs WHERE lower(login) = lower(?)",
                (utilisateur.strip(),),
            ).fetchone()
            user_obj = self._row_to_utilisateur(row_u) if row_u is not None else None
            autorise_deblocage = (
                (
                    utilisateur_a_permission(user_obj, "remise:derogation")
                    or utilisateur_a_permission(user_obj, "reclamation:reouvrir")
                    or utilisateur_a_permission(user_obj, "reclamation:annuler")
                )
                if user_obj is not None
                else (role in ROLES_DEROGATION)
            )
            if rec.statut_global == StatutDossier.CLOTURE_LIVRE:
                if not autorise_deblocage:
                    raise WorkflowError(
                        "Seul un Responsable SAV ou Administrateur peut régulariser un dossier clôturé (RG-24)."
                    )
                if not motif_clean:
                    raise WorkflowError(
                        "Un motif écrit est obligatoire pour régulariser un dossier déjà clôturé/livré."
                    )

            etat_locks = self._etat_verrou_techniciens_in_tx(conn, rec)
            changes: List[str] = []
            rec_updates: List[str] = []
            rec_params: List[Any] = []

            # 1. Technicien visite à domicile
            if id_agent_affecte is not None and id_agent_affecte != rec.id_agent_affecte:
                self._verifier_profil_agent_domicile_in_tx(conn, id_agent_affecte)
                old_nom = self._nom_agent_in_tx(conn, rec.id_agent_affecte)
                new_nom = self._nom_agent_in_tx(conn, id_agent_affecte)
                if etat_locks["domicile_verrouille"]:
                    if not (debloquer_techniciens and autorise_deblocage):
                        raise WorkflowError(
                            "Le technicien visite à domicile est verrouillé : seul un Responsable SAV ou Administrateur peut le régulariser."
                        )
                    if not motif_clean:
                        raise WorkflowError(
                            "Un motif écrit est obligatoire pour régulariser un technicien visite à domicile verrouillé."
                        )
                    changes.append(f"Déblocage Tech. domicile : {old_nom} -> {new_nom}")
                elif etat_locks["domicile_rattrapage"]:
                    changes.append(f"Complément a posteriori Tech. domicile : {new_nom}")
                else:
                    changes.append(f"Tech. domicile : {old_nom} -> {new_nom}")
                rec_updates.append("id_agent_affecte = ?")
                rec_params.append(id_agent_affecte)

            # 2. Technicien usine / atelier
            if id_agent_atelier is not None and id_agent_atelier != rec.id_agent_atelier:
                old_nom = self._nom_agent_in_tx(conn, rec.id_agent_atelier)
                new_nom = self._nom_agent_in_tx(conn, id_agent_atelier)
                if etat_locks["atelier_verrouille"]:
                    if not (debloquer_techniciens and autorise_deblocage):
                        raise WorkflowError(
                            "Le technicien usine / atelier est verrouillé : seul un Responsable SAV ou Administrateur peut le régulariser."
                        )
                    if not motif_clean:
                        raise WorkflowError(
                            "Un motif écrit est obligatoire pour régulariser un technicien usine / atelier verrouillé."
                        )
                    changes.append(f"Déblocage Tech. usine : {old_nom} -> {new_nom}")
                elif etat_locks["atelier_rattrapage"]:
                    changes.append(f"Complément a posteriori Tech. usine : {new_nom}")
                else:
                    changes.append(f"Tech. usine : {old_nom} -> {new_nom}")
                rec_updates.append("id_agent_atelier = ?")
                rec_params.append(id_agent_atelier)

            # 3. Lignes d'articles (panne / diagnostic)
            if lignes_maj:
                lignes_by_id = {l.id_ligne: l for l in rec.lignes if l.id_ligne is not None}
                for item in lignes_maj:
                    lid = int(item["id_ligne"])
                    ligne = lignes_by_id.get(lid)
                    if ligne is None:
                        raise WorkflowError(f"Ligne SAV introuvable sur ce dossier : {lid}")
                    l_updates: List[str] = []
                    l_params: List[Any] = []
                    if "description_panne" in item:
                        new_panne = (item["description_panne"] or "").strip()
                        if new_panne != (ligne.description_panne or "").strip():
                            l_updates.append("description_panne = ?")
                            l_params.append(new_panne)
                            changes.append(f"Panne mise à jour ({ligne.designation})")
                    if "diagnostic_technique" in item:
                        new_diag = (item["diagnostic_technique"] or "").strip() or None
                        old_diag = (ligne.diagnostic_technique or "").strip() or None
                        if new_diag != old_diag:
                            l_updates.append("diagnostic_technique = ?")
                            l_params.append(new_diag)
                            changes.append(f"Diagnostic mis à jour ({ligne.designation})")
                    if "fournisseur" in item:
                        new_fourn = (item["fournisseur"] or "").strip()
                        old_fourn = (ligne.fournisseur or "").strip()
                        if new_fourn != old_fourn:
                            l_updates.append("fournisseur = ?")
                            l_params.append(new_fourn)
                            if ligne.id_article_ext is not None:
                                conn.execute(
                                    "UPDATE sav_articles_externes SET marque_fournisseur = ? WHERE id_article_ext = ?",
                                    (new_fourn, ligne.id_article_ext),
                                )
                            changes.append(
                                f"Fournisseur ({ligne.designation}) : {old_fourn or '-'} -> {new_fourn or '-'}"
                            )
                    if "type_garantie_retenu" in item and item["type_garantie_retenu"] is not None:
                        raw_gar = item["type_garantie_retenu"]
                        new_gar = raw_gar if isinstance(raw_gar, TypeGarantie) else TypeGarantie(str(raw_gar))
                        if new_gar != ligne.type_garantie_retenu:
                            if ligne.type_ligne == TypeLigne.ARTICLE_EXTERNE:
                                raise WorkflowError(
                                    f"Un article externe ({ligne.designation}) reste obligatoirement EXTERNE_PAYANT."
                                )
                            if new_gar == TypeGarantie.EXTERNE_PAYANT:
                                raise WorkflowError(
                                    "Un article ERP doit être qualifié SOUS_GARANTIE ou HORS_GARANTIE."
                                )
                            if new_gar == TypeGarantie.SOUS_GARANTIE:
                                if not autorise_deblocage:
                                    raise WorkflowError(
                                        "Passer une ligne en SOUS_GARANTIE par dérogation est réservé au Responsable SAV ou Admin (RG-20)."
                                    )
                                if not motif_clean:
                                    raise WorkflowError(
                                        "Un motif écrit est obligatoire pour une dérogation de garantie (RG-20)."
                                    )
                                l_updates.extend([
                                    "type_garantie_retenu = ?",
                                    "derogation = 1",
                                    "motif_derogation = ?",
                                    "derogation_validee_par = ?",
                                    "date_derogation = ?",
                                ])
                                l_params.extend([new_gar.value, motif_clean, utilisateur, _dt_to_str(datetime.now())])
                            else:
                                l_updates.extend([
                                    "type_garantie_retenu = ?",
                                    "derogation = 0",
                                    "motif_derogation = NULL",
                                    "derogation_validee_par = NULL",
                                    "date_derogation = NULL",
                                ])
                                l_params.append(new_gar.value)
                            changes.append(
                                f"Garantie ({ligne.designation}) : {ligne.type_garantie_retenu.value} -> {new_gar.value}"
                            )
                    if l_updates:
                        l_params.append(lid)
                        conn.execute(
                            f"UPDATE sav_reclamation_lignes SET {', '.join(l_updates)} WHERE id_ligne = ?",
                            l_params,
                        )

            # 4. Transport sur document actif (chauffeur / camion)
            if doc_transport_maj:
                doc_id = int(doc_transport_maj["id_document"])
                doc_row = conn.execute(
                    "SELECT id_document, id_reclamation, type_document, numero_document, statut_document, chauffeur, camion "
                    "FROM sav_documents WHERE id_document = ?",
                    (doc_id,),
                ).fetchone()
                if doc_row is None or int(doc_row["id_reclamation"]) != id_reclamation:
                    raise WorkflowError(f"Document SAV introuvable sur ce dossier : {doc_id}")
                if StatutDocument(doc_row["statut_document"]) in STATUTS_DOCUMENT_INACTIFS:
                    raise WorkflowError("Impossible de modifier le transport d'un document inactif ou annulé.")

                new_chauf = (doc_transport_maj.get("chauffeur") or "").strip() or None
                new_cam = (doc_transport_maj.get("camion") or "").strip() or None
                old_chauf = (doc_row["chauffeur"] or "").strip() or None
                old_cam = (doc_row["camion"] or "").strip() or None

                if new_chauf != old_chauf or new_cam != old_cam:
                    statuts_avant_usine = {
                        StatutDossier.OUVERT,
                        StatutDossier.RDV_VISITE_PLANIFIE,
                        StatutDossier.VISITE_EFFECTUEE,
                        StatutDossier.ENLEVEMENT_PLANIFIE,
                        StatutDossier.BON_RETOUR_EMIS,
                    }
                    if (
                        doc_row["type_document"] in (TypeDocument.BON_ENLEVEMENT.value, TypeDocument.BON_RETOUR.value)
                        and rec.statut_global not in statuts_avant_usine
                    ):
                        if not autorise_deblocage:
                            raise WorkflowError(
                                "Le matériel est déjà réceptionné en usine : seul un Responsable SAV ou Admin peut régulariser le transport."
                            )
                        if not motif_clean:
                            raise WorkflowError(
                                "Un motif écrit est obligatoire pour corriger le transport après réception en usine."
                            )
                    conn.execute(
                        "UPDATE sav_documents SET chauffeur = ?, camion = ?, row_version = row_version + 1 WHERE id_document = ?",
                        (new_chauf, new_cam, doc_id),
                    )
                    changes.append(
                        f"Transport {doc_row['numero_document']} : "
                        f"chauffeur={new_chauf or '-'}, camion={new_cam or '-'}"
                    )

            # 5. Date réelle de passage du technicien (visite à domicile)
            if date_passage_reelle is not None:
                rdv_vis = conn.execute(
                    "SELECT id_rdv, date_passage_reelle FROM sav_rendez_vous "
                    "WHERE id_reclamation = ? AND type_rdv = 'VISITE' ORDER BY id_rdv DESC LIMIT 1",
                    (id_reclamation,),
                ).fetchone()
                new_dt_str = _dt_to_str(date_passage_reelle)
                old_dt_str = rdv_vis["date_passage_reelle"] if rdv_vis else None
                if new_dt_str != old_dt_str:
                    if rdv_vis is not None:
                        conn.execute(
                            "UPDATE sav_rendez_vous SET date_passage_reelle = ? WHERE id_rdv = ?",
                            (new_dt_str, int(rdv_vis["id_rdv"])),
                        )
                    else:
                        conn.execute(
                            """
                            INSERT INTO sav_rendez_vous (
                                id_reclamation, type_rdv, date_debut, date_passage_reelle,
                                id_agent, adresse, statut_rdv, constats_rapides, canal_saisie
                            ) VALUES (?, 'VISITE', ?, ?, ?, ?, 'REALISE', '[]', 'DESKTOP')
                            """,
                            (
                                id_reclamation,
                                new_dt_str,
                                new_dt_str,
                                id_agent_affecte or rec.id_agent_affecte,
                                rec.adresse_intervention or rec.client.adresse,
                            ),
                        )
                    changes.append(
                        f"Date réelle de passage visite : {date_passage_reelle.strftime('%d/%m/%Y %H:%M')}"
                    )

            if not changes:
                return rec

            now = datetime.now()
            rec_updates.extend(["date_modification = ?", "modifie_par = ?", "row_version = row_version + 1"])
            rec_params.extend([_dt_to_str(now), utilisateur, id_reclamation, row_version])
            cur = conn.execute(
                f"UPDATE sav_reclamations SET {', '.join(rec_updates)} WHERE id_reclamation = ? AND row_version = ?",
                rec_params,
            )
            if cur.rowcount == 0:
                raise OptimisticLockError("Conflit de concurrence détecté lors de la régularisation.")

            commentaire_audit = "Régularisation : " + " ; ".join(changes)
            if motif_clean:
                commentaire_audit += f" | Motif : {motif_clean}"
            conn.execute(
                """
                INSERT INTO sav_historique_statuts (
                    id_reclamation, ancien_statut, nouveau_statut, date_changement, utilisateur_action, commentaire_technique
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    id_reclamation,
                    rec.statut_global.value,
                    rec.statut_global.value,
                    _dt_to_str(now),
                    utilisateur,
                    commentaire_audit,
                ),
            )

        return self.get_reclamation(id_reclamation)  # type: ignore[return-value]

    # -------------------------------------------------------------------------
    # DOCUMENTS, RÈGLEMENTS, RDV & PIÈCES JOINTES
    # -------------------------------------------------------------------------

    # -------------------------------------------------------------------------
    # GARDE D'ÉMISSION DOCUMENTAIRE : aucun document n'est créé « avant le temps »
    # -------------------------------------------------------------------------

    def _controler_emission_document(
        self,
        conn: sqlite3.Connection,
        id_reclamation: int,
        type_document: TypeDocument,
        *,
        statut_simule: Optional[StatutDossier] = None,
        pour_revision: bool = False,
    ) -> sqlite3.Row:
        """
        Vérifie qu'un document de ce type peut être créé MAINTENANT pour ce dossier :
          - le dossier existe et son statut (réel, ou `statut_simule` pour un contrôle préalable à une
            transition) se situe dans la fenêtre d'émission du document (`STATUTS_EMISSION_DOCUMENT`),
          - aucun document actif du même type n'existe déjà dans le cycle courant (hors révision de devis),
          - un devis n'est émis que pour un dossier comportant au moins une ligne payante.
        Retourne la ligne du dossier ; lève `WorkflowError` sinon. À appeler dans la transaction d'écriture.
        """
        dossier = conn.execute(
            "SELECT id_reclamation, id_site, statut_global, nb_reouvertures FROM sav_reclamations WHERE id_reclamation = ?",
            (id_reclamation,),
        ).fetchone()
        if dossier is None:
            raise WorkflowError(f"Dossier SAV introuvable : {id_reclamation}")
        statut = statut_simule or StatutDossier(dossier["statut_global"])
        cycle = int(dossier["nb_reouvertures"] or 0)

        # Les statuts inactifs proviennent de constantes d'énumération (jamais d'une saisie utilisateur).
        inactifs_sql = ", ".join(f"'{s.value}'" for s in STATUTS_DOCUMENT_INACTIFS)
        actifs = conn.execute(
            "SELECT numero_document FROM sav_documents "
            "WHERE id_reclamation = ? AND type_document = ? AND cycle_reouverture = ? "
            f"AND statut_document NOT IN ({inactifs_sql}) ORDER BY id_document",
            (id_reclamation, type_document.value, cycle),
        ).fetchall()
        payant = conn.execute(
            "SELECT 1 FROM sav_reclamation_lignes WHERE id_reclamation = ? "
            "AND type_garantie_retenu IN ('HORS_GARANTIE', 'EXTERNE_PAYANT') LIMIT 1",
            (id_reclamation,),
        ).fetchone() is not None

        ok, msg = verifier_creation_document(
            type_document,
            statut,
            nb_documents_actifs=len(actifs),
            numero_actif=actifs[0]["numero_document"] if actifs else None,
            pour_revision=pour_revision,
            dossier_payant=payant,
        )
        if not ok:
            raise WorkflowError(msg)
        return dossier

    def peut_creer_document(
        self,
        id_reclamation: int,
        type_document: TypeDocument,
        statut_simule: Optional[StatutDossier] = None,
        pour_revision: bool = False,
    ) -> Tuple[bool, str]:
        """Contrôle SANS écriture (pré-vol UI) : `(True, …)` si le document peut être émis maintenant."""
        try:
            with self._connection() as conn:
                self._controler_emission_document(
                    conn, id_reclamation, type_document, statut_simule=statut_simule, pour_revision=pour_revision
                )
        except WorkflowError as exc:
            return False, str(exc)
        return True, "Émission autorisée."

    def get_document_actif(self, id_reclamation: int, type_document: TypeDocument) -> Optional[SAVDocument]:
        """Document actif du type demandé dans le cycle courant du dossier (pour réimpression sans doublon)."""
        inactifs_sql = ", ".join(f"'{s.value}'" for s in STATUTS_DOCUMENT_INACTIFS)
        with self._connection() as conn:
            dossier = conn.execute(
                "SELECT nb_reouvertures FROM sav_reclamations WHERE id_reclamation = ?", (id_reclamation,)
            ).fetchone()
            if dossier is None:
                return None
            row = conn.execute(
                "SELECT id_document FROM sav_documents "
                "WHERE id_reclamation = ? AND type_document = ? AND cycle_reouverture = ? "
                f"AND statut_document NOT IN ({inactifs_sql}) ORDER BY id_document DESC LIMIT 1",
                (id_reclamation, type_document.value, int(dossier["nb_reouvertures"] or 0)),
            ).fetchone()
        return self.get_document(int(row["id_document"])) if row else None

    def get_dernier_document_historique(self, id_reclamation: int, type_document: TypeDocument) -> Optional[SAVDocument]:
        """Dernier document non annulé du type demandé dans l'historique du dossier (tous cycles confondus)."""
        inactifs_sql = ", ".join(f"'{s.value}'" for s in STATUTS_DOCUMENT_INACTIFS)
        with self._connection() as conn:
            row = conn.execute(
                "SELECT id_document FROM sav_documents "
                "WHERE id_reclamation = ? AND type_document = ? "
                f"AND statut_document NOT IN ({inactifs_sql}) ORDER BY id_document DESC LIMIT 1",
                (id_reclamation, type_document.value),
            ).fetchone()
        return self.get_document(int(row["id_document"])) if row else None

    def _creer_document_in_tx(
        self,
        conn: sqlite3.Connection,
        doc: SAVDocument,
        utilisateur: str,
        *,
        revision: bool = False,
    ) -> SAVDocument:
        """Contrôles d'émission + numérotation + insertion, dans la transaction d'écriture déjà ouverte."""
        libelle = LIBELLES_DOCUMENT[doc.type_document]
        dossier = self._controler_emission_document(
            conn, doc.id_reclamation, doc.type_document, pour_revision=revision
        )

        if doc.numero_document:
            raise WorkflowError("Le numéro de document est attribué automatiquement par le système (RG-33).")
        if not revision and (doc.version != 1 or doc.id_document_remplace is not None):
            raise WorkflowError(
                "Une nouvelle version de devis se crée uniquement via `creer_nouvelle_version_devis` (RG-27)."
            )
        if doc.type_document in (TypeDocument.FICHE_PRISE_EN_CHARGE, TypeDocument.BON_ENLEVEMENT, TypeDocument.BON_RETOUR) and doc.lignes:
            raise WorkflowError(f"Le {libelle} ne porte aucun chiffrage.")
        if doc.type_document == TypeDocument.DEVIS_SAV and not doc.lignes:
            raise WorkflowError("Un devis SAV doit comporter au moins une ligne chiffrée (RG-27, RG-28).")
        if doc.droit_timbre < ZERO_TND:
            raise WorkflowError("Le droit de timbre ne peut pas être négatif (RG-28).")
        for lg in doc.lignes:
            if lg.quantite <= Decimal("0"):
                raise WorkflowError(f"Quantité invalide sur « {lg.designation_prestation} » : elle doit être > 0.")
            if lg.prix_unitaire_ht < ZERO_TND:
                raise WorkflowError(f"Prix unitaire négatif sur « {lg.designation_prestation} » (RG-28).")
            if not (Decimal("0") <= lg.remise_pct <= Decimal("100")):
                raise WorkflowError(f"Remise hors plage 0–100 % sur « {lg.designation_prestation} ».")
            if not (Decimal("0") <= lg.taux_tva <= Decimal("100")) or not (Decimal("0") <= lg.taux_fodec <= Decimal("100")):
                raise WorkflowError(f"Taux de TVA / FODEC hors plage 0–100 % sur « {lg.designation_prestation} ».")

        # Les montants ne sont JAMAIS saisis à la main (RG-28) : recalculés depuis les lignes, sinon nuls.
        if doc.lignes:
            doc.recalculer_totaux()
        else:
            doc.droit_timbre = ZERO_TND
            doc.montant_ht = doc.montant_fodec = doc.montant_tva = doc.montant_ttc = ZERO_TND
        if doc.type_document == TypeDocument.DEVIS_SAV and doc.montant_ttc <= ZERO_TND:
            raise WorkflowError("Le montant TTC du devis doit être strictement positif (RG-28).")

        # Un document neuf est toujours « émis » à l'heure serveur, sans règlement, sur le site du dossier.
        doc.id_site = int(dossier["id_site"])
        doc.statut_document = StatutDocument.EMIS
        doc.date_emission = datetime.now().replace(microsecond=0)
        doc.reglements = []
        doc.recalculer_statut_reglement()
        cycle = int(dossier["nb_reouvertures"] or 0)

        doc.numero_document = self._next_sequence_in_tx(
            conn, DOCUMENT_PREFIXES[doc.type_document], id_site=doc.id_site
        )
        cur = conn.execute(
            """
            INSERT INTO sav_documents (
                id_reclamation, id_site, type_document, numero_document, version, id_document_remplace,
                date_emission, date_validite, date_retour_previsionnelle,
                droit_timbre, montant_ht, montant_fodec, montant_tva, montant_ttc,
                statut_document, statut_reglement, motif_annulation,
                chemin_pdf, signature_client_chemin, chauffeur, camion, canal_emission, row_version,
                cycle_reouverture
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
            """,
            (
                doc.id_reclamation,
                doc.id_site,
                doc.type_document.value,
                doc.numero_document,
                doc.version,
                doc.id_document_remplace,
                _dt_to_str(doc.date_emission),
                _date_to_str(doc.date_validite),
                _date_to_str(doc.date_retour_previsionnelle),
                str(doc.droit_timbre),
                str(doc.montant_ht),
                str(doc.montant_fodec),
                str(doc.montant_tva),
                str(doc.montant_ttc),
                doc.statut_document.value,
                doc.statut_reglement.value,
                doc.motif_annulation,
                doc.chemin_pdf,
                doc.signature_client_chemin,
                doc.chauffeur,
                doc.camion,
                doc.canal_emission.value,
                cycle,
            ),
        )
        doc.id_document = _last_id(cur)
        doc.row_version = 1

        for ligne in doc.lignes:
            c_l = conn.execute(
                """
                INSERT INTO sav_lignes_chiffrage (
                    id_document, type_prestation, designation_prestation, code_piece_erp,
                    quantite, prix_unitaire_ht, remise_pct, taux_fodec, taux_tva, cout_revient
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    doc.id_document,
                    ligne.type_prestation.value,
                    ligne.designation_prestation,
                    ligne.code_piece_erp,
                    str(ligne.quantite),
                    str(ligne.prix_unitaire_ht),
                    str(ligne.remise_pct),
                    str(ligne.taux_fodec),
                    str(ligne.taux_tva),
                    str(ligne.cout_revient) if ligne.cout_revient is not None else None,
                ),
            )
            ligne.id_ligne_chiffrage = _last_id(c_l)
            ligne.id_document = doc.id_document
        return doc

    def creer_document(self, doc: SAVDocument, utilisateur: str) -> SAVDocument:
        """
        Crée un document SAV numéroté atomiquement (RG-27, RG-28, RG-33), uniquement si le dossier a atteint
        l'étape du workflow correspondante (`STATUTS_EMISSION_DOCUMENT`) et sans doublon actif dans le cycle.
        Contrôles et écriture partagent une même transaction `BEGIN IMMEDIATE` : deux postes ne peuvent pas
        émettre simultanément le même document, et aucun numéro n'est consommé si un contrôle échoue.
        """
        with self._connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            return self._creer_document_in_tx(conn, doc, utilisateur)

    def maj_chemin_pdf_document(self, id_document: int, chemin_pdf: str) -> None:
        with self._connection() as conn:
            conn.execute(
                "UPDATE sav_documents SET chemin_pdf = ?, row_version = row_version + 1 WHERE id_document = ?",
                (chemin_pdf, id_document),
            )

    def maj_transport_document(
        self, id_document: int, chauffeur: Optional[str], camion: Optional[str]
    ) -> None:
        """Met à jour le chauffeur et le camion sur un document SAV existant (BE-, BR-, BL-SAV-)."""
        ch = (chauffeur or "").strip() or None
        cm = (camion or "").strip() or None
        with self._connection() as conn:
            conn.execute(
                "UPDATE sav_documents SET chauffeur = ?, camion = ?, row_version = row_version + 1 WHERE id_document = ?",
                (ch, cm, id_document),
            )

    def maj_document_terrain(
        self,
        id_document: int,
        *,
        signature_client_chemin: Optional[str] = None,
        chauffeur: Optional[str] = None,
        camion: Optional[str] = None,
        chemin_pdf: Optional[str] = None,
    ) -> Optional[SAVDocument]:
        """Met à jour la signature client, le transport ou le chemin PDF d'un document actif (BE-/BR-/BL-SAV-)."""
        updates: List[str] = []
        params: List[Any] = []
        if signature_client_chemin is not None:
            updates.append("signature_client_chemin = ?")
            params.append(signature_client_chemin)
        if chauffeur is not None:
            updates.append("chauffeur = ?")
            params.append(chauffeur)
        if camion is not None:
            updates.append("camion = ?")
            params.append(camion)
        if chemin_pdf is not None:
            updates.append("chemin_pdf = ?")
            params.append(chemin_pdf)
        if not updates:
            return self.get_document(id_document)
        updates.append("row_version = row_version + 1")
        params.append(id_document)
        with self._connection() as conn:
            conn.execute(
                f"UPDATE sav_documents SET {', '.join(updates)} WHERE id_document = ?",
                params,
            )
        return self.get_document(id_document)

    def get_document(self, id_document: int) -> Optional[SAVDocument]:
        """Charge un document SAV avec ses lignes chiffrées et ses règlements."""
        with self._connection() as conn:
            dr = conn.execute("SELECT * FROM sav_documents WHERE id_document = ?", (id_document,)).fetchone()
            if not dr:
                return None
            ch_rows = conn.execute(
                "SELECT * FROM sav_lignes_chiffrage WHERE id_document = ? ORDER BY id_ligne_chiffrage",
                (id_document,),
            ).fetchall()
            reg_rows = conn.execute(
                "SELECT * FROM sav_reglements WHERE id_document = ? ORDER BY date_reglement",
                (id_document,),
            ).fetchall()
        lignes = [
            SAVLigneChiffrage(
                id_ligne_chiffrage=cr["id_ligne_chiffrage"],
                id_document=cr["id_document"],
                type_prestation=TypePrestation(cr["type_prestation"]),
                designation_prestation=cr["designation_prestation"],
                code_piece_erp=cr["code_piece_erp"],
                quantite=to_decimal(cr["quantite"], "0.001"),
                prix_unitaire_ht=to_tnd(cr["prix_unitaire_ht"]),
                remise_pct=to_decimal(cr["remise_pct"], "0.01"),
                taux_fodec=to_decimal(cr["taux_fodec"], "0.01") if "taux_fodec" in cr.keys() else Decimal("0.00"),
                taux_tva=to_decimal(cr["taux_tva"], "0.01"),
                cout_revient=to_tnd(cr["cout_revient"]) if cr["cout_revient"] is not None else None,
            )
            for cr in ch_rows
        ]
        regs = [
            SAVReglement(
                id_reglement=rgr["id_reglement"],
                id_document=rgr["id_document"],
                date_reglement=_parse_dt(rgr["date_reglement"]) or datetime.now(),
                montant=to_tnd(rgr["montant"]),
                mode_reglement=ModeReglement(rgr["mode_reglement"]),
                reference=rgr["reference"],
                encaisse_par=rgr["encaisse_par"],
            )
            for rgr in reg_rows
        ]
        return SAVDocument(
            id_document=dr["id_document"],
            id_reclamation=dr["id_reclamation"],
            id_site=dr["id_site"],
            type_document=TypeDocument(dr["type_document"]),
            numero_document=dr["numero_document"],
            version=dr["version"],
            id_document_remplace=dr["id_document_remplace"],
            date_emission=_parse_dt(dr["date_emission"]) or datetime.now(),
            date_validite=_parse_d(dr["date_validite"]),
            date_retour_previsionnelle=_parse_d(dr["date_retour_previsionnelle"]),
            droit_timbre=to_tnd(dr["droit_timbre"]),
            montant_ht=to_tnd(dr["montant_ht"]),
            montant_fodec=to_tnd(dr["montant_fodec"]) if "montant_fodec" in dr.keys() else ZERO_TND,
            montant_tva=to_tnd(dr["montant_tva"]),
            montant_ttc=to_tnd(dr["montant_ttc"]),
            statut_document=StatutDocument(dr["statut_document"]),
            statut_reglement=StatutReglement(dr["statut_reglement"]),
            motif_annulation=dr["motif_annulation"],
            chemin_pdf=dr["chemin_pdf"],
            signature_client_chemin=dr["signature_client_chemin"],
            chauffeur=dr["chauffeur"] if "chauffeur" in dr.keys() else None,
            camion=dr["camion"] if "camion" in dr.keys() else None,
            canal_emission=CanalSaisie(dr["canal_emission"]),
            cycle_reouverture=int(dr["cycle_reouverture"] or 0) if "cycle_reouverture" in dr.keys() else 0,
            row_version=dr["row_version"],
            lignes=lignes,
            reglements=regs,
        )

    def creer_nouvelle_version_devis(
        self,
        id_document_precedent: int,
        nouvelles_lignes: List[SAVLigneChiffrage],
        utilisateur: str,
        droit_timbre: Decimal = ZERO_TND,
        date_validite: Optional[date] = None,
        motif: str = "Révision du devis",
    ) -> SAVDocument:
        """
        Immuabilité & versionnement des devis (RG-27) :
        Annule logiquement la version précédente et crée `version + 1` liée par `id_document_remplace`,
        dans UNE SEULE transaction (si la nouvelle version est refusée, l'ancienne reste active).
        """
        with self._connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            ancien = conn.execute(
                "SELECT * FROM sav_documents WHERE id_document = ?", (id_document_precedent,)
            ).fetchone()
            if ancien is None:
                raise WorkflowError(f"Document introuvable : {id_document_precedent}")
            if ancien["type_document"] != TypeDocument.DEVIS_SAV.value:
                raise WorkflowError("Seuls les Devis SAV sont versionnés via cette opération (RG-27).")
            if ancien["statut_document"] == StatutDocument.ANNULE.value:
                raise WorkflowError("Ce devis a déjà été remplacé ou annulé : révisez la version active (RG-27).")
            # Fenêtre d'émission contrôlée AVANT d'annuler l'ancienne version.
            self._controler_emission_document(
                conn, int(ancien["id_reclamation"]), TypeDocument.DEVIS_SAV, pour_revision=True
            )
            conn.execute(
                """
                UPDATE sav_documents
                SET statut_document = 'ANNULE', statut_reglement = 'SANS_OBJET',
                    motif_annulation = ?, row_version = row_version + 1
                WHERE id_document = ?
                """,
                (motif, id_document_precedent),
            )
            nouveau = SAVDocument(
                id_reclamation=int(ancien["id_reclamation"]),
                id_site=int(ancien["id_site"]),
                type_document=TypeDocument.DEVIS_SAV,
                numero_document="",
                version=int(ancien["version"]) + 1,
                id_document_remplace=int(ancien["id_document"]),
                date_validite=date_validite or _parse_d(ancien["date_validite"]),
                droit_timbre=to_tnd(droit_timbre),
                lignes=nouvelles_lignes,
            )
            doc_new = self._creer_document_in_tx(conn, nouveau, utilisateur, revision=True)
            assert doc_new.id_document is not None

            # Report automatique des règlements déjà encaissés sur l'ancienne version vers la nouvelle (RG-27 / RG-29)
            reg_rows = conn.execute(
                "SELECT * FROM sav_reglements WHERE id_document = ? ORDER BY date_reglement",
                (id_document_precedent,),
            ).fetchall()
            if reg_rows:
                conn.execute(
                    "UPDATE sav_reglements SET id_document = ? WHERE id_document = ?",
                    (doc_new.id_document, id_document_precedent),
                )
                doc_new.reglements = [
                    SAVReglement(
                        id_reglement=rgr["id_reglement"],
                        id_document=doc_new.id_document,
                        date_reglement=_parse_dt(rgr["date_reglement"]) or datetime.now(),
                        montant=to_tnd(rgr["montant"]),
                        mode_reglement=ModeReglement(rgr["mode_reglement"]),
                        reference=rgr["reference"],
                        encaisse_par=rgr["encaisse_par"],
                    )
                    for rgr in reg_rows
                ]
                doc_new.recalculer_statut_reglement()
                conn.execute(
                    "UPDATE sav_documents SET statut_reglement = ?, row_version = row_version + 1 WHERE id_document = ?",
                    (doc_new.statut_reglement.value, doc_new.id_document),
                )
                rec_row = conn.execute(
                    "SELECT statut_global FROM sav_reclamations WHERE id_reclamation = ?",
                    (doc_new.id_reclamation,),
                ).fetchone()
                if rec_row is not None:
                    total_rep = to_tnd(sum((r.montant for r in doc_new.reglements), ZERO_TND))
                    conn.execute(
                        """
                        INSERT INTO sav_historique_statuts (
                            id_reclamation, ancien_statut, nouveau_statut, date_changement, utilisateur_action, commentaire_technique
                        ) VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (
                            doc_new.id_reclamation,
                            rec_row["statut_global"],
                            rec_row["statut_global"],
                            _dt_to_str(datetime.now()),
                            utilisateur,
                            f"Révision devis {ancien['numero_document']} → {doc_new.numero_document} "
                            f"(acompte/règlement reporté : {total_rep} TND)",
                        ),
                    )
            return doc_new

    def changer_statut_devis(
        self,
        id_document: int,
        nouveau_statut: StatutDocument,
        utilisateur: str,
        motif: Optional[str] = None,
    ) -> SAVDocument:
        """
        Enregistre la décision client sur un Devis SAV (`ACCEPTE`, `REFUSE` ou `EXPIRE`)
        avec recalcul du `statut_reglement` et journalisation dans `sav_historique_statuts`.
        """
        if nouveau_statut not in (StatutDocument.ACCEPTE, StatutDocument.REFUSE, StatutDocument.EXPIRE):
            raise WorkflowError(
                f"Statut de décision devis invalide : {nouveau_statut.value} (attendu ACCEPTE, REFUSE ou EXPIRE)."
            )
        motif_clean = (motif or "").strip()
        with self._connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM sav_documents WHERE id_document = ?",
                (id_document,),
            ).fetchone()
            if row is None:
                raise WorkflowError(f"Document introuvable : {id_document}")
            if row["type_document"] != TypeDocument.DEVIS_SAV.value:
                raise WorkflowError("Cette action s'applique uniquement à un Devis SAV (DEV-SAV-).")

            actuel = StatutDocument(row["statut_document"])
            if actuel == StatutDocument.ANNULE:
                raise WorkflowError("Impossible de modifier un devis annulé ou remplacé par une révision (RG-27).")
            if actuel == nouveau_statut:
                doc_same = self.get_document(id_document)
                assert doc_same is not None
                return doc_same
            if actuel in (StatutDocument.REFUSE, StatutDocument.EXPIRE) and nouveau_statut == StatutDocument.ACCEPTE:
                raise WorkflowError(
                    f"Le devis {row['numero_document']} est déjà {actuel.value} : créez une nouvelle version si le client change d'avis (RG-27)."
                )

            id_rec = int(row["id_reclamation"])
            rec_row = conn.execute(
                "SELECT statut_global FROM sav_reclamations WHERE id_reclamation = ?",
                (id_rec,),
            ).fetchone()
            if rec_row is None:
                raise WorkflowError(f"Dossier SAV introuvable : {id_rec}")
            statut_dossier = StatutDossier(rec_row["statut_global"])
            if statut_dossier in STATUTS_FINAUX:
                raise WorkflowError(
                    f"Impossible de modifier le devis d'un dossier {statut_dossier.value}."
                )

            if nouveau_statut in (StatutDocument.REFUSE, StatutDocument.EXPIRE):
                statut_reg = StatutReglement.SANS_OBJET
            else:
                total_ttc = to_tnd(row["montant_ttc"])
                reg_rows = conn.execute(
                    "SELECT montant FROM sav_reglements WHERE id_document = ?",
                    (id_document,),
                ).fetchall()
                total_paye = to_tnd(sum((to_tnd(rr["montant"]) for rr in reg_rows), ZERO_TND))
                if total_ttc <= ZERO_TND:
                    statut_reg = StatutReglement.SANS_OBJET
                elif total_paye <= ZERO_TND:
                    statut_reg = StatutReglement.NON_PAYE
                elif total_paye < total_ttc:
                    statut_reg = StatutReglement.ACOMPTE
                else:
                    statut_reg = StatutReglement.SOLDE

            conn.execute(
                """
                UPDATE sav_documents
                SET statut_document = ?,
                    statut_reglement = ?,
                    motif_annulation = CASE WHEN ? IN ('REFUSE', 'EXPIRE') THEN COALESCE(NULLIF(?, ''), motif_annulation) ELSE motif_annulation END,
                    row_version = row_version + 1
                WHERE id_document = ?
                """,
                (nouveau_statut.value, statut_reg.value, nouveau_statut.value, motif_clean, id_document),
            )

            lib_action = {
                StatutDocument.ACCEPTE: "accepté par le client",
                StatutDocument.REFUSE: "refusé par le client",
                StatutDocument.EXPIRE: "expiré",
            }[nouveau_statut]
            comment = f"Devis {row['numero_document']} {lib_action}"
            if motif_clean:
                comment += f" | Motif : {motif_clean}"
            conn.execute(
                """
                INSERT INTO sav_historique_statuts (
                    id_reclamation, ancien_statut, nouveau_statut, date_changement, utilisateur_action, commentaire_technique
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    id_rec,
                    statut_dossier.value,
                    statut_dossier.value,
                    _dt_to_str(datetime.now()),
                    utilisateur,
                    comment,
                ),
            )

        updated = self.get_document(id_document)
        assert updated is not None
        return updated

    def _enregistrer_cr_visite_in_tx(
        self,
        conn: sqlite3.Connection,
        id_reclamation: int,
        id_agent: Optional[int],
        statut_rdv: StatutRdv = StatutRdv.REALISE,
        constats_rapides: Optional[List[str]] = None,
        compte_rendu: Optional[str] = None,
        transcription_brute: Optional[str] = None,
        chemin_audio_cr: Optional[str] = None,
        signature_client_chemin: Optional[str] = None,
        canal_saisie: CanalSaisie = CanalSaisie.MOBILE_PWA,
        date_passage_reelle: Optional[datetime] = None,
        type_rdv: TypeRdv = TypeRdv.VISITE,
    ) -> int:
        constats_json = (
            json.dumps([c.strip() for c in constats_rapides if c and c.strip()], ensure_ascii=False)
            if constats_rapides is not None
            else None
        )
        now = datetime.now()
        dt_reelle_explicit = _dt_to_str(date_passage_reelle) if date_passage_reelle is not None else None
        dt_reelle_fallback = _dt_to_str(now) if statut_rdv == StatutRdv.REALISE else None

        row = conn.execute(
            """
            SELECT id_rdv FROM sav_rendez_vous
            WHERE id_reclamation = ? AND type_rdv = ?
            ORDER BY id_rdv DESC LIMIT 1
            """,
            (id_reclamation, type_rdv.value),
        ).fetchone()
        if row:
            id_rdv = int(row["id_rdv"])
            conn.execute(
                """
                UPDATE sav_rendez_vous
                SET statut_rdv = ?,
                    id_agent = COALESCE(?, id_agent),
                    date_passage_reelle = COALESCE(?, date_passage_reelle, ?),
                    constats_rapides = COALESCE(?, constats_rapides),
                    compte_rendu = COALESCE(?, compte_rendu),
                    compte_rendu_transcription_brute = COALESCE(?, compte_rendu_transcription_brute),
                    chemin_audio_cr = COALESCE(?, chemin_audio_cr),
                    signature_client_chemin = COALESCE(?, signature_client_chemin),
                    canal_saisie = ?
                WHERE id_rdv = ?
                """,
                (
                    statut_rdv.value,
                    id_agent,
                    dt_reelle_explicit,
                    dt_reelle_fallback,
                    constats_json,
                    compte_rendu,
                    transcription_brute,
                    chemin_audio_cr,
                    signature_client_chemin,
                    canal_saisie.value,
                    id_rdv,
                ),
            )
            return id_rdv

        cur = conn.execute(
            """
            INSERT INTO sav_rendez_vous (
                id_reclamation, type_rdv, date_debut, date_passage_reelle, id_agent, statut_rdv,
                constats_rapides, compte_rendu, compte_rendu_transcription_brute,
                chemin_audio_cr, signature_client_chemin, canal_saisie
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                id_reclamation,
                type_rdv.value,
                dt_reelle_explicit or _dt_to_str(now),
                dt_reelle_explicit or dt_reelle_fallback,
                id_agent,
                statut_rdv.value,
                constats_json if constats_json is not None else "[]",
                compte_rendu,
                transcription_brute,
                chemin_audio_cr,
                signature_client_chemin,
                canal_saisie.value,
            ),
        )
        return _last_id(cur)

    def enregistrer_cr_visite(
        self,
        id_reclamation: int,
        id_agent: Optional[int],
        statut_rdv: StatutRdv = StatutRdv.REALISE,
        constats_rapides: Optional[List[str]] = None,
        compte_rendu: Optional[str] = None,
        transcription_brute: Optional[str] = None,
        chemin_audio_cr: Optional[str] = None,
        signature_client_chemin: Optional[str] = None,
        canal_saisie: CanalSaisie = CanalSaisie.MOBILE_PWA,
        date_passage_reelle: Optional[datetime] = None,
        type_rdv: TypeRdv = TypeRdv.VISITE,
    ) -> int:
        """Met à jour le dernier RDV du type demandé (VISITE/ENLEVEMENT/LIVRAISON) avec le CR et la date réelle."""
        with self._connection() as conn:
            return self._enregistrer_cr_visite_in_tx(
                conn,
                id_reclamation=id_reclamation,
                id_agent=id_agent,
                statut_rdv=statut_rdv,
                constats_rapides=constats_rapides,
                compte_rendu=compte_rendu,
                transcription_brute=transcription_brute,
                chemin_audio_cr=chemin_audio_cr,
                signature_client_chemin=signature_client_chemin,
                canal_saisie=canal_saisie,
                date_passage_reelle=date_passage_reelle,
                type_rdv=type_rdv,
            )

    def appliquer_cr_et_statut(
        self,
        id_reclamation: int,
        statuts_successifs: List[StatutDossier],
        utilisateur: str,
        role: RoleUtilisateur,
        row_version: int,
        id_agent: Optional[int],
        constats_rapides: Optional[List[str]] = None,
        compte_rendu: Optional[str] = None,
        transcription_brute: Optional[str] = None,
        signature_client_chemin: Optional[str] = None,
        canal_saisie: CanalSaisie = CanalSaisie.MOBILE_PWA,
        commentaires_statut: Optional[List[str]] = None,
        piece_signature: Optional[SAVPieceJointe] = None,
        date_passage_reelle: Optional[datetime] = None,
    ) -> SAVReclamation:
        """
        Exécute de manière strictement atomique (une seule transaction SQLite) :
          1. L'enregistrement éventuel de la pièce jointe signature,
          2. Les transitions de statut successives avec contrôle `row_version`,
          3. L'enregistrement du compte-rendu / constats rapides.
        En cas d'erreur, tout est annulé (rollback complet).
        """
        rec = self.get_reclamation(id_reclamation)
        if rec is None:
            raise WorkflowError(f"Dossier SAV introuvable : {id_reclamation}")

        with self._connection() as conn:
            if piece_signature is not None:
                c_pj = conn.execute(
                    """
                    INSERT INTO sav_pieces_jointes (id_reclamation, id_ligne, type, chemin_fichier, nom_original, date_ajout, ajoute_par)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        piece_signature.id_reclamation,
                        piece_signature.id_ligne,
                        piece_signature.type_piece.value,
                        piece_signature.chemin_fichier,
                        piece_signature.nom_original,
                        _dt_to_str(piece_signature.date_ajout),
                        piece_signature.ajoute_par,
                    ),
                )
                piece_signature.id_piece_jointe = _last_id(c_pj)

            cur_ver = row_version
            for idx, nxt in enumerate(statuts_successifs):
                if nxt == rec.statut_global and idx == len(statuts_successifs) - 1:
                    if rec.row_version != cur_ver:
                        raise OptimisticLockError("Version du dossier obsolète.")
                    continue
                comm = (
                    commentaires_statut[idx]
                    if commentaires_statut and idx < len(commentaires_statut)
                    else (compte_rendu or "Sortie de visite mobile")
                )
                self._changer_statut_in_tx(
                    conn,
                    rec,
                    nouveau_statut=nxt,
                    utilisateur=utilisateur,
                    role=role,
                    row_version=cur_ver,
                    commentaire=comm,
                )
                cur_ver = rec.row_version

            self._enregistrer_cr_visite_in_tx(
                conn,
                id_reclamation=id_reclamation,
                id_agent=id_agent,
                statut_rdv=StatutRdv.REALISE,
                constats_rapides=constats_rapides,
                compte_rendu=compte_rendu,
                transcription_brute=transcription_brute,
                signature_client_chemin=signature_client_chemin,
                canal_saisie=canal_saisie,
                date_passage_reelle=date_passage_reelle,
            )

        return self.get_reclamation(id_reclamation)  # type: ignore[return-value]

    def lister_documents_export_comptable(
        self,
        date_debut: Optional[date] = None,
        date_fin: Optional[date] = None,
    ) -> List[Dict[str, Any]]:
        """Retourne les documents valorisés et leur total encaissé pour l'export comptable (RG-31)."""
        conditions = ["d.type_document IN ('DEVIS_SAV', 'BL_REPARATION')", "d.statut_document != 'ANNULE'"]
        params: List[Any] = []
        if date_debut:
            conditions.append("substr(d.date_emission, 1, 10) >= ?")
            params.append(date_debut.isoformat())
        if date_fin:
            conditions.append("substr(d.date_emission, 1, 10) <= ?")
            params.append(date_fin.isoformat())

        where = "WHERE " + " AND ".join(conditions)
        with self._connection() as conn:
            rows = conn.execute(
                f"""
                SELECT d.id_document, d.numero_document, d.type_document, d.version,
                       d.date_emission, d.montant_ht, d.montant_tva, d.droit_timbre, d.montant_ttc,
                       d.statut_document, d.statut_reglement,
                       r.numero_dossier, c.code_client_erp, c.nom_raison_sociale, c.matricule_fiscal
                FROM sav_documents d
                JOIN sav_reclamations r ON r.id_reclamation = d.id_reclamation
                JOIN sav_clients c ON c.id_client_sav = r.id_client_sav
                {where}
                ORDER BY d.date_emission ASC
                """,
                params,
            ).fetchall()

            result: List[Dict[str, Any]] = []
            for row in rows:
                reg_rows = conn.execute(
                    "SELECT montant FROM sav_reglements WHERE id_document = ?",
                    (row["id_document"],),
                ).fetchall()
                total_regle = to_tnd(sum((to_tnd(rr["montant"]) for rr in reg_rows), ZERO_TND))
                d_dict = dict(row)
                d_dict["total_regle"] = str(total_regle)
                result.append(d_dict)
            return result

    def lister_pieces_consommees(
        self,
        non_reportees_seulement: bool = True,
        id_reclamation: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """Retourne les pièces consommées en atelier (global RG-32 ou filtré par dossier)."""
        conds: List[str] = []
        params: List[Any] = []
        if id_reclamation is not None:
            conds.append("p.id_reclamation = ?")
            params.append(id_reclamation)
        elif non_reportees_seulement:
            conds.append("p.reporte_dans_erp = 0")
        where = ("WHERE " + " AND ".join(conds)) if conds else ""
        with self._connection() as conn:
            rows = conn.execute(
                f"""
                SELECT p.*, r.numero_dossier, a.nom_complet AS nom_agent
                FROM sav_pieces_consommees p
                JOIN sav_reclamations r ON r.id_reclamation = p.id_reclamation
                LEFT JOIN sav_agents a ON a.id_agent = p.id_agent
                {where}
                ORDER BY p.date_sortie ASC
                """,
                params,
            ).fetchall()
        return [dict(r) for r in rows]

    def marquer_pieces_reportees_erp(self, ids_consommation: List[int]) -> int:
        if not ids_consommation:
            return 0
        placeholders = ",".join("?" for _ in ids_consommation)
        with self._connection() as conn:
            cur = conn.execute(
                f"UPDATE sav_pieces_consommees SET reporte_dans_erp = 1 WHERE id_consommation IN ({placeholders})",
                ids_consommation,
            )
            return cur.rowcount

    # -------------------------------------------------------------------------
    # PHASE 3 : CONSTATS RAPIDES ADMIN, RAPPROCHEMENT ERP (RG-18) & KPI SAV
    # -------------------------------------------------------------------------

    def ajouter_constat_rapide(self, libelle: str, ordre: int = 100) -> SAVConstatRapide:
        constat = SAVConstatRapide(libelle=libelle, ordre=ordre, actif=True)
        with self._connection() as conn:
            cur = conn.execute(
                "INSERT INTO sav_ref_constats_rapides (libelle, ordre, actif) VALUES (?, ?, 1)",
                (constat.libelle, constat.ordre),
            )
            constat.id_constat = _last_id(cur)
        return constat

    def maj_constat_rapide(self, id_constat: int, libelle: Optional[str] = None, actif: Optional[bool] = None) -> None:
        updates: List[str] = []
        params: List[Any] = []
        if libelle is not None:
            lib = libelle.strip()
            if not lib:
                raise ValueError("Le libellé du constat rapide ne peut pas être vide.")
            updates.append("libelle = ?")
            params.append(lib)
        if actif is not None:
            updates.append("actif = ?")
            params.append(int(actif))
        if not updates:
            return
        params.append(id_constat)
        with self._connection() as conn:
            conn.execute(f"UPDATE sav_ref_constats_rapides SET {', '.join(updates)} WHERE id_constat = ?", params)

    def rapprocher_client_erp(self, id_client_sav: int, code_client_erp: str) -> int:
        """
        Rattache sans doublon un client local (mode dégradé / cadeau) à sa fiche Polysoft (RG-18).
        Si une fiche SAV existe déjà pour `code_client_erp`, réaffecte les dossiers vers cette fiche
        et retourne son `id_client_sav`.
        """
        code = (code_client_erp or "").strip()
        if not code:
            raise ValueError("Le code_client_erp est obligatoire pour le rapprochement (RG-18).")

        with self._connection() as conn:
            src = conn.execute("SELECT * FROM sav_clients WHERE id_client_sav = ?", (id_client_sav,)).fetchone()
            if not src:
                raise WorkflowError(f"Client SAV introuvable : {id_client_sav}")

            existing = conn.execute(
                "SELECT id_client_sav FROM sav_clients WHERE code_client_erp = ? AND id_client_sav != ?",
                (code, id_client_sav),
            ).fetchone()
            now_str = _dt_to_str(datetime.now())

            if existing:
                target_id = int(existing["id_client_sav"])
                conn.execute(
                    "UPDATE sav_reclamations SET id_client_sav = ? WHERE id_client_sav = ?",
                    (target_id, id_client_sav),
                )
                conn.execute(
                    "UPDATE sav_clients SET a_rapprocher_erp = 0 WHERE id_client_sav = ?",
                    (id_client_sav,),
                )
                return target_id

            conn.execute(
                """
                UPDATE sav_clients
                SET code_client_erp = ?, est_externe = 0, a_rapprocher_erp = 0, date_snapshot_erp = ?
                WHERE id_client_sav = ?
                """,
                (code, now_str, id_client_sav),
            )
            return id_client_sav

    def calculer_kpis(self) -> Dict[str, Any]:
        """
        Calcule les indicateurs de pilotage 100 % depuis la base SAV (§10) :
        dossiers par statut, retards sur date prévisionnelle, répartition garantie/payant,
        CA SAV TTC vs coût pièces atelier (Decimal TND), taux de réouverture, absences client,
        top articles en panne et charge par technicien.
        Regroupe les 13 requêtes dans un seul pipeline Hrana (`execute_batch`) sur poste distant.
        """
        today_str = date.today().isoformat()
        stmts: List[Tuple[str, Tuple[Any, ...]]] = [
            ("SELECT statut_global, COUNT(*) AS cnt FROM sav_reclamations GROUP BY statut_global", ()),
            ("SELECT mode_intervention, COUNT(*) AS cnt FROM sav_reclamations GROUP BY mode_intervention", ()),
            ("SELECT type_garantie_retenu, COUNT(*) AS cnt FROM sav_reclamation_lignes GROUP BY type_garantie_retenu", ()),
            (
                """
                SELECT COUNT(DISTINCT d.id_reclamation) AS cnt
                FROM sav_documents d
                JOIN sav_reclamations r ON r.id_reclamation = d.id_reclamation
                WHERE d.type_document = 'BON_RETOUR'
                  AND d.date_retour_previsionnelle IS NOT NULL
                  AND d.date_retour_previsionnelle < ?
                  AND r.statut_global NOT IN ('CLOTURE_LIVRE', 'ANNULE')
                """,
                (today_str,),
            ),
            ("SELECT COUNT(*) AS cnt FROM sav_reclamations WHERE nb_reouvertures > 0", ()),
            ("SELECT COUNT(*) AS cnt FROM sav_rendez_vous WHERE statut_rdv = 'CLIENT_ABSENT'", ()),
            (
                """
                SELECT montant_ttc FROM sav_documents
                WHERE type_document IN ('DEVIS_SAV', 'BL_REPARATION')
                  AND statut_document NOT IN ('ANNULE', 'REFUSE', 'EXPIRE')
                """,
                (),
            ),
            ("SELECT montant FROM sav_reglements", ()),
            ("SELECT quantite, cout_unitaire FROM sav_pieces_consommees", ()),
            (
                """
                SELECT designation, COUNT(*) AS cnt
                FROM sav_reclamation_lignes
                GROUP BY designation
                ORDER BY cnt DESC
                LIMIT 5
                """,
                (),
            ),
            (
                """
                SELECT a.nom_complet, COUNT(r.id_reclamation) AS cnt
                FROM sav_agents a
                LEFT JOIN sav_reclamations r
                  ON r.id_agent_affecte = a.id_agent
                 AND r.statut_global NOT IN ('CLOTURE_LIVRE', 'ANNULE')
                GROUP BY a.id_agent, a.nom_complet
                ORDER BY cnt DESC, a.nom_complet ASC
                """,
                (),
            ),
            (
                """
                SELECT COUNT(*) AS cnt
                FROM sav_reclamations
                WHERE id_agent_affecte IS NULL
                  AND statut_global NOT IN ('CLOTURE_LIVRE', 'ANNULE')
                """,
                (),
            ),
            ("SELECT COUNT(*) AS cnt FROM sav_reclamations WHERE statut_global NOT IN ('CLOTURE_LIVRE', 'ANNULE')", ()),
        ]
        with self._connection() as conn:
            if hasattr(conn, "execute_batch"):
                curs = conn.execute_batch(stmts)
                all_rows = [cur.fetchall() for cur in curs]
            else:
                all_rows = [conn.execute(sql, params).fetchall() for sql, params in stmts]

        par_statut = {r["statut_global"]: int(r["cnt"]) for r in all_rows[0]}
        total_dossiers = sum(par_statut.values())
        par_mode = {r["mode_intervention"]: int(r["cnt"]) for r in all_rows[1]}
        par_garantie = {r["type_garantie_retenu"]: int(r["cnt"]) for r in all_rows[2]}
        retards_row = all_rows[3][0] if all_rows[3] else None
        nb_retards = int(retards_row["cnt"]) if retards_row else 0
        reouv_row = all_rows[4][0] if all_rows[4] else None
        nb_reouverts = int(reouv_row["cnt"]) if reouv_row else 0
        absences_row = all_rows[5][0] if all_rows[5] else None
        nb_absences = int(absences_row["cnt"]) if absences_row else 0

        ca_sav_ttc = to_tnd(sum((to_tnd(r["montant_ttc"]) for r in all_rows[6]), ZERO_TND))
        total_encaisse = to_tnd(sum((to_tnd(r["montant"]) for r in all_rows[7]), ZERO_TND))
        cout_pieces = to_tnd(
            sum((to_tnd(to_decimal(r["quantite"], "0.001") * to_tnd(r["cout_unitaire"])) for r in all_rows[8]), ZERO_TND)
        )
        top_articles = [{"designation": r["designation"], "nb": int(r["cnt"])} for r in all_rows[9]]
        charge_agents = [{"agent": r["nom_complet"], "dossiers_actifs": int(r["cnt"])} for r in all_rows[10]]
        non_aff_row = all_rows[11][0] if all_rows[11] else None
        nb_non_affectes = int(non_aff_row["cnt"]) if non_aff_row else 0
        if nb_non_affectes > 0:
            charge_agents.append({"agent": "Non affecté", "dossiers_actifs": nb_non_affectes})
        actifs_row = all_rows[12][0] if all_rows[12] else None
        total_actifs = int(actifs_row["cnt"]) if actifs_row else 0

        taux_reouverture_pct = (
            to_decimal(Decimal(nb_reouverts * 100) / Decimal(total_dossiers), "0.01")
            if total_dossiers > 0
            else Decimal("0.00")
        )
        return {
            "total_dossiers": total_dossiers,
            "total_actifs": total_actifs,
            "par_statut": par_statut,
            "par_mode": par_mode,
            "par_garantie": par_garantie,
            "nb_retards": nb_retards,
            "nb_reouverts": nb_reouverts,
            "taux_reouverture_pct": taux_reouverture_pct,
            "nb_absences_client": nb_absences,
            "ca_sav_ttc": ca_sav_ttc,
            "total_encaisse": total_encaisse,
            "cout_pieces_atelier": cout_pieces,
            "top_articles": top_articles,
            "charge_agents": charge_agents,
            "delais_etapes": self.calculer_delais_etapes(),
            "retours_fournisseurs": self.calculer_retours_fournisseurs(sous_garantie_seulement=False),
        }

    def calculer_delais_etapes(
        self,
        date_debut: Optional[date] = None,
        date_fin: Optional[date] = None,
    ) -> List[Dict[str, Any]]:
        """
        Calcule les délais moyens, médians et maximums (en heures et en jours) par phase clé du SAV
        à partir de `sav_reclamations` et `sav_historique_statuts` :
          1. OUVERT -> VISITE_EFFECTUEE
          2. OUVERT -> RECU_USINE
          3. RECU_USINE -> REPARE
          4. REPARE -> CLOTURE_LIVRE
          5. Cycle global : OUVERT -> CLOTURE_LIVRE
        """
        conds: List[str] = []
        params: List[Any] = []
        if date_debut:
            conds.append("substr(r.date_creation, 1, 10) >= ?")
            params.append(date_debut.isoformat())
        if date_fin:
            conds.append("substr(r.date_creation, 1, 10) <= ?")
            params.append(date_fin.isoformat())
        where = ("WHERE " + " AND ".join(conds)) if conds else ""

        with self._connection() as conn:
            recs = conn.execute(
                f"SELECT id_reclamation, date_creation, date_reception_usine, date_fin_reparation, date_cloture "
                f"FROM sav_reclamations r {where}",
                params,
            ).fetchall()
            rec_ids = [int(r["id_reclamation"]) for r in recs]
            hist_by_rec: Dict[int, Dict[str, datetime]] = {}
            if rec_ids:
                ph = ",".join("?" for _ in rec_ids)
                hrows = conn.execute(
                    f"SELECT id_reclamation, nouveau_statut, date_changement "
                    f"FROM sav_historique_statuts WHERE id_reclamation IN ({ph}) ORDER BY id_log ASC",
                    rec_ids,
                ).fetchall()
                for hr in hrows:
                    rid = int(hr["id_reclamation"])
                    st = str(hr["nouveau_statut"])
                    dt = _parse_dt(hr["date_changement"])
                    if dt is not None:
                        hist_by_rec.setdefault(rid, {}).setdefault(st, dt)

        buckets: Dict[str, List[float]] = {
            "OUVERT_VISITE": [],
            "OUVERT_USINE": [],
            "USINE_REPARE": [],
            "REPARE_CLOTURE": [],
            "CYCLE_GLOBAL": [],
        }

        def _add_delta(key: str, d1: Optional[datetime], d2: Optional[datetime]) -> None:
            if d1 is not None and d2 is not None and d2 >= d1:
                buckets[key].append((d2 - d1).total_seconds() / 3600.0)

        for r in recs:
            rid = int(r["id_reclamation"])
            h = hist_by_rec.get(rid, {})
            d_ouv = _parse_dt(r["date_creation"]) or h.get("OUVERT")
            d_vis = h.get("VISITE_EFFECTUEE")
            d_recu = _parse_dt(r["date_reception_usine"]) or h.get("RECU_USINE")
            d_rep = _parse_dt(r["date_fin_reparation"]) or h.get("REPARE")
            d_clot = _parse_dt(r["date_cloture"]) or h.get("CLOTURE_LIVRE")

            _add_delta("OUVERT_VISITE", d_ouv, d_vis)
            _add_delta("OUVERT_USINE", d_ouv, d_recu)
            _add_delta("USINE_REPARE", d_recu, d_rep)
            _add_delta("REPARE_CLOTURE", d_rep, d_clot)
            _add_delta("CYCLE_GLOBAL", d_ouv, d_clot)

        labels = [
            ("OUVERT_VISITE", "Ouverture → Visite effectuée"),
            ("OUVERT_USINE", "Ouverture → Réception usine"),
            ("USINE_REPARE", "Réception usine → Réparé (atelier)"),
            ("REPARE_CLOTURE", "Réparé → Livré / Clôturé"),
            ("CYCLE_GLOBAL", "Cycle global (Ouverture → Clôture)"),
        ]
        result: List[Dict[str, Any]] = []
        for code, libelle in labels:
            vals = sorted(buckets[code])
            n = len(vals)
            if n == 0:
                moy_h = med_h = max_h = 0.0
            else:
                moy_h = sum(vals) / n
                mid = n // 2
                med_h = vals[mid] if (n % 2 == 1) else (vals[mid - 1] + vals[mid]) / 2.0
                max_h = vals[-1]
            result.append(
                {
                    "code": code,
                    "etape": libelle,
                    "nb_dossiers": n,
                    "moyenne_heures": round(moy_h, 1),
                    "moyenne_jours": round(moy_h / 24.0, 2),
                    "mediane_heures": round(med_h, 1),
                    "mediane_jours": round(med_h / 24.0, 2),
                    "max_heures": round(max_h, 1),
                    "max_jours": round(max_h / 24.0, 2),
                }
            )
        return result

    def calculer_retours_fournisseurs(
        self,
        date_debut: Optional[date] = None,
        date_fin: Optional[date] = None,
        sous_garantie_seulement: bool = True,
    ) -> List[Dict[str, Any]]:
        """
        Regroupe les pannes par fournisseur afin d'appuyer les dossiers de prise en charge
        ou refacturation fabricant (nombre de dossiers, lignes, quantités, coût pièces atelier TND).
        """
        conds: List[str] = ["r.statut_global != 'ANNULE'"]
        params: List[Any] = []
        if date_debut:
            conds.append("substr(r.date_creation, 1, 10) >= ?")
            params.append(date_debut.isoformat())
        if date_fin:
            conds.append("substr(r.date_creation, 1, 10) <= ?")
            params.append(date_fin.isoformat())
        if sous_garantie_seulement:
            conds.append("l.type_garantie_retenu = 'SOUS_GARANTIE'")

        where = "WHERE " + " AND ".join(conds)
        with self._connection() as conn:
            rows = conn.execute(
                f"""
                SELECT l.id_ligne, l.id_reclamation,
                       COALESCE(NULLIF(trim(l.fournisseur), ''), 'Non renseigné') AS fournisseur,
                       l.type_garantie_retenu, l.quantite
                FROM sav_reclamation_lignes l
                JOIN sav_reclamations r ON r.id_reclamation = l.id_reclamation
                {where}
                """,
                params,
            ).fetchall()

            ligne_ids = [int(r["id_ligne"]) for r in rows]
            cout_par_ligne: Dict[int, Decimal] = {}
            if ligne_ids:
                ph = ",".join("?" for _ in ligne_ids)
                pc_rows = conn.execute(
                    f"SELECT id_ligne, quantite, cout_unitaire FROM sav_pieces_consommees WHERE id_ligne IN ({ph})",
                    ligne_ids,
                ).fetchall()
                for pc in pc_rows:
                    lid = int(pc["id_ligne"])
                    c = to_tnd(to_decimal(pc["quantite"], "0.001") * to_tnd(pc["cout_unitaire"]))
                    cout_par_ligne[lid] = to_tnd(cout_par_ligne.get(lid, ZERO_TND) + c)

        agg: Dict[str, Dict[str, Any]] = {}
        for r in rows:
            fourn = str(r["fournisseur"])
            entry = agg.setdefault(
                fourn,
                {
                    "fournisseur": fourn,
                    "_dossiers": set(),
                    "nb_lignes": 0,
                    "nb_sous_garantie": 0,
                    "nb_hors_garantie": 0,
                    "nb_externe": 0,
                    "quantite_totale": Decimal("0.000"),
                    "cout_pieces_tnd": ZERO_TND,
                },
            )
            entry["_dossiers"].add(int(r["id_reclamation"]))
            entry["nb_lignes"] += 1
            gar = str(r["type_garantie_retenu"])
            if gar == TypeGarantie.SOUS_GARANTIE.value:
                entry["nb_sous_garantie"] += 1
            elif gar == TypeGarantie.HORS_GARANTIE.value:
                entry["nb_hors_garantie"] += 1
            else:
                entry["nb_externe"] += 1
            entry["quantite_totale"] = to_decimal(
                entry["quantite_totale"] + to_decimal(r["quantite"], "0.001"), "0.001"
            )
            entry["cout_pieces_tnd"] = to_tnd(
                entry["cout_pieces_tnd"] + cout_par_ligne.get(int(r["id_ligne"]), ZERO_TND)
            )

        out: List[Dict[str, Any]] = []
        for entry in agg.values():
            out.append(
                {
                    "fournisseur": entry["fournisseur"],
                    "nb_dossiers": len(entry["_dossiers"]),
                    "nb_lignes": entry["nb_lignes"],
                    "nb_sous_garantie": entry["nb_sous_garantie"],
                    "nb_hors_garantie": entry["nb_hors_garantie"],
                    "nb_externe": entry["nb_externe"],
                    "quantite_totale": entry["quantite_totale"],
                    "cout_pieces_tnd": entry["cout_pieces_tnd"],
                }
            )
        out.sort(key=lambda x: (-x["nb_dossiers"], -x["nb_lignes"], x["fournisseur"]))
        return out

    def get_langue_interface(self) -> str:
        """Retourne la langue d'interface configurée (`'fr'` ou `'ar'`)."""
        cached = self._cache_get("langue")
        if cached is not None:
            return str(cached)
        with self._connection() as conn:
            row = conn.execute("SELECT valeur FROM sav_parametres WHERE cle = 'langue_interface'").fetchone()
        val = (row["valeur"] if row else "fr").strip().lower()
        res = val if val in ("fr", "ar") else "fr"
        self._cache_set("langue", res)
        return res

    def set_langue_interface(self, lang: str) -> str:
        """Enregistre la langue d'interface (`'fr'` ou `'ar'`) dans `sav_parametres`."""
        norm = (lang or "fr").strip().lower()
        if norm not in ("fr", "ar"):
            norm = "fr"
        with self._connection() as conn:
            conn.execute(
                "INSERT INTO sav_parametres (cle, valeur) VALUES ('langue_interface', ?) "
                "ON CONFLICT(cle) DO UPDATE SET valeur = excluded.valeur",
                (norm,),
            )
        self.invalider_cache_referentiels("langue")
        return norm

    def est_parcours_simplifie(self) -> bool:
        """Indique si le mode « Parcours SAV simplifié » est activé dans `sav_parametres`."""
        cached = self._cache_get("parcours_simplifie")
        if cached is not None:
            return bool(cached)
        with self._connection() as conn:
            row = conn.execute(
                "SELECT valeur FROM sav_parametres WHERE cle = 'workflow_parcours_simplifie'"
            ).fetchone()
        res = bool(row and str(row["valeur"]).strip().lower() in ("1", "true", "oui", "yes"))
        self._cache_set("parcours_simplifie", res, ttl=120.0)
        return res

    def set_parcours_simplifie(self, actif: bool) -> bool:
        """Active ou désactive le mode « Parcours SAV simplifié » dans `sav_parametres`."""
        val = "1" if actif else "0"
        with self._connection() as conn:
            conn.execute(
                "INSERT INTO sav_parametres (cle, valeur, description) "
                "VALUES ('workflow_parcours_simplifie', ?, 'Mode parcours SAV simplifié dans les wizards') "
                "ON CONFLICT(cle) DO UPDATE SET valeur = excluded.valeur",
                (val,),
            )
        self.invalider_cache_referentiels("parcours_simplifie")
        return actif

    def get_config_alertes(self) -> Dict[str, Any]:
        """Retourne toute la configuration des alertes SAV (activation, seuils en jours, intervalle)."""
        cached = self._cache_get("config_alertes")
        if cached is not None:
            return dict(cached)
        with self._connection() as conn:
            pmap = {
                r["cle"]: r["valeur"]
                for r in conn.execute("SELECT cle, valeur FROM sav_parametres WHERE cle LIKE 'alerte_%'").fetchall()
            }
        res = {
            "active_br": pmap.get("alerte_active_br", "1") == "1",
            "active_reparation": pmap.get("alerte_active_reparation", "1") == "1",
            "active_livraison": pmap.get("alerte_active_livraison", "1") == "1",
            "active_visite": pmap.get("alerte_active_visite", "1") == "1",
            "active_devis": pmap.get("alerte_active_devis", "1") == "1",
            "seuil_br_jours": int(pmap.get("alerte_seuil_br_jours", "2")),
            "seuil_reparation_jours": int(pmap.get("alerte_seuil_reparation_jours", "7")),
            "seuil_livraison_jours": int(pmap.get("alerte_seuil_livraison_jours", "3")),
            "seuil_devis_jours": int(pmap.get("alerte_seuil_devis_jours", "5")),
            "intervalle_min": max(1, int(pmap.get("alerte_intervalle_min", "5"))),
        }
        self._cache_set("config_alertes", res)
        return dict(res)

    def set_config_alertes(self, cfg: Dict[str, Any]) -> None:
        """Enregistre la configuration des alertes SAV dans `sav_parametres`."""
        cur_cfg = self.get_config_alertes()
        mapping = {
            "alerte_active_br": "1" if cfg.get("active_br", cur_cfg["active_br"]) else "0",
            "alerte_active_reparation": "1" if cfg.get("active_reparation", cur_cfg["active_reparation"]) else "0",
            "alerte_active_livraison": "1" if cfg.get("active_livraison", cur_cfg["active_livraison"]) else "0",
            "alerte_active_visite": "1" if cfg.get("active_visite", cur_cfg["active_visite"]) else "0",
            "alerte_active_devis": "1" if cfg.get("active_devis", cur_cfg["active_devis"]) else "0",
            "alerte_seuil_br_jours": str(max(1, int(cfg.get("seuil_br_jours", cur_cfg["seuil_br_jours"])))),
            "alerte_seuil_reparation_jours": str(max(1, int(cfg.get("seuil_reparation_jours", cur_cfg["seuil_reparation_jours"])))),
            "alerte_seuil_livraison_jours": str(max(1, int(cfg.get("seuil_livraison_jours", cur_cfg["seuil_livraison_jours"])))),
            "alerte_seuil_devis_jours": str(max(1, int(cfg.get("seuil_devis_jours", cur_cfg["seuil_devis_jours"])))),
            "alerte_intervalle_min": str(max(1, int(cfg.get("intervalle_min", cur_cfg["intervalle_min"])))),
        }
        with self._connection() as conn:
            for cle, val in mapping.items():
                conn.execute(
                    "INSERT INTO sav_parametres (cle, valeur) VALUES (?, ?) "
                    "ON CONFLICT(cle) DO UPDATE SET valeur = excluded.valeur",
                    (cle, val),
                )
        self.invalider_cache_referentiels("config_alertes")

    def detecter_alertes(
        self,
        reference_date: Optional[date] = None,
        seuil_br_jours: Optional[int] = None,
        seuil_reparation_jours: Optional[int] = None,
        seuil_livraison_jours: Optional[int] = None,
        seuil_devis_jours: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """
        Détecte les alertes opérationnelles actives (hors dossiers CLOTURE_LIVRE / ANNULE) :
          1. `BR_NON_EFFECTUE` : enlèvement planifié dépassé ou sans BR (quel que soit le mode d'origine),
             dossier retour usine ouvert sans BR, ou BR émis non réceptionné en usine.
          2. `RETARD_REPARATION` : dossier en atelier dépassant la date prévisionnelle ou le seuil atelier.
          3. `RETARD_LIVRAISON` : dossier réparé / à restituer non livré ou RDV livraison dépassé.
          4. `VISITE_DEPASSEE` : RDV visite à domicile dépassé ou sans créneau planifié.
          5. `DEVIS_EN_ATTENTE` : devis expiré ou dossier bloqué en attente d'accord devis.
        """
        today = reference_date or date.today()
        cfg = self.get_config_alertes()
        s_br = seuil_br_jours if seuil_br_jours is not None else cfg["seuil_br_jours"]
        s_rep = seuil_reparation_jours if seuil_reparation_jours is not None else cfg["seuil_reparation_jours"]
        s_liv = seuil_livraison_jours if seuil_livraison_jours is not None else cfg["seuil_livraison_jours"]
        s_dev = seuil_devis_jours if seuil_devis_jours is not None else cfg["seuil_devis_jours"]

        with self._connection() as conn:
            rows = conn.execute(
                """
                SELECT r.id_reclamation, r.numero_dossier, r.statut_global, r.mode_intervention,
                       r.date_creation, r.date_modification, r.date_reception_usine, r.date_fin_reparation,
                       c.nom_raison_sociale, c.telephone,
                       (
                           SELECT MIN(d.date_retour_previsionnelle)
                           FROM sav_documents d
                           WHERE d.id_reclamation = r.id_reclamation
                             AND d.type_document = 'BON_RETOUR'
                             AND d.statut_document != 'ANNULE'
                       ) AS date_retour_prev,
                       (
                           SELECT COUNT(*)
                           FROM sav_documents d
                           WHERE d.id_reclamation = r.id_reclamation
                             AND d.type_document = 'BON_RETOUR'
                             AND d.statut_document != 'ANNULE'
                       ) AS nb_br,
                       (
                           SELECT MAX(v.date_debut)
                           FROM sav_rendez_vous v
                           WHERE v.id_reclamation = r.id_reclamation
                             AND v.type_rdv = 'ENLEVEMENT'
                             AND v.statut_rdv = 'PLANIFIE'
                       ) AS date_rdv_enlevement,
                       (
                           SELECT MAX(v.date_debut)
                           FROM sav_rendez_vous v
                           WHERE v.id_reclamation = r.id_reclamation
                             AND v.type_rdv = 'VISITE'
                             AND v.statut_rdv = 'PLANIFIE'
                       ) AS date_rdv_visite,
                       (
                           SELECT MAX(v.date_debut)
                           FROM sav_rendez_vous v
                           WHERE v.id_reclamation = r.id_reclamation
                             AND v.type_rdv = 'LIVRAISON'
                             AND v.statut_rdv = 'PLANIFIE'
                       ) AS date_rdv_livraison,
                       (
                           SELECT MAX(d.date_emission)
                           FROM sav_documents d
                           WHERE d.id_reclamation = r.id_reclamation
                             AND d.type_document = 'DEVIS_SAV'
                             AND d.statut_document = 'EMIS'
                       ) AS date_devis_emis,
                       (
                           SELECT MAX(d.date_validite)
                           FROM sav_documents d
                           WHERE d.id_reclamation = r.id_reclamation
                             AND d.type_document = 'DEVIS_SAV'
                             AND d.statut_document = 'EMIS'
                       ) AS date_validite_devis
                FROM sav_reclamations r
                JOIN sav_clients c ON c.id_client_sav = r.id_client_sav
                WHERE r.statut_global NOT IN ('CLOTURE_LIVRE', 'ANNULE')
                ORDER BY r.date_creation ASC
                """
            ).fetchall()

        alertes: List[Dict[str, Any]] = []
        for r in rows:
            st = r["statut_global"]
            d_crea = _parse_d(r["date_creation"]) or today
            d_modif = _parse_d(r["date_modification"])
            d_recu = _parse_d(r["date_reception_usine"])
            d_rep = _parse_d(r["date_fin_reparation"])
            d_prev = _parse_d(r["date_retour_prev"])
            d_rdv_enlev = _parse_d(r["date_rdv_enlevement"])
            d_rdv_vis = _parse_d(r["date_rdv_visite"])
            d_rdv_liv = _parse_d(r["date_rdv_livraison"])
            d_dev_emis = _parse_d(r["date_devis_emis"])
            d_val_dev = _parse_d(r["date_validite_devis"])
            nb_br = int(r["nb_br"] or 0)

            base = {
                "id_reclamation": r["id_reclamation"],
                "numero_dossier": r["numero_dossier"],
                "client": r["nom_raison_sociale"],
                "telephone": r["telephone"] or "",
                "statut_global": st,
            }

            # 1a. Enlèvement planifié (quel que soit le mode d'origine : RETOUR_USINE ou VISITE_DOMICILE)
            if cfg["active_br"] and st == "ENLEVEMENT_PLANIFIE":
                retard_enlev = (today - d_rdv_enlev).days if d_rdv_enlev and today > d_rdv_enlev else 0
                age = (today - (d_modif or d_crea)).days
                if retard_enlev > 0:
                    alertes.append(
                        {
                            **base,
                            "type_alerte": "BR_NON_EFFECTUE",
                            "gravite": "CRITIQUE",
                            "jours_retard": retard_enlev,
                            "message": f"Enlèvement camion prévu le {d_rdv_enlev} dépassé de {retard_enlev} j",
                        }
                    )
                elif nb_br == 0 and age >= s_br:
                    alertes.append(
                        {
                            **base,
                            "type_alerte": "BR_NON_EFFECTUE",
                            "gravite": "CRITIQUE" if age >= s_br * 2 else "ATTENTION",
                            "jours_retard": age,
                            "message": f"Enlèvement planifié non effectué / BR non émis depuis {age} j",
                        }
                    )

            # 1b. Dossier Retour Usine encore en PRISE_EN_CHARGE (ou legacy OUVERT) sans BR
            elif cfg["active_br"] and st in ("PRISE_EN_CHARGE", "OUVERT") and r["mode_intervention"] == "RETOUR_USINE" and nb_br == 0:
                age = (today - d_crea).days
                if age >= s_br:
                    alertes.append(
                        {
                            **base,
                            "type_alerte": "BR_NON_EFFECTUE",
                            "gravite": "CRITIQUE" if age >= s_br * 2 else "ATTENTION",
                            "jours_retard": age,
                            "message": f"Bon de Retour non émis depuis {age} j (statut {st})",
                        }
                    )

            # 1c. BR émis mais matériel non réceptionné en usine
            elif cfg["active_br"] and st == "BON_RETOUR_EMIS":
                age = (today - d_crea).days
                retard_prev = (today - d_prev).days if d_prev and today > d_prev else 0
                if retard_prev > 0 or age >= s_br:
                    jours = max(retard_prev, age)
                    alertes.append(
                        {
                            **base,
                            "type_alerte": "BR_NON_EFFECTUE",
                            "gravite": "CRITIQUE" if retard_prev > 0 else "ATTENTION",
                            "jours_retard": jours,
                            "message": f"BR émis mais matériel non réceptionné en usine ({jours} j)",
                        }
                    )

            # 2. Retard de réparation en atelier
            elif cfg["active_reparation"] and st in ("RECU_USINE", "EN_DIAGNOSTIC", "EN_REPARATION", "ATTENTE_PIECES"):
                retard_prev = (today - d_prev).days if d_prev and today > d_prev else 0
                duree_atelier = (today - (d_recu or d_crea)).days
                if retard_prev > 0:
                    alertes.append(
                        {
                            **base,
                            "type_alerte": "RETARD_REPARATION",
                            "gravite": "CRITIQUE",
                            "jours_retard": retard_prev,
                            "message": f"Date de retour prévisionnelle ({d_prev}) dépassée de {retard_prev} j",
                        }
                    )
                elif duree_atelier >= s_rep:
                    alertes.append(
                        {
                            **base,
                            "type_alerte": "RETARD_REPARATION",
                            "gravite": "ATTENTION",
                            "jours_retard": duree_atelier - s_rep + 1,
                            "message": f"En atelier depuis {duree_atelier} j sans fin de réparation (seuil {s_rep} j)",
                        }
                    )

            # 3. Retard de livraison / restitution au client
            elif cfg["active_livraison"] and st in ("REPARE", "RDV_LIVRAISON_PLANIFIE", "RESTITUTION_SANS_REPARATION", "IRREPARABLE"):
                retard_rdv = (today - d_rdv_liv).days if d_rdv_liv and today > d_rdv_liv else 0
                retard_prev = (today - d_prev).days if d_prev and today > d_prev else 0
                attente_depuis_rep = (today - (d_rep or d_modif or d_crea)).days
                if retard_rdv > 0:
                    alertes.append(
                        {
                            **base,
                            "type_alerte": "RETARD_LIVRAISON",
                            "gravite": "CRITIQUE",
                            "jours_retard": retard_rdv,
                            "message": f"RDV livraison du {d_rdv_liv} dépassé de {retard_rdv} j",
                        }
                    )
                elif retard_prev > 0:
                    alertes.append(
                        {
                            **base,
                            "type_alerte": "RETARD_LIVRAISON",
                            "gravite": "CRITIQUE",
                            "jours_retard": retard_prev,
                            "message": f"Réparé mais non livré — date prévisionnelle dépassée de {retard_prev} j",
                        }
                    )
                elif attente_depuis_rep >= s_liv:
                    label_st = "En attente de restitution client" if st in ("RESTITUTION_SANS_REPARATION", "IRREPARABLE") else "Réparé"
                    alertes.append(
                        {
                            **base,
                            "type_alerte": "RETARD_LIVRAISON",
                            "gravite": "ATTENTION",
                            "jours_retard": attente_depuis_rep,
                            "message": f"{label_st} depuis {attente_depuis_rep} j, en attente de livraison client",
                        }
                    )

            # 4. Visite à domicile dépassée ou sans créneau
            elif cfg["active_visite"] and st == "RDV_VISITE_PLANIFIE":
                retard_vis = (today - d_rdv_vis).days if d_rdv_vis and today > d_rdv_vis else 0
                age = (today - (d_modif or d_crea)).days
                if retard_vis > 0:
                    alertes.append(
                        {
                            **base,
                            "type_alerte": "VISITE_DEPASSEE",
                            "gravite": "CRITIQUE" if retard_vis >= 2 else "ATTENTION",
                            "jours_retard": retard_vis,
                            "message": f"RDV visite à domicile du {d_rdv_vis} dépassé de {retard_vis} j",
                        }
                    )
                elif d_rdv_vis is None and age >= s_br:
                    alertes.append(
                        {
                            **base,
                            "type_alerte": "VISITE_DEPASSEE",
                            "gravite": "ATTENTION",
                            "jours_retard": age,
                            "message": f"Visite à domicile sans créneau planifié depuis {age} j",
                        }
                    )

            # 5. Devis en attente d'accord client ou expiré
            elif cfg["active_devis"] and st == "ATTENTE_ACCORD_DEVIS":
                retard_val = (today - d_val_dev).days if d_val_dev and today > d_val_dev else 0
                attente_dev = (today - (d_dev_emis or d_modif or d_crea)).days
                if retard_val > 0:
                    alertes.append(
                        {
                            **base,
                            "type_alerte": "DEVIS_EN_ATTENTE",
                            "gravite": "CRITIQUE",
                            "jours_retard": retard_val,
                            "message": f"Devis expiré depuis {retard_val} j (validité : {d_val_dev})",
                        }
                    )
                elif attente_dev >= s_dev:
                    msg_dev = (
                        f"Devis sans réponse client depuis {attente_dev} j"
                        if d_dev_emis is not None
                        else f"En attente d'établissement / accord devis depuis {attente_dev} j"
                    )
                    alertes.append(
                        {
                            **base,
                            "type_alerte": "DEVIS_EN_ATTENTE",
                            "gravite": "CRITIQUE" if attente_dev >= s_dev * 2 else "ATTENTION",
                            "jours_retard": attente_dev,
                            "message": msg_dev,
                        }
                    )

        alertes.sort(key=lambda a: (0 if a["gravite"] == "CRITIQUE" else 1, -int(a["jours_retard"])))
        return alertes

    def lister_historique_client_bc(
        self,
        id_client_sav: Optional[int] = None,
        code_client_erp: Optional[str] = None,
        numero_bc_erp: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """
        Retourne l'historique complet des dossiers SAV (tous statuts, y compris clôturés et réouverts)
        pour un client donné ou un Bon de Commande donné, avec articles et journal des statuts.
        """
        conditions: List[str] = []
        params: List[Any] = []
        if id_client_sav is not None:
            conditions.append("r.id_client_sav = ?")
            params.append(id_client_sav)
        if code_client_erp and code_client_erp.strip():
            conditions.append("c.code_client_erp = ?")
            params.append(code_client_erp.strip())
        if numero_bc_erp and numero_bc_erp.strip():
            conditions.append("r.numero_bc_erp = ?")
            params.append(numero_bc_erp.strip())

        if not conditions:
            return []

        where = "WHERE " + " AND ".join(conditions)
        with self._connection() as conn:
            rows = conn.execute(
                f"""
                SELECT r.id_reclamation, r.numero_dossier, r.numero_bc_erp, r.date_creation,
                       r.date_cloture, r.statut_global, r.mode_intervention, r.nb_reouvertures,
                       c.nom_raison_sociale, c.telephone, a.nom_complet AS nom_agent
                FROM sav_reclamations r
                JOIN sav_clients c ON c.id_client_sav = r.id_client_sav
                LEFT JOIN sav_agents a ON a.id_agent = r.id_agent_affecte
                {where}
                ORDER BY r.date_creation DESC, r.id_reclamation DESC
                """,
                params,
            ).fetchall()

            result: List[Dict[str, Any]] = []
            for row in rows:
                id_rec = int(row["id_reclamation"])
                lignes = conn.execute(
                    "SELECT designation, libelle_partie, type_garantie_retenu, description_panne FROM sav_reclamation_lignes WHERE id_reclamation = ?",
                    (id_rec,),
                ).fetchall()
                hist = conn.execute(
                    "SELECT ancien_statut, nouveau_statut, date_changement, utilisateur_action, commentaire_technique "
                    "FROM sav_historique_statuts WHERE id_reclamation = ? ORDER BY id_log ASC",
                    (id_rec,),
                ).fetchall()
                item = dict(row)
                item["articles"] = [dict(l) for l in lignes]
                item["etapes"] = [dict(h) for h in hist]
                result.append(item)
            return result

    def enregistrer_reglement(self, reglement: SAVReglement) -> StatutReglement:
        """Enregistre un règlement et recalcule automatiquement `statut_reglement` (RG-29)."""
        with self._connection() as conn:
            cur = conn.execute(
                """
                INSERT INTO sav_reglements (id_document, date_reglement, montant, mode_reglement, reference, encaisse_par)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    reglement.id_document,
                    _dt_to_str(reglement.date_reglement),
                    str(reglement.montant),
                    reglement.mode_reglement.value,
                    reglement.reference,
                    reglement.encaisse_par,
                ),
            )
            reglement.id_reglement = _last_id(cur)

            doc_row = conn.execute(
                "SELECT montant_ttc, statut_document FROM sav_documents WHERE id_document = ?",
                (reglement.id_document,),
            ).fetchone()
            reg_rows = conn.execute(
                "SELECT montant FROM sav_reglements WHERE id_document = ?",
                (reglement.id_document,),
            ).fetchall()
            total_ttc = to_tnd(doc_row["montant_ttc"])
            total_paye = to_tnd(sum((to_tnd(r["montant"]) for r in reg_rows), ZERO_TND))

            if total_ttc <= ZERO_TND or doc_row["statut_document"] in ("ANNULE", "REFUSE"):
                statut_reg = StatutReglement.SANS_OBJET
            elif total_paye <= ZERO_TND:
                statut_reg = StatutReglement.NON_PAYE
            elif total_paye < total_ttc:
                statut_reg = StatutReglement.ACOMPTE
            else:
                statut_reg = StatutReglement.SOLDE

            conn.execute(
                "UPDATE sav_documents SET statut_reglement = ?, row_version = row_version + 1 WHERE id_document = ?",
                (statut_reg.value, reglement.id_document),
            )
            return statut_reg

    def _trouver_prochain_creneau_libre_in_tx(
        self,
        conn: sqlite3.Connection,
        id_agent: int,
        date_debut: datetime,
        duree_minutes: int = 120,
        *,
        exclude_id_rdv: Optional[int] = None,
        heure_ouverture: int = 8,
        heure_fermeture: int = 18,
    ) -> Tuple[datetime, datetime]:
        """
        Trouve le prochain créneau libre sans chevauchement (RG-26) pour `id_agent`
        à partir de `date_debut` en conservant la durée demandée (`duree_minutes`).
        Si le créneau demandé est déjà libre, il est retourné inchangé.
        """
        duree = timedelta(minutes=max(15, duree_minutes))
        cand_deb = date_debut.replace(second=0, microsecond=0)
        cand_fin = cand_deb + duree

        if exclude_id_rdv is not None:
            rows = conn.execute(
                """
                SELECT date_debut, date_fin FROM sav_rendez_vous
                WHERE id_agent = ?
                  AND id_rdv != ?
                  AND statut_rdv = 'PLANIFIE'
                  AND date_fin IS NOT NULL
                  AND date_fin > ?
                ORDER BY date_debut ASC
                """,
                (id_agent, exclude_id_rdv, _dt_to_str(cand_deb)),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT date_debut, date_fin FROM sav_rendez_vous
                WHERE id_agent = ?
                  AND statut_rdv = 'PLANIFIE'
                  AND date_fin IS NOT NULL
                  AND date_fin > ?
                ORDER BY date_debut ASC
                """,
                (id_agent, _dt_to_str(cand_deb)),
            ).fetchall()

        occupes: List[Tuple[datetime, datetime]] = []
        for r in rows:
            try:
                rd = datetime.fromisoformat(str(r["date_debut"]))
                rf = datetime.fromisoformat(str(r["date_fin"]))
                if rf > rd:
                    occupes.append((rd, rf))
            except Exception:
                continue

        decale = False
        limite = cand_deb + timedelta(days=60)
        while cand_deb < limite:
            conflit_fin: Optional[datetime] = None
            for rd, rf in occupes:
                if rd < cand_fin and rf > cand_deb:
                    conflit_fin = rf if (conflit_fin is None or rf > conflit_fin) else conflit_fin
            if conflit_fin is None:
                return cand_deb, cand_fin
            decale = True
            cand_deb = conflit_fin
            cand_fin = cand_deb + duree
            if decale and (
                cand_fin.date() > cand_deb.date()
                or cand_fin.hour > heure_fermeture
                or (cand_fin.hour == heure_fermeture and cand_fin.minute > 0)
            ):
                nxt_day = cand_deb.date() + timedelta(days=1)
                while nxt_day.weekday() == 6:  # Saute le dimanche
                    nxt_day += timedelta(days=1)
                cand_deb = datetime(nxt_day.year, nxt_day.month, nxt_day.day, heure_ouverture, 0)
                cand_fin = cand_deb + duree
        return cand_deb, cand_fin

    def trouver_prochain_creneau_libre(
        self,
        id_agent: int,
        date_debut: datetime,
        duree_minutes: int = 120,
        *,
        exclude_id_rdv: Optional[int] = None,
        heure_ouverture: int = 8,
        heure_fermeture: int = 18,
    ) -> Tuple[datetime, datetime]:
        """Retourne le prochain créneau libre RG-26 pour un technicien à partir de `date_debut`."""
        with self._connection() as conn:
            return self._trouver_prochain_creneau_libre_in_tx(
                conn,
                id_agent=id_agent,
                date_debut=date_debut,
                duree_minutes=duree_minutes,
                exclude_id_rdv=exclude_id_rdv,
                heure_ouverture=heure_ouverture,
                heure_fermeture=heure_fermeture,
            )

    def _planifier_rdv_in_tx(
        self,
        conn: sqlite3.Connection,
        rdv: SAVRendezVous,
        *,
        auto_decaler_conflit: bool = False,
    ) -> SAVRendezVous:
        """Planifie un rendez-vous dans une transaction ouverte (RG-26 + contrôle profil domicile)."""
        if rdv.type_rdv == TypeRdv.VISITE and rdv.id_agent is not None:
            self._verifier_profil_agent_domicile_in_tx(conn, rdv.id_agent)
        if rdv.id_agent and rdv.date_fin:
            conflict = conn.execute(
                """
                SELECT id_rdv FROM sav_rendez_vous
                WHERE id_agent = ?
                  AND statut_rdv = 'PLANIFIE'
                  AND date_fin IS NOT NULL
                  AND date_debut < ?
                  AND date_fin > ?
                """,
                (rdv.id_agent, _dt_to_str(rdv.date_fin), _dt_to_str(rdv.date_debut)),
            ).fetchone()
            if conflict:
                if auto_decaler_conflit:
                    duree_min = max(15, int((rdv.date_fin - rdv.date_debut).total_seconds() // 60))
                    rdv.date_debut, rdv.date_fin = self._trouver_prochain_creneau_libre_in_tx(
                        conn, rdv.id_agent, rdv.date_debut, duree_minutes=duree_min
                    )
                else:
                    raise ScheduleConflictError(
                        f"Conflit d'agenda détecté pour l'agent {rdv.id_agent} sur le créneau demandé (RG-26)."
                    )

        cur = conn.execute(
            """
            INSERT INTO sav_rendez_vous (
                id_reclamation, type_rdv, date_debut, date_fin, id_agent, adresse,
                statut_rdv, constats_rapides, compte_rendu, compte_rendu_transcription_brute,
                chemin_audio_cr, signature_client_chemin, canal_saisie, chauffeur, camion
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                rdv.id_reclamation,
                rdv.type_rdv.value,
                _dt_to_str(rdv.date_debut),
                _dt_to_str(rdv.date_fin),
                rdv.id_agent,
                rdv.adresse,
                rdv.statut_rdv.value,
                json.dumps(rdv.constats_rapides, ensure_ascii=False),
                rdv.compte_rendu,
                rdv.compte_rendu_transcription_brute,
                rdv.chemin_audio_cr,
                rdv.signature_client_chemin,
                rdv.canal_saisie.value,
                (rdv.chauffeur or "").strip() or None,
                (rdv.camion or "").strip() or None,
            ),
        )
        rdv.id_rdv = _last_id(cur)
        return rdv

    def planifier_rdv(self, rdv: SAVRendezVous, *, auto_decaler_conflit: bool = False) -> SAVRendezVous:
        """Planifie un rendez-vous avec détection de conflit d'agenda par technicien (RG-26)."""
        with self._connection() as conn:
            return self._planifier_rdv_in_tx(conn, rdv, auto_decaler_conflit=auto_decaler_conflit)

    def lister_planning_rdv(
        self,
        date_debut: Optional[date] = None,
        date_fin: Optional[date] = None,
        type_rdv: Optional[TypeRdv] = None,
        id_agent: Optional[int] = None,
        camion: Optional[str] = None,
        statut_rdv: Optional[StatutRdv] = None,
    ) -> List[Dict[str, Any]]:
        """
        Retourne les rendez-vous planifiés / réalisés enrichis (client, dossier, technicien,
        chauffeur & camion du dernier document actif) pour la vue Planning & Tournées.
        """
        conds: List[str] = ["r.statut_global != 'ANNULE'"]
        params: List[Any] = []
        if date_debut:
            conds.append("substr(v.date_debut, 1, 10) >= ?")
            params.append(date_debut.isoformat())
        if date_fin:
            conds.append("substr(v.date_debut, 1, 10) <= ?")
            params.append(date_fin.isoformat())
        if type_rdv:
            conds.append("v.type_rdv = ?")
            params.append(type_rdv.value)
        if id_agent is not None:
            conds.append("v.id_agent = ?")
            params.append(id_agent)
        if statut_rdv:
            conds.append("v.statut_rdv = ?")
            params.append(statut_rdv.value)

        where = "WHERE " + " AND ".join(conds)
        sql = f"""
            SELECT v.id_rdv, v.id_reclamation, v.type_rdv, v.date_debut, v.date_fin,
                   v.date_passage_reelle, v.id_agent, v.adresse, v.statut_rdv, v.compte_rendu,
                   r.numero_dossier, r.numero_bc_erp, r.statut_global, r.priorite, r.mode_intervention,
                   c.nom_raison_sociale, c.telephone, c.adresse AS adresse_client,
                   a.nom_complet AS nom_agent,
                   COALESCE(
                       NULLIF(trim(v.chauffeur), ''),
                       (
                           SELECT d.chauffeur FROM sav_documents d
                           WHERE d.id_reclamation = r.id_reclamation
                             AND d.statut_document != 'ANNULE'
                             AND d.chauffeur IS NOT NULL AND trim(d.chauffeur) != ''
                           ORDER BY d.id_document DESC LIMIT 1
                       )
                   ) AS chauffeur,
                   COALESCE(
                       NULLIF(trim(v.camion), ''),
                       (
                           SELECT d.camion FROM sav_documents d
                           WHERE d.id_reclamation = r.id_reclamation
                             AND d.statut_document != 'ANNULE'
                             AND d.camion IS NOT NULL AND trim(d.camion) != ''
                           ORDER BY d.id_document DESC LIMIT 1
                       )
                   ) AS camion
            FROM sav_rendez_vous v
            JOIN sav_reclamations r ON r.id_reclamation = v.id_reclamation
            JOIN sav_clients c ON c.id_client_sav = r.id_client_sav
            LEFT JOIN sav_agents a ON a.id_agent = v.id_agent
            {where}
            ORDER BY v.date_debut ASC, v.id_rdv ASC
        """
        with self._connection() as conn:
            rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
        if camion and camion.strip():
            cam_q = camion.strip().lower()
            rows = [r for r in rows if cam_q in str(r.get("camion") or "").lower()]
        for r in rows:
            if not (r.get("adresse") or "").strip():
                r["adresse"] = r.get("adresse_client") or ""
        return rows

    def replanifier_rdv(
        self,
        id_rdv: int,
        nouvelle_date_debut: datetime,
        nouvelle_date_fin: Optional[datetime],
        *,
        id_agent: Optional[int] = None,
        utilisateur: str = "desktop",
        auto_decaler_conflit: bool = False,
    ) -> Tuple[datetime, Optional[datetime]]:
        """
        Replanifie un RDV existant avec contrôle strict de conflit RG-26 (hors RDV courant)
        et respect du profil DOMICILE / POLYVALENT pour les visites à domicile.
        Si `auto_decaler_conflit=True`, décale automatiquement au prochain créneau libre.
        """
        if nouvelle_date_fin is not None and nouvelle_date_fin <= nouvelle_date_debut:
            raise ValueError("L'heure de fin doit être postérieure à l'heure de début.")
        with self._connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT id_rdv, id_reclamation, type_rdv, id_agent, statut_rdv FROM sav_rendez_vous WHERE id_rdv = ?",
                (id_rdv,),
            ).fetchone()
            if row is None:
                raise WorkflowError(f"Rendez-vous introuvable : {id_rdv}")
            target_agent = id_agent if id_agent is not None else row["id_agent"]
            if row["type_rdv"] == TypeRdv.VISITE.value and target_agent is not None:
                self._verifier_profil_agent_domicile_in_tx(conn, int(target_agent))
            if target_agent is not None and nouvelle_date_fin is not None:
                conflict = conn.execute(
                    """
                    SELECT id_rdv FROM sav_rendez_vous
                    WHERE id_agent = ?
                      AND id_rdv != ?
                      AND statut_rdv = 'PLANIFIE'
                      AND date_fin IS NOT NULL
                      AND date_debut < ?
                      AND date_fin > ?
                    """,
                    (int(target_agent), id_rdv, _dt_to_str(nouvelle_date_fin), _dt_to_str(nouvelle_date_debut)),
                ).fetchone()
                if conflict:
                    if auto_decaler_conflit:
                        duree_min = max(15, int((nouvelle_date_fin - nouvelle_date_debut).total_seconds() // 60))
                        nouvelle_date_debut, nouvelle_date_fin = self._trouver_prochain_creneau_libre_in_tx(
                            conn,
                            int(target_agent),
                            nouvelle_date_debut,
                            duree_minutes=duree_min,
                            exclude_id_rdv=id_rdv,
                        )
                    else:
                        raise ScheduleConflictError(
                            f"Conflit d'agenda détecté pour l'agent {target_agent} sur ce créneau (RG-26)."
                        )
            conn.execute(
                """
                UPDATE sav_rendez_vous
                SET date_debut = ?, date_fin = ?, id_agent = ?, statut_rdv = 'PLANIFIE'
                WHERE id_rdv = ?
                """,
                (_dt_to_str(nouvelle_date_debut), _dt_to_str(nouvelle_date_fin), target_agent, id_rdv),
            )
            rec_row = conn.execute(
                "SELECT statut_global FROM sav_reclamations WHERE id_reclamation = ?",
                (int(row["id_reclamation"]),),
            ).fetchone()
            if rec_row is not None:
                conn.execute(
                    """
                    INSERT INTO sav_historique_statuts (
                        id_reclamation, ancien_statut, nouveau_statut, date_changement, utilisateur_action, commentaire_technique
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        int(row["id_reclamation"]),
                        rec_row["statut_global"],
                        rec_row["statut_global"],
                        _dt_to_str(datetime.now()),
                        utilisateur,
                        f"Replanification RDV {row['type_rdv']} → {nouvelle_date_debut.strftime('%d/%m/%Y %H:%M')}",
                    ),
                )
        return nouvelle_date_debut, nouvelle_date_fin

    def ajouter_piece_jointe(self, pj: SAVPieceJointe) -> SAVPieceJointe:
        """Enregistre le chemin disque d'une pièce jointe (photo, AUDIO_CR, signature — jamais BLOB, RG-16)."""
        with self._connection() as conn:
            cur = conn.execute(
                """
                INSERT INTO sav_pieces_jointes (id_reclamation, id_ligne, type, chemin_fichier, nom_original, date_ajout, ajoute_par)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    pj.id_reclamation,
                    pj.id_ligne,
                    pj.type_piece.value,
                    pj.chemin_fichier,
                    pj.nom_original,
                    _dt_to_str(pj.date_ajout),
                    pj.ajoute_par,
                ),
            )
            pj.id_piece_jointe = _last_id(cur)
        return pj

    def enregistrer_piece_consommee(self, piece: SAVPieceConsommee) -> SAVPieceConsommee:
        """Enregistre une pièce consommée en atelier pour export stock vers Polysoft (RG-32)."""
        with self._connection() as conn:
            cur = conn.execute(
                """
                INSERT INTO sav_pieces_consommees (
                    id_reclamation, id_ligne, code_piece_erp, designation,
                    quantite, cout_unitaire, id_agent, date_sortie, reporte_dans_erp
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    piece.id_reclamation,
                    piece.id_ligne,
                    piece.code_piece_erp,
                    piece.designation,
                    str(piece.quantite),
                    str(piece.cout_unitaire),
                    piece.id_agent,
                    _dt_to_str(piece.date_sortie),
                    int(piece.reporte_dans_erp),
                ),
            )
            piece.id_consommation = _last_id(cur)
        return piece
