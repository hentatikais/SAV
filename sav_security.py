# -*- coding: utf-8 -*-
"""
sav_security.py — Authentification bcrypt/JWT, RBAC (5 rôles) et chiffrement Windows DPAPI.

Conforme au Cahier des Charges v2.2 (§1.6, §7.2) et aux Hard Constraints #7 & #9 :
  - Mots de passe hachés avec `bcrypt` (jamais en clair).
  - Jetons JWT signés (`HS256`) avec durée de vie limitée pour la PWA mobile.
  - Chiffrement des secrets locaux via Windows DPAPI (`CryptProtectData` / `CryptUnprotectData`).
  - Matrice RBAC stricte pour les 5 rôles : ACCUEIL, TECHNICIEN, RESPONSABLE_SAV, CAISSE, ADMIN.
"""

from __future__ import annotations

import base64
import ctypes
import ctypes.wintypes
import os
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

import bcrypt
import jwt

from models import RoleUtilisateur, SAVUtilisateur


# =============================================================================
# 1. HACHAGE DES MOTS DE PASSE (BCRYPT)
# =============================================================================

def hash_password(plain_password: str) -> str:
    """Hache un mot de passe en clair avec bcrypt."""
    if not plain_password or len(plain_password) < 4:
        raise ValueError("Le mot de passe doit contenir au moins 4 caractères.")
    hashed = bcrypt.hashpw(plain_password.encode("utf-8"), bcrypt.gensalt(rounds=12))
    return hashed.decode("utf-8")


def verify_password(plain_password: str, password_hash: str) -> bool:
    """Vérifie un mot de passe contre son hash bcrypt en temps constant."""
    if not plain_password or not password_hash:
        return False
    try:
        return bcrypt.checkpw(plain_password.encode("utf-8"), password_hash.encode("utf-8"))
    except ValueError:
        return False


# =============================================================================
# 2. JETONS JWT (API MOBILE TAILSCALE)
# =============================================================================

_EPHEMERAL_FALLBACK_SECRET: Optional[str] = None


def get_jwt_secret() -> str:
    """
    Récupère la clé de signature JWT :
      1. Variable d'environnement `SAV_JWT_SECRET` (si définie).
      2. Fichier local chiffré Windows DPAPI (`data/jwt_secret.dpapi`, persistant entre redémarrages).
      3. En dernier recours, génère une clé 256 bits et tente de la persister via DPAPI.
    """
    global _EPHEMERAL_FALLBACK_SECRET
    env_secret = os.environ.get("SAV_JWT_SECRET", "").strip()
    if env_secret:
        return env_secret
    if _EPHEMERAL_FALLBACK_SECRET is not None:
        return _EPHEMERAL_FALLBACK_SECRET

    secret_file = Path(os.environ.get("SAV_JWT_SECRET_FILE", "data/jwt_secret.dpapi"))
    if os.name == "nt" and secret_file.exists():
        try:
            loaded = dpapi_decrypt(secret_file.read_text(encoding="ascii").strip()).strip()
            if len(loaded) >= 32:
                _EPHEMERAL_FALLBACK_SECRET = loaded
                return _EPHEMERAL_FALLBACK_SECRET
        except Exception:
            pass

    generated = secrets.token_hex(32)
    if os.name == "nt" and secret_file.parent.exists():
        try:
            secret_file.write_text(dpapi_encrypt(generated), encoding="ascii")
        except OSError:
            pass
    _EPHEMERAL_FALLBACK_SECRET = generated
    return _EPHEMERAL_FALLBACK_SECRET


def create_access_token(
    user: SAVUtilisateur,
    expires_minutes: int = 480,
    secret_key: Optional[str] = None,
) -> str:
    """Génère un JWT signé contenant l'identité, le rôle et `id_agent` du technicien."""
    now = datetime.now(timezone.utc)
    payload: Dict[str, Any] = {
        "sub": user.login,
        "uid": user.id_utilisateur,
        "nom": user.nom_complet,
        "role": user.role.value,
        "id_agent": user.id_agent,
        "id_site": user.id_site,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=expires_minutes)).timestamp()),
    }
    key = secret_key or get_jwt_secret()
    return jwt.encode(payload, key, algorithm="HS256")


def decode_access_token(token: str, secret_key: Optional[str] = None) -> Dict[str, Any]:
    """Décode et valide un JWT (`exp` obligatoire). Lève `jwt.InvalidTokenError` si expiré ou altéré."""
    key = secret_key or get_jwt_secret()
    return jwt.decode(token, key, algorithms=["HS256"], options={"require": ["exp"]})


# =============================================================================
# 3. RBAC — MATRICE DES PERMISSIONS (5 RÔLES)
# =============================================================================

RBAC_PERMISSIONS: Dict[RoleUtilisateur, Set[str]] = {
    RoleUtilisateur.ACCUEIL: {
        "reclamation:create",
        "reclamation:read",
        "rdv:planifier",
        "document:bon_retour",
        "document:bon_enlevement",
        "document:read",
    },
    RoleUtilisateur.TECHNICIEN: {
        "reclamation:read_assigned",
        "rdv:saisir_cr",
        "rdv:mobile_access",
        "document:bon_retour",
        "document:read_assigned",
        "reclamation:declarer_repare",
        "piece_jointe:upload",
    },
    RoleUtilisateur.RESPONSABLE_SAV: {
        "reclamation:create",
        "reclamation:read",
        "reclamation:update",
        "reclamation:affecter",
        "reclamation:reouvrir",
        "reclamation:annuler",
        "garantie:derogation",
        "remise:derogation",
        "rdv:planifier",
        "rdv:saisir_cr",
        "rdv:mobile_access",
        "document:bon_retour",
        "document:bon_enlevement",
        "document:devis",
        "document:bl_reparation",
        "document:read",
        "reclamation:declarer_repare",
        "piece_jointe:upload",
        "kpi:read",
    },
    RoleUtilisateur.CAISSE: {
        "reclamation:read",
        "document:devis",
        "document:bl_reparation",
        "document:read",
        "reglement:create",
        "export:comptable",
    },
    RoleUtilisateur.ADMIN: {
        "*",
    },
}


# Liste ordonnée des droits d'accès configurables dans l'UI (code, libellé français)
DROITS_ACCES_CATALOGUE: List[tuple[str, str]] = [
    ("reclamation:create", "Créer / Saisie rapide de dossiers SAV"),
    ("reclamation:annuler", "Annuler ou réouvrir un dossier"),
    ("rdv:planifier", "Planifier RDV & affecter techniciens"),
    ("document:bon_retour", "Émettre Bons de Retour (BR-) & BL-SAV-"),
    ("document:devis", "Émettre Devis & encaisser Règlements"),
    ("kpi:read", "Consulter Tableau de bord KPI & Exports"),
    ("rdv:mobile_access", "Accès Web / Mobile Technicien (PWA)"),
    ("config:admin", "Accéder à Configuration & Gestion Utilisateurs"),
]


def droits_par_defaut_role(role: RoleUtilisateur) -> List[str]:
    """Retourne les codes de droits cochés par défaut pour un rôle donné."""
    perms = RBAC_PERMISSIONS.get(role, set())
    if "*" in perms:
        return [code for code, _ in DROITS_ACCES_CATALOGUE]
    return [code for code, _ in DROITS_ACCES_CATALOGUE if code in perms]


def verifier_permission(role: RoleUtilisateur, action: str) -> bool:
    """Vérifie si le rôle dispose de la permission demandée."""
    perms = RBAC_PERMISSIONS.get(role, set())
    return "*" in perms or action in perms


def utilisateur_a_permission(user: SAVUtilisateur, action: str) -> bool:
    """
    Vérifie si un utilisateur dispose d'un droit d'accès précis.
    Si `user.permissions` est défini (personnalisé), il fait foi (ADMIN garde toujours `*` sauf restriction explicite).
    Sinon, repli sur `RBAC_PERMISSIONS[user.role]`.
    """
    if user.permissions is not None:
        return "*" in user.permissions or action in user.permissions
    return verifier_permission(user.role, action)


# =============================================================================
# 4. CHIFFREMENT LOCAL WINDOWS DPAPI (Hard Constraint #7)
# =============================================================================

class _DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", ctypes.wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


def dpapi_encrypt(plaintext: str) -> str:
    """Chiffre un secret via Windows DPAPI (scope utilisateur courant) et retourne du Base64."""
    if os.name != "nt":
        raise RuntimeError("Windows DPAPI est disponible uniquement sous Windows.")

    data = plaintext.encode("utf-8")
    blob_in = _DATA_BLOB(len(data), ctypes.create_string_buffer(data, len(data)))
    blob_out = _DATA_BLOB()

    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    if not crypt32.CryptProtectData(
        ctypes.byref(blob_in),
        "SAV_SECRET",
        None,
        None,
        None,
        0,
        ctypes.byref(blob_out),
    ):
        raise OSError("Échec du chiffrement Windows DPAPI (CryptProtectData).")

    try:
        encrypted_bytes = ctypes.string_at(blob_out.pbData, blob_out.cbData)
        return base64.b64encode(encrypted_bytes).decode("ascii")
    finally:
        kernel32.LocalFree(blob_out.pbData)


def dpapi_decrypt(ciphertext_b64: str) -> str:
    """Déchiffre un secret chiffré avec `dpapi_encrypt`."""
    if os.name != "nt":
        raise RuntimeError("Windows DPAPI est disponible uniquement sous Windows.")

    raw = base64.b64decode(ciphertext_b64.encode("ascii"))
    blob_in = _DATA_BLOB(len(raw), ctypes.create_string_buffer(raw, len(raw)))
    blob_out = _DATA_BLOB()

    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    if not crypt32.CryptUnprotectData(
        ctypes.byref(blob_in),
        None,
        None,
        None,
        None,
        0,
        ctypes.byref(blob_out),
    ):
        raise OSError("Échec du déchiffrement Windows DPAPI (CryptUnprotectData).")

    try:
        decrypted_bytes = ctypes.string_at(blob_out.pbData, blob_out.cbData)
        return decrypted_bytes.decode("utf-8")
    finally:
        kernel32.LocalFree(blob_out.pbData)
