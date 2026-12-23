# -*- coding: utf-8 -*-
"""
mobile_api.py — API Mobile Terrain ASGI (Starlette / Uvicorn) derrière Tailscale (RG-34 à RG-37).

Règles d'Or non-négociables :
  - Écoute STRICTEMENT sur `127.0.0.1:8000` (jamais `0.0.0.0`), exposée via `tailscale serve --bg 8000`.
  - INTERDICTION ABSOLUE d'importer `erp_gateway` (zéro accès ERP, 100 % snapshots Base SAV).
  - Authentification JWT obligatoire (`Authorization: Bearer <token>`) pour toutes les routes
    hors `/api/auth/login`, `/api/health` et fichiers statiques PWA.
  - Cloisonnement strict : un `TECHNICIEN` ne peut consulter ou modifier que les dossiers où
    `id_agent_affecte` (ou `id_agent_atelier`) correspond à son compte.
  - Transcription audio 100 % locale (`stt_service.LocalSTTService`) en worker asynchrone +
    archivage disque (`AUDIO_CR`), zéro BLOB en base.
  - Compression automatique des photos caméra en JPEG max 1920 px (RG-16).
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import io
import logging
import os
import time
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, AsyncGenerator, Dict, List, Optional, Tuple

import jwt
from PIL import Image, ImageOps
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.middleware.gzip import GZipMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import BaseRoute, Mount, Route
from starlette.staticfiles import StaticFiles

from docs_generator import (
    generer_bl_reparation_pdf,
    generer_bon_enlevement_pdf,
    generer_bon_retour_pdf,
    generer_document_pdf,
    generer_fiche_prise_en_charge_pdf,
    generer_fiche_visite_pdf,
)
from models import (
    CanalSaisie,
    ROLES_DEROGATION,
    RoleUtilisateur,
    SAVDocument,
    SAVLigneChiffrage,
    SAVPieceJointe,
    SAVReclamation,
    SAVRendezVous,
    STATUTS_DOCUMENT_INACTIFS,
    StatutDocument,
    StatutDossier,
    StatutRdv,
    TRANSITIONS_AUTORISEES,
    TypeDocument,
    TypeGarantie,
    TypeLigne,
    TypePieceJointe,
    TypeRdv,
    ZERO_TND,
    format_tnd,
    to_tnd,
)
from sav_database import OptimisticLockError, SAVDatabase, ScheduleConflictError, WorkflowError
from sav_logging import setup_logging
from sav_security import create_access_token, decode_access_token, utilisateur_a_permission
from stt_service import AudioValidationError, LocalSTTService, STTUnavailableError, validate_audio_upload
from windows_notifications import ServerAlertNotifier, send_windows_notification


BIND_HOST = "127.0.0.1"
BIND_PORT = 8000
MAX_IMAGE_SIDE = 1920
MAX_PHOTO_BYTES = 10 * 1024 * 1024  # 10 Mo
MAX_IMAGE_PIXELS = 40_000_000       # 40 MP anti-decompression-bomb
MAX_LOGIN_RATE_KEYS = 1000
Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
ALLOWED_MOBILE_ROLES = {
    RoleUtilisateur.TECHNICIEN.value,
    RoleUtilisateur.RESPONSABLE_SAV.value,
    RoleUtilisateur.ADMIN.value,
}

CONSTAT_REGLAGE = "Réglage effectué sur place"
CONSTAT_PIECE_CMD = "Pièce de rechange à commander"
CONSTAT_HORS_GARANTIE = "Dommage client / hors garantie"
CONSTAT_RETOUR_ATELIER = "Retour atelier indispensable"


def _parse_iso_datetime(raw: Optional[Any]) -> Optional[datetime]:
    """Parse une date/heure ISO envoyée par le client web (ex: `2026-11-30T15:30` ou ISO complet)."""
    if raw is None:
        return None
    txt = str(raw).strip()
    if not txt:
        return None
    if txt.endswith("Z"):
        txt = txt[:-1]
    try:
        dt = datetime.fromisoformat(txt)
        return dt.replace(tzinfo=None, microsecond=0)
    except ValueError as exc:
        raise ValueError(f"Format de date/heure invalide : {raw!r}") from exc


def _compress_image_to_jpeg(raw_bytes: bytes, dest_path: Path) -> Path:
    """Valide, redresse l'orientation EXIF et compresse une photo caméra en JPEG (max 1920 px, RG-16)."""
    if not raw_bytes or len(raw_bytes) > MAX_PHOTO_BYTES:
        raise ValueError("Taille photo invalide (max 10 Mo).")
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(io.BytesIO(raw_bytes)) as img:
        if img.width * img.height > MAX_IMAGE_PIXELS:
            raise ValueError("Résolution photo excessive.")
        transposed = ImageOps.exif_transpose(img)
        if transposed is not None:
            img = transposed
        if img.mode not in ("RGB",):
            img = img.convert("RGB")
        img.thumbnail((MAX_IMAGE_SIDE, MAX_IMAGE_SIDE), Image.Resampling.LANCZOS)
        img.save(dest_path, format="JPEG", quality=82, optimize=True)
    return dest_path


def _save_base64_signature_png(b64_data: str, dest_path: Path) -> Path:
    """Décode une signature tactile PNG et la compose sur fond blanc pour lisibilité sur tout lecteur."""
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    payload = b64_data.split(",", 1)[1] if "," in b64_data else b64_data
    raw = base64.b64decode(payload)
    with Image.open(io.BytesIO(raw)) as img:
        rgba = img.convert("RGBA")
        bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        bg.alpha_composite(rgba)
        bg.convert("RGB").save(dest_path, format="PNG")
    return dest_path


ATELIER_STATUTS = {
    StatutDossier.BON_RETOUR_EMIS,
    StatutDossier.RECU_USINE,
    StatutDossier.EN_DIAGNOSTIC,
    StatutDossier.EN_REPARATION,
    StatutDossier.ATTENTE_PIECES,
    StatutDossier.REPARE,
}

ATELIER_POINTAGE_CIBLES = {
    StatutDossier.RECU_USINE,
    StatutDossier.EN_DIAGNOSTIC,
    StatutDossier.EN_REPARATION,
    StatutDossier.ATTENTE_PIECES,
    StatutDossier.REPARE,
}


def _type_mission_from_statut(statut: StatutDossier) -> str:
    if statut in (StatutDossier.RDV_VISITE_PLANIFIE, StatutDossier.VISITE_EFFECTUEE):
        return "VISITE"
    if statut == StatutDossier.ENLEVEMENT_PLANIFIE:
        return "ENLEVEMENT"
    if statut in (
        StatutDossier.RDV_LIVRAISON_PLANIFIE,
        StatutDossier.RESTITUTION_SANS_REPARATION,
        StatutDossier.IRREPARABLE,
    ):
        return "LIVRAISON"
    if statut in ATELIER_STATUTS:
        return "ATELIER"
    return "AUTRE"


def _resume_financier(rec: SAVReclamation) -> Dict[str, Any]:
    """Synthèse financière & verrou RG-30 pour avertir le technicien/chauffeur avant remise."""
    ok_rem, msg_rem = rec.peut_remettre_article()
    devis_actifs = [
        d
        for d in rec.documents
        if d.type_document == TypeDocument.DEVIS_SAV and d.statut_document not in STATUTS_DOCUMENT_INACTIFS
    ]
    devis_actif = devis_actifs[-1] if devis_actifs else None

    docs_valorises = [
        d
        for d in rec.documents
        if d.type_document in (TypeDocument.DEVIS_SAV, TypeDocument.BL_REPARATION)
        and d.statut_document not in STATUTS_DOCUMENT_INACTIFS
        and d.montant_ttc > ZERO_TND
    ]
    doc_ref = devis_actif or (docs_valorises[-1] if docs_valorises else None)
    if doc_ref is not None:
        total_ttc = to_tnd(doc_ref.montant_ttc)
        total_regle = to_tnd(sum((to_tnd(r.montant) for r in doc_ref.reglements), ZERO_TND))
        reste = to_tnd(max(ZERO_TND, total_ttc - total_regle))
    else:
        total_ttc = total_regle = reste = ZERO_TND

    devis_payload: Optional[Dict[str, Any]] = None
    if devis_actif is not None:
        d_regle = to_tnd(sum((to_tnd(r.montant) for r in devis_actif.reglements), ZERO_TND))
        d_reste = to_tnd(max(ZERO_TND, to_tnd(devis_actif.montant_ttc) - d_regle))
        devis_payload = {
            "id_document": devis_actif.id_document,
            "numero_document": devis_actif.numero_document,
            "version": devis_actif.version,
            "statut_document": devis_actif.statut_document.value,
            "statut_reglement": devis_actif.statut_reglement.value,
            "montant_ttc": str(to_tnd(devis_actif.montant_ttc)),
            "montant_ttc_affiche": format_tnd(devis_actif.montant_ttc),
            "total_regle": str(d_regle),
            "total_regle_affiche": format_tnd(d_regle),
            "reste_a_payer": str(d_reste),
            "reste_a_payer_affiche": format_tnd(d_reste),
            "pdf_url": f"/api/documents/{devis_actif.id_document}/pdf"
            if devis_actif.id_document
            else None,
        }

    return {
        "est_payant": rec.contient_lignes_payantes,
        "peut_remettre": ok_rem,
        "message_rg30": msg_rem,
        "total_ttc": str(total_ttc),
        "total_ttc_affiche": format_tnd(total_ttc),
        "total_regle": str(total_regle),
        "total_regle_affiche": format_tnd(total_regle),
        "reste_a_payer": str(reste),
        "reste_a_payer_affiche": format_tnd(reste),
        "devis_actif": devis_payload,
    }


def _transitions_rapides_atelier(rec: SAVReclamation) -> List[Dict[str, str]]:
    """Retourne les actions de pointage atelier 1-clic autorisées depuis le statut courant."""
    labels = {
        StatutDossier.RECU_USINE: "📥 Pointer Réception Usine (RECU_USINE)",
        StatutDossier.EN_DIAGNOSTIC: "🔍 Démarrer Diagnostic (EN_DIAGNOSTIC)",
        StatutDossier.EN_REPARATION: "🔧 Démarrer / Reprendre Réparation (EN_REPARATION)",
        StatutDossier.ATTENTE_PIECES: "⏳ Mettre en Attente Pièces (ATTENTE_PIECES)",
        StatutDossier.REPARE: "✅ Pointer Fin de Réparation (REPARE)",
    }
    res: List[Dict[str, str]] = []
    for nxt in TRANSITIONS_AUTORISEES.get(rec.statut_global, []):
        if nxt not in ATELIER_POINTAGE_CIBLES:
            continue
        # En diagnostic, si dossier payant, il faut passer par devis (pas directement en réparation via QR)
        if rec.statut_global == StatutDossier.EN_DIAGNOSTIC and nxt == StatutDossier.EN_REPARATION and rec.contient_lignes_payantes:
            continue
        res.append({"statut_cible": nxt.value, "libelle": labels[nxt]})
    return res


def _copier_chiffrage_devis_actif(rec: SAVReclamation):
    """Reprend les lignes chiffrées et le timbre du dernier devis actif pour le BL-SAV-."""
    if not rec.contient_lignes_payantes:
        return [], ZERO_TND
    devis_actifs = [
        d
        for d in rec.documents
        if d.type_document == TypeDocument.DEVIS_SAV
        and d.statut_document not in STATUTS_DOCUMENT_INACTIFS
        and d.lignes
    ]
    if not devis_actifs:
        return [], ZERO_TND
    dernier = devis_actifs[-1]
    lignes = [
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
        for l in dernier.lignes
    ]
    return lignes, dernier.droit_timbre


def _serialize_reclamation_detail(rec: SAVReclamation) -> Dict[str, Any]:
    """Sérialise un dossier SAV depuis ses snapshots uniquement (zéro accès ERP)."""
    rdv_vis = next(
        (r for r in reversed(rec.rendez_vous) if r.type_rdv == TypeRdv.VISITE),
        None,
    )
    dt_reelle = getattr(rdv_vis, "date_passage_reelle", None) if rdv_vis is not None else None
    rdv_enlev = next(
        (r for r in reversed(rec.rendez_vous) if r.type_rdv == TypeRdv.ENLEVEMENT),
        None,
    )
    rdv_liv = next(
        (r for r in reversed(rec.rendez_vous) if r.type_rdv == TypeRdv.LIVRAISON),
        None,
    )
    return {
        "id_reclamation": rec.id_reclamation,
        "numero_dossier": rec.numero_dossier,
        "statut_global": rec.statut_global.value,
        "type_mission": _type_mission_from_statut(rec.statut_global),
        "mode_intervention": rec.mode_intervention.value,
        "priorite": rec.priorite.value,
        "id_agent_affecte": rec.id_agent_affecte,
        "id_agent_atelier": rec.id_agent_atelier,
        "row_version": rec.row_version,
        "contient_lignes_payantes": rec.contient_lignes_payantes,
        "adresse_intervention": rec.adresse_intervention or rec.client.adresse,
        "date_rdv_prevue": rdv_vis.date_debut.isoformat(timespec="minutes") if rdv_vis and rdv_vis.date_debut else None,
        "date_passage_reelle": dt_reelle.isoformat(timespec="minutes") if dt_reelle is not None else None,
        "date_enlevement_prevue": (
            rdv_enlev.date_debut.isoformat(timespec="minutes") if rdv_enlev and rdv_enlev.date_debut else None
        ),
        "date_livraison_prevue": (
            rdv_liv.date_debut.isoformat(timespec="minutes") if rdv_liv and rdv_liv.date_debut else None
        ),
        "chauffeur_prevu": (
            (rdv_liv.chauffeur if rdv_liv and rdv_liv.chauffeur else None)
            or (rdv_enlev.chauffeur if rdv_enlev and rdv_enlev.chauffeur else None)
        ),
        "camion_prevu": (
            (rdv_liv.camion if rdv_liv and rdv_liv.camion else None)
            or (rdv_enlev.camion if rdv_enlev and rdv_enlev.camion else None)
        ),
        "finances": _resume_financier(rec),
        "transitions_rapides_atelier": _transitions_rapides_atelier(rec),
        "constats_rapides": list(rdv_vis.constats_rapides) if rdv_vis else [],
        "compte_rendu": (rdv_vis.compte_rendu or "") if rdv_vis else "",
        "client": {
            "nom_raison_sociale": rec.client.nom_raison_sociale,
            "telephone": rec.client.telephone,
            "telephone_2": rec.client.telephone_2,
            "adresse": rec.client.adresse,
            "ville": rec.client.ville,
        },
        "lignes": [
            {
                "id_ligne": l.id_ligne,
                "designation": l.designation,
                "est_partie_libre": l.est_partie_libre,
                "libelle_partie": l.libelle_partie,
                "description_panne": l.description_panne,
                "type_garantie_retenu": l.type_garantie_retenu.value,
                "est_payante": l.est_payante,
            }
            for l in rec.lignes
        ],
        "documents": [
            {
                "id_document": d.id_document,
                "type_document": d.type_document.value,
                "numero_document": d.numero_document,
                "date_retour_previsionnelle": d.date_retour_previsionnelle.isoformat()
                if d.date_retour_previsionnelle
                else None,
                "statut_document": d.statut_document.value,
                "statut_reglement": d.statut_reglement.value,
                "pdf_url": f"/api/documents/{d.id_document}/pdf" if d.id_document else None,
            }
            for d in rec.documents
        ],
        "pieces_jointes": [
            {
                "id_piece_jointe": p.id_piece_jointe,
                "type": p.type_piece.value,
                "nom_original": p.nom_original,
                "url": (
                    f"/api/pieces-jointes/{p.id_piece_jointe}"
                    if p.id_piece_jointe is not None and p.type_piece != TypePieceJointe.AUDIO_CR
                    else None
                ),
            }
            for p in rec.pieces_jointes
        ],
    }


def create_mobile_app(
    db: Optional[SAVDatabase] = None,
    stt: Optional[LocalSTTService] = None,
    media_dir: Optional[str | Path] = None,
    jwt_secret: Optional[str] = None,
    static_dir: str | Path = "mobile_web",
    enable_windows_notifications: bool = False,
    notify_fn: Optional[Any] = None,
    notif_interval_sec: Optional[float] = None,
    enable_stt_preload: bool = False,
) -> Starlette:
    """Construit l'application ASGI mobile (injectable pour les tests unitaires)."""
    sav_db = db or SAVDatabase.from_config()
    stt_service = stt or LocalSTTService()
    media_root = Path(media_dir).resolve() if media_dir is not None else sav_db.media_dir.resolve()
    media_root.mkdir(parents=True, exist_ok=True)
    # Rate-limiting login (Phase 3) : max 5 tentatives échouées par 60 s par (ip, login)
    login_failures: Dict[str, List[float]] = {}
    max_login_attempts = 5
    login_window_sec = 60.0

    def _get_client_id(request: Request) -> str:
        peer = request.client.host if request.client else "unknown"
        if peer in ("127.0.0.1", "::1", "testclient"):
            ts_user = (request.headers.get("tailscale-user-login") or "").strip()
            if ts_user:
                return f"ts:{ts_user}"
            xff = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
            if xff:
                return xff
            x_real = (request.headers.get("x-real-ip") or "").strip()
            if x_real:
                return x_real
        return peer

    def _prune_login_failures(now_ts: float) -> None:
        expired = [k for k, v in login_failures.items() if not any(now_ts - ts < login_window_sec for ts in v)]
        for k in expired:
            del login_failures[k]
        while len(login_failures) > MAX_LOGIN_RATE_KEYS:
            login_failures.pop(next(iter(login_failures)))

    async def _read_json_body(request: Request) -> Dict[str, Any]:
        try:
            data = await request.json()
        except Exception as exc:
            raise ValueError("Corps JSON invalide.") from exc
        if not isinstance(data, dict):
            raise ValueError("Un objet JSON est attendu.")
        return data

    def _require_auth(request: Request) -> Dict[str, Any]:
        auth_header = request.headers.get("authorization", "")
        if not auth_header.lower().startswith("bearer "):
            raise PermissionError("Jeton JWT manquant.")
        token = auth_header.split(" ", 1)[1].strip()
        try:
            claims = decode_access_token(token, secret_key=jwt_secret)
        except jwt.InvalidTokenError as exc:
            raise PermissionError("Jeton JWT invalide ou expiré.") from exc

        # Relecture temps réel en base pour révoquer immédiatement comptes désactivés/modifiés
        uid = claims.get("uid")
        sub = claims.get("sub")
        live_user = sav_db.get_utilisateur(
            id_utilisateur=int(uid) if uid is not None else None,
            login=str(sub) if sub else None,
        )
        if live_user is None or not live_user.actif or not utilisateur_a_permission(live_user, "rdv:mobile_access"):
            raise PermissionError("Compte désactivé ou accès mobile révoqué.")
        if live_user.role.value not in ALLOWED_MOBILE_ROLES:
            raise PermissionError("Rôle non autorisé pour l'accès mobile terrain.")

        claims["sub"] = live_user.login
        claims["uid"] = live_user.id_utilisateur
        claims["role"] = live_user.role.value
        claims["id_agent"] = live_user.id_agent
        return claims

    def _profil_agent(id_agent: Optional[int]) -> str:
        if id_agent is None:
            return ""
        for ag in sav_db.lister_agents(actifs_seulement=False):
            if ag.id_agent == id_agent:
                return (ag.profil_technicien or "POLYVALENT").strip().upper()
        return ""

    def _check_reclamation_access(
        claims: Dict[str, Any],
        id_reclamation: int,
        *,
        allow_atelier_scan: bool = False,
    ) -> SAVReclamation:
        rec = sav_db.get_reclamation(id_reclamation)
        if rec is None:
            raise LookupError("Dossier SAV introuvable.")
        if claims["role"] == RoleUtilisateur.TECHNICIEN.value:
            id_ag = claims.get("id_agent")
            if id_ag is None:
                raise PermissionError(
                    "Votre compte technicien n'est associé à aucun agent : "
                    "liez-le dans Configuration → Utilisateurs (Technicien lié)."
                )
            if id_ag in (rec.id_agent_affecte, rec.id_agent_atelier) or any(
                r.id_agent == id_ag for r in rec.rendez_vous
            ):
                return rec
            if allow_atelier_scan and rec.statut_global in ATELIER_STATUTS:
                if _profil_agent(id_ag) in ("USINE", "POLYVALENT"):
                    return rec
            raise PermissionError("Accès interdit : ce dossier n'est pas affecté à votre compte technicien.")
        return rec

    def _valider_combinaison_constats(constats: List[str]) -> Optional[str]:
        s = set(constats)
        if CONSTAT_REGLAGE in s and CONSTAT_RETOUR_ATELIER in s:
            return "Sélection incompatible : choisissez soit 'Réglage effectué sur place', soit 'Retour atelier indispensable'."
        if CONSTAT_REGLAGE in s and CONSTAT_PIECE_CMD in s:
            return "Sélection incompatible : choisissez soit 'Réglage effectué sur place', soit 'Pièce de rechange à commander'."
        return None

    def _requalifier_hors_garantie_si_besoin(
        rec: SAVReclamation,
        constats: List[str],
        claims: Dict[str, Any],
    ) -> SAVReclamation:
        """Si 'Dommage client / hors garantie' est coché, bascule les lignes ERP en HORS_GARANTIE."""
        if CONSTAT_HORS_GARANTIE not in constats or rec.id_reclamation is None:
            return rec
        lignes_a_basculer = [
            {"id_ligne": l.id_ligne, "type_garantie_retenu": TypeGarantie.HORS_GARANTIE}
            for l in rec.lignes
            if l.id_ligne is not None
            and l.type_ligne == TypeLigne.ARTICLE_ERP
            and l.type_garantie_retenu == TypeGarantie.SOUS_GARANTIE
        ]
        if not lignes_a_basculer:
            return rec
        return sav_db.regulariser_dossier(
            id_reclamation=rec.id_reclamation,
            utilisateur=claims["sub"],
            role=RoleUtilisateur(claims["role"]),
            row_version=rec.row_version,
            motif="Constat terrain : dommage client / hors garantie",
            lignes_maj=lignes_a_basculer,
        )

    def _nom_agent(id_agent: Optional[int]) -> Optional[str]:
        if id_agent is None:
            return None
        for ag in sav_db.lister_agents(actifs_seulement=False):
            if ag.id_agent == id_agent:
                return ag.nom_complet
        return None

    # -------------------------------------------------------------------------
    # ROUTES API (§4.3 AGENTS.md)
    # -------------------------------------------------------------------------

    async def api_health(request: Request) -> Response:
        from app_updater import get_mobile_server_version

        return JSONResponse(
            {
                "status": "OK",
                "version": get_mobile_server_version(),
                "bind": f"{BIND_HOST}:{BIND_PORT}",
                "stt_mode": "LOCAL_FASTER_WHISPER",
            }
        )

    async def api_login(request: Request) -> Response:
        import time

        try:
            body = await _read_json_body(request)
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)

        login = str(body.get("login", "")).strip().lower()
        password = str(body.get("password", ""))
        client_id = _get_client_id(request)
        rate_key = f"{client_id}:{login}"

        now_ts = time.monotonic()
        _prune_login_failures(now_ts)
        recent = [ts for ts in login_failures.get(rate_key, []) if now_ts - ts < login_window_sec]
        if len(recent) >= max_login_attempts:
            login_failures[rate_key] = recent
            return JSONResponse(
                {"detail": "Trop de tentatives de connexion. Réessayez dans 1 minute."},
                status_code=429,
            )

        user = sav_db.authentifier_utilisateur(login, password)
        if not user or not utilisateur_a_permission(user, "rdv:mobile_access"):
            recent.append(now_ts)
            login_failures[rate_key] = recent
            return JSONResponse({"detail": "Identifiants invalides ou accès mobile non autorisé."}, status_code=401)

        login_failures.pop(rate_key, None)
        token = create_access_token(user, secret_key=jwt_secret)
        return JSONResponse(
            {
                "access_token": token,
                "token_type": "bearer",
                "user": {
                    "login": user.login,
                    "nom_complet": user.nom_complet,
                    "role": user.role.value,
                    "id_agent": user.id_agent,
                },
            }
        )

    async def api_constats_rapides(request: Request) -> Response:
        try:
            _require_auth(request)
        except PermissionError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=401)
        constats = sav_db.lister_constats_rapides(actifs_seulement=True)
        return JSONResponse(
            [{"id_constat": c.id_constat, "libelle": c.libelle, "ordre": c.ordre} for c in constats]
        )

    async def api_transport_ref(request: Request) -> Response:
        try:
            claims = _require_auth(request)
        except PermissionError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=401)
        chauffeurs: List[str] = []
        vus: set[str] = set()
        for c in sav_db.lister_chauffeurs():
            nom = str(c["nom_complet"]).strip()
            if nom and nom.lower() not in vus:
                chauffeurs.append(nom)
                vus.add(nom.lower())
        chauffeur_defaut = ""
        id_ag_user = claims.get("id_agent")
        for ag in sav_db.lister_agents(profil="DOMICILE"):
            nom = ag.nom_complet.strip()
            if nom and nom.lower() not in vus:
                chauffeurs.append(nom)
                vus.add(nom.lower())
            if id_ag_user is not None and ag.id_agent == id_ag_user:
                chauffeur_defaut = nom
        return JSONResponse(
            {
                "chauffeurs": chauffeurs,
                "chauffeur_defaut": chauffeur_defaut,
                "camions": [
                    f"{cm['matricule']} ({cm['libelle']})" if cm.get("libelle") else cm["matricule"]
                    for cm in sav_db.lister_camions()
                ],
            }
        )

    async def api_mes_visites(request: Request) -> Response:
        try:
            claims = _require_auth(request)
        except PermissionError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=401)

        if claims["role"] == RoleUtilisateur.TECHNICIEN.value and claims.get("id_agent") is None:
            return JSONResponse(
                {
                    "visites": [],
                    "warning": (
                        "Votre compte technicien n'est lié à aucun agent. "
                        "Demandez à l'administrateur de renseigner « Technicien lié (web) » dans Configuration → Utilisateurs."
                    ),
                }
            )
        id_agent = claims.get("id_agent") if claims["role"] == RoleUtilisateur.TECHNICIEN.value else None
        filtre_mission = (request.query_params.get("type_mission") or "").strip().upper()
        statuts_terrain = (
            StatutDossier.RDV_VISITE_PLANIFIE,
            StatutDossier.VISITE_EFFECTUEE,
            StatutDossier.ENLEVEMENT_PLANIFIE,
            StatutDossier.RDV_LIVRAISON_PLANIFIE,
            StatutDossier.RESTITUTION_SANS_REPARATION,
            StatutDossier.IRREPARABLE,
        )
        visites: List[Dict[str, Any]] = []
        for st in statuts_terrain:
            t_mission = _type_mission_from_statut(st)
            if filtre_mission and filtre_mission != "TOUTES" and t_mission != filtre_mission:
                continue
            for item in sav_db.lister_reclamations(statut=st, id_agent_affecte=id_agent):
                item["type_mission"] = t_mission
                rec_full = sav_db.get_reclamation(int(item["id_reclamation"]))
                if rec_full is not None:
                    fin = _resume_financier(rec_full)
                    item["adresse_intervention"] = rec_full.adresse_intervention or rec_full.client.adresse
                    item["est_payant"] = fin["est_payant"]
                    item["peut_remettre"] = fin["peut_remettre"]
                    item["reste_a_payer"] = fin["reste_a_payer"]
                    item["reste_a_payer_affiche"] = fin["reste_a_payer_affiche"]
                visites.append(item)
        return JSONResponse({"visites": visites})

    async def api_historique_visites(request: Request) -> Response:
        """Retourne les anciennes opérations (dossiers clôturés, annulés ou transférés en atelier)."""
        try:
            claims = _require_auth(request)
        except PermissionError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=401)

        if claims["role"] == RoleUtilisateur.TECHNICIEN.value and claims.get("id_agent") is None:
            return JSONResponse({"operations": []})

        id_agent = claims.get("id_agent") if claims["role"] == RoleUtilisateur.TECHNICIEN.value else None
        statuts_historique = (
            StatutDossier.CLOTURE_LIVRE,
            StatutDossier.REPARE,
            StatutDossier.EN_REPARATION,
            StatutDossier.ATTENTE_PIECES,
            StatutDossier.ATTENTE_ACCORD_DEVIS,
            StatutDossier.EN_DIAGNOSTIC,
            StatutDossier.RECU_USINE,
            StatutDossier.BON_RETOUR_EMIS,
            StatutDossier.ANNULE,
        )
        operations: List[Dict[str, Any]] = []
        vus: set[int] = set()
        for st in statuts_historique:
            for item in sav_db.lister_reclamations(statut=st, id_agent_affecte=id_agent):
                rid = int(item["id_reclamation"])
                if rid in vus:
                    continue
                vus.add(rid)
                rec_full = sav_db.get_reclamation(rid)
                if rec_full is not None:
                    fin = _resume_financier(rec_full)
                    item["adresse_intervention"] = rec_full.adresse_intervention or rec_full.client.adresse
                    item["date_cloture"] = (
                        rec_full.date_cloture.isoformat(timespec="minutes") if rec_full.date_cloture else None
                    )
                    item["est_payant"] = fin["est_payant"]
                    item["peut_remettre"] = fin["peut_remettre"]
                    item["reste_a_payer_affiche"] = fin["reste_a_payer_affiche"]
                    item["documents"] = [
                        {
                            "id_document": d.id_document,
                            "type_document": d.type_document.value,
                            "numero_document": d.numero_document,
                        }
                        for d in rec_full.documents
                        if d.statut_document not in STATUTS_DOCUMENT_INACTIFS and d.id_document is not None
                    ]
                operations.append(item)
        operations.sort(key=lambda x: str(x.get("date_cloture") or x.get("date_creation") or ""), reverse=True)
        return JSONResponse({"operations": operations[:50]})

    async def api_detail_visite(request: Request) -> Response:
        try:
            claims = _require_auth(request)
            rec = _check_reclamation_access(claims, int(request.path_params["id_reclamation"]))
        except PermissionError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=403)
        except LookupError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=404)
        return JSONResponse(_serialize_reclamation_detail(rec))

    async def api_statut_rdv(request: Request) -> Response:
        try:
            claims = _require_auth(request)
            id_rec = int(request.path_params["id_reclamation"])
            _check_reclamation_access(claims, id_rec)
        except PermissionError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=403)
        except LookupError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=404)

        try:
            body = await _read_json_body(request)
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)
        statut_str = str(body.get("statut_rdv", "CLIENT_ABSENT")).upper()
        if statut_str not in (StatutRdv.CLIENT_ABSENT.value, StatutRdv.REPORTE.value):
            return JSONResponse({"detail": "statut_rdv doit être CLIENT_ABSENT ou REPORTE."}, status_code=400)

        rec_cur = sav_db.get_reclamation(id_rec)
        raw_trdv = str(body.get("type_rdv") or "").strip().upper()
        if raw_trdv in ("VISITE", "ENLEVEMENT", "LIVRAISON"):
            type_rdv_eff = TypeRdv(raw_trdv)
        elif rec_cur and rec_cur.statut_global == StatutDossier.ENLEVEMENT_PLANIFIE:
            type_rdv_eff = TypeRdv.ENLEVEMENT
        elif rec_cur and rec_cur.statut_global == StatutDossier.RDV_LIVRAISON_PLANIFIE:
            type_rdv_eff = TypeRdv.LIVRAISON
        else:
            type_rdv_eff = TypeRdv.VISITE

        id_rdv = sav_db.enregistrer_cr_visite(
            id_reclamation=id_rec,
            id_agent=claims.get("id_agent"),
            statut_rdv=StatutRdv(statut_str),
            compte_rendu=body.get("commentaire") or f"Signalé {statut_str} depuis mobile",
            canal_saisie=CanalSaisie.MOBILE_PWA,
            type_rdv=type_rdv_eff,
        )
        return JSONResponse({"id_rdv": id_rdv, "statut_rdv": statut_str})

    async def api_audio_cr(request: Request) -> Response:
        try:
            claims = _require_auth(request)
            id_rec = int(request.path_params["id_reclamation"])
            _check_reclamation_access(claims, id_rec)
        except PermissionError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=403)
        except LookupError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=404)

        form = await request.form()
        upload = form.get("audio")
        if upload is None or not hasattr(upload, "read"):
            return JSONResponse({"detail": "Champ multipart 'audio' requis."}, status_code=400)

        raw_bytes = await upload.read()
        filename = getattr(upload, "filename", "memo.webm") or "memo.webm"
        content_type = getattr(upload, "content_type", None)
        language_hint = form.get("langue") or form.get("language")

        try:
            ext = validate_audio_upload(filename, content_type, len(raw_bytes))
        except AudioValidationError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)

        # Transcription & vérification de durée AVANT d'archiver en base (évite entrées orphelines)
        audio_dir = media_root / "audio"
        audio_dir.mkdir(parents=True, exist_ok=True)
        audio_file = audio_dir / f"cr_{id_rec}_{uuid.uuid4().hex[:8]}{ext}"
        audio_file.write_bytes(raw_bytes)

        try:
            stt_res = await stt_service.transcribe_file(
                str(audio_file),
                language_hint=str(language_hint) if language_hint else None,
            )
        except AudioValidationError as exc:
            audio_file.unlink(missing_ok=True)
            return JSONResponse({"detail": str(exc)}, status_code=400)
        except STTUnavailableError as exc:
            audio_file.unlink(missing_ok=True)
            logging.getLogger("sav.server").warning("STT indisponible : %s", exc)
            return JSONResponse({"detail": "Service de transcription local indisponible."}, status_code=503)
        except Exception as exc:
            audio_file.unlink(missing_ok=True)
            logging.getLogger("sav.server").exception("Erreur transcription audio (dossier %s)", id_rec)
            return JSONResponse({"detail": f"Échec transcription locale : {exc}"}, status_code=503)

        pj = sav_db.ajouter_piece_jointe(
            SAVPieceJointe(
                id_reclamation=id_rec,
                type_piece=TypePieceJointe.AUDIO_CR,
                chemin_fichier=str(audio_file),
                nom_original=filename,
                ajoute_par=claims["sub"],
            )
        )

        sav_db.enregistrer_cr_visite(
            id_reclamation=id_rec,
            id_agent=claims.get("id_agent"),
            statut_rdv=StatutRdv.REALISE,
            compte_rendu=stt_res["compte_rendu_propose"],
            transcription_brute=stt_res["transcription_brute"],
            chemin_audio_cr=str(audio_file),
            canal_saisie=CanalSaisie.MOBILE_PWA,
        )

        return JSONResponse(
            {
                "transcription_brute": stt_res["transcription_brute"],
                "compte_rendu_propose": stt_res["compte_rendu_propose"],
                "langue_detectee": stt_res["langue_detectee"],
                "duration_sec": stt_res["duration_sec"],
                "id_piece_jointe": pj.id_piece_jointe,
                "nom_fichier": audio_file.name,
            }
        )

    async def api_photos(request: Request) -> Response:
        try:
            claims = _require_auth(request)
            id_rec = int(request.path_params["id_reclamation"])
            _check_reclamation_access(claims, id_rec)
        except PermissionError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=403)
        except LookupError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=404)

        form = await request.form()
        upload = form.get("photo")
        if upload is None or not hasattr(upload, "read"):
            return JSONResponse({"detail": "Champ multipart 'photo' requis."}, status_code=400)

        type_str = str(form.get("type_piece", TypePieceJointe.PHOTO_DEFAUT.value)).upper()
        if type_str not in (TypePieceJointe.PHOTO_DEFAUT.value, TypePieceJointe.PHOTO_APRES.value, TypePieceJointe.PHOTO_RECEPTION.value):
            return JSONResponse({"detail": "Type photo invalide."}, status_code=400)

        raw_bytes = await upload.read()
        if not raw_bytes:
            return JSONResponse({"detail": "Photo vide."}, status_code=400)
        if len(raw_bytes) > MAX_PHOTO_BYTES:
            return JSONResponse({"detail": "Photo trop volumineuse (max 10 Mo)."}, status_code=400)

        dest = media_root / "photos" / f"rec_{id_rec}_{uuid.uuid4().hex[:8]}.jpg"
        try:
            _compress_image_to_jpeg(raw_bytes, dest)
        except Exception:
            dest.unlink(missing_ok=True)
            return JSONResponse({"detail": "Fichier image invalide ou résolution excessive."}, status_code=400)

        pj = sav_db.ajouter_piece_jointe(
            SAVPieceJointe(
                id_reclamation=id_rec,
                type_piece=TypePieceJointe(type_str),
                chemin_fichier=str(dest),
                nom_original=getattr(upload, "filename", dest.name) or dest.name,
                ajoute_par=claims["sub"],
            )
        )
        return JSONResponse({"id_piece_jointe": pj.id_piece_jointe, "nom_fichier": dest.name, "url": f"/api/pieces-jointes/{pj.id_piece_jointe}"})

    async def api_compte_rendu(request: Request) -> Response:
        try:
            claims = _require_auth(request)
            id_rec = int(request.path_params["id_reclamation"])
            rec = _check_reclamation_access(claims, id_rec)
        except PermissionError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=403)
        except LookupError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=404)

        try:
            body = await _read_json_body(request)
            dt_passage = _parse_iso_datetime(body.get("date_passage_reelle"))
            dt_next_deb = _parse_iso_datetime(body.get("date_nouvelle_visite_debut"))
            dt_next_fin = _parse_iso_datetime(body.get("date_nouvelle_visite_fin"))
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)

        row_version = int(body.get("row_version", -1))
        if row_version != rec.row_version:
            return JSONResponse(
                {"detail": f"Conflit de modification concurrente (version attendue {row_version}, actuelle {rec.row_version})."},
                status_code=409,
            )

        constats = [str(c).strip() for c in (body.get("constats_rapides") or []) if str(c).strip()]
        err_comb = _valider_combinaison_constats(constats)
        if err_comb:
            return JSONResponse({"detail": err_comb}, status_code=400)

        compte_rendu = body.get("compte_rendu")
        transcription_brute = body.get("compte_rendu_transcription_brute")
        statut_cible_str = str(body.get("statut_cible", StatutDossier.VISITE_EFFECTUEE.value)).upper()
        if statut_cible_str not in (
            StatutDossier.VISITE_EFFECTUEE.value,
            StatutDossier.RDV_VISITE_PLANIFIE.value,
            StatutDossier.CLOTURE_LIVRE.value,
            StatutDossier.ATTENTE_ACCORD_DEVIS.value,
        ):
            return JSONResponse({"detail": "statut_cible non autorisé pour un compte-rendu visite."}, status_code=400)

        sig_dest: Optional[Path] = None
        sig_path_str: Optional[str] = None
        pj_sig: Optional[SAVPieceJointe] = None
        if body.get("signature_base64"):
            sig_dest = media_root / "signatures" / f"sig_cr_{id_rec}_{uuid.uuid4().hex[:8]}.png"
            try:
                _save_base64_signature_png(str(body["signature_base64"]), sig_dest)
            except Exception:
                sig_dest.unlink(missing_ok=True)
                return JSONResponse({"detail": "Signature PNG invalide."}, status_code=400)
            sig_path_str = str(sig_dest)
            pj_sig = SAVPieceJointe(
                id_reclamation=id_rec,
                type_piece=TypePieceJointe.SIGNATURE_CLIENT,
                chemin_fichier=sig_path_str,
                nom_original=sig_dest.name,
                ajoute_par=claims["sub"],
            )

        role = RoleUtilisateur(claims["role"])
        statut_cible = StatutDossier(statut_cible_str)

        # Requalification automatique en HORS_GARANTIE si "Dommage client / hors garantie" est sélectionné
        try:
            rec = _requalifier_hors_garantie_si_besoin(rec, constats, claims)
        except (OptimisticLockError, WorkflowError) as exc:
            if sig_dest:
                sig_dest.unlink(missing_ok=True)
            return JSONResponse({"detail": str(exc)}, status_code=400)

        # Cas spécial : Pièce de rechange à commander -> nouvelle visite à domicile à pourvoir
        if statut_cible == StatutDossier.RDV_VISITE_PLANIFIE:
            if dt_next_deb is None:
                dt_next_deb = (datetime.now() + timedelta(days=2)).replace(hour=9, minute=0, second=0, microsecond=0)
            if dt_next_fin is None:
                dt_next_fin = dt_next_deb + timedelta(hours=2)
            if dt_next_fin <= dt_next_deb:
                if sig_dest:
                    sig_dest.unlink(missing_ok=True)
                return JSONResponse({"detail": "L'heure de fin de la nouvelle visite doit être après le début."}, status_code=400)

            agent_visite = rec.id_agent_affecte or claims.get("id_agent")
            try:
                if pj_sig is not None:
                    sav_db.ajouter_piece_jointe(pj_sig)
                sav_db.enregistrer_cr_visite(
                    id_reclamation=id_rec,
                    id_agent=agent_visite,
                    statut_rdv=StatutRdv.REALISE,
                    constats_rapides=constats,
                    compte_rendu=compte_rendu or CONSTAT_PIECE_CMD,
                    transcription_brute=transcription_brute,
                    signature_client_chemin=sig_path_str,
                    canal_saisie=CanalSaisie.MOBILE_PWA,
                    date_passage_reelle=dt_passage or datetime.now(),
                )
                sav_db.planifier_rdv(
                    SAVRendezVous(
                        id_reclamation=id_rec,
                        type_rdv=TypeRdv.VISITE,
                        date_debut=dt_next_deb,
                        date_fin=dt_next_fin,
                        id_agent=agent_visite,
                        adresse=rec.adresse_intervention or rec.client.adresse,
                        constats_rapides=constats,
                        compte_rendu=compte_rendu or "Nouvelle visite à pourvoir (pièce à commander)",
                        canal_saisie=CanalSaisie.MOBILE_PWA,
                    )
                )
                if rec.statut_global == StatutDossier.RDV_VISITE_PLANIFIE:
                    current = sav_db.changer_statut(
                        id_reclamation=id_rec,
                        nouveau_statut=StatutDossier.RDV_VISITE_PLANIFIE,
                        utilisateur=claims["sub"],
                        role=role,
                        row_version=rec.row_version,
                        commentaire=(
                            f"Pièce de rechange à commander — nouvelle visite planifiée le "
                            f"{dt_next_deb.strftime('%d/%m/%Y à %H:%M')}"
                        ),
                    )
                else:
                    current = sav_db.get_reclamation(id_rec) or rec
            except (ScheduleConflictError, WorkflowError) as exc:
                if sig_dest:
                    sig_dest.unlink(missing_ok=True)
                return JSONResponse({"detail": str(exc)}, status_code=400)
            except OptimisticLockError as exc:
                if sig_dest:
                    sig_dest.unlink(missing_ok=True)
                return JSONResponse({"detail": str(exc)}, status_code=409)

            out_vis = media_root / "pdfs" / f"VISITE-{current.numero_dossier}.pdf"
            nom_soc = sav_db.get_nom_societe_polysoft()
            entete = sav_db.get_entete_polysoft(current.magasin_bc_erp)
            constats_ref = [c.libelle for c in sav_db.lister_constats_rapides(actifs_seulement=True)]
            generer_fiche_visite_pdf(
                current,
                out_vis,
                nom_societe=nom_soc,
                entete_lignes=entete or None,
                nom_technicien=_nom_agent(current.id_agent_affecte),
                constats_reference=constats_ref or None,
            )
            return JSONResponse(
                {
                    "id_reclamation": id_rec,
                    "statut_global": current.statut_global.value,
                    "row_version": current.row_version,
                    "date_nouvelle_visite": dt_next_deb.isoformat(timespec="minutes"),
                    "message": f"Nouvelle visite planifiée le {dt_next_deb.strftime('%d/%m/%Y à %H:%M')}.",
                }
            )

        statuts_seq: List[StatutDossier] = []
        comms_seq: List[str] = []
        if rec.statut_global == StatutDossier.RDV_VISITE_PLANIFIE:
            statuts_seq.append(StatutDossier.VISITE_EFFECTUEE)
            comms_seq.append(compte_rendu or "Visite effectuée (Mobile PWA)")
        if statut_cible != StatutDossier.VISITE_EFFECTUEE or rec.statut_global != StatutDossier.RDV_VISITE_PLANIFIE:
            statuts_seq.append(statut_cible)
            comms_seq.append(compte_rendu or "Sortie de visite mobile")

        doc_bl_existant: Optional[SAVDocument] = None
        if statut_cible == StatutDossier.CLOTURE_LIVRE:
            doc_bl_existant = sav_db.get_document_actif(id_rec, TypeDocument.BL_REPARATION)
            if doc_bl_existant is None:
                ok_bl, msg_bl = sav_db.peut_creer_document(
                    id_rec, TypeDocument.BL_REPARATION, statut_simule=StatutDossier.CLOTURE_LIVRE
                )
                if not ok_bl:
                    if sig_dest:
                        sig_dest.unlink(missing_ok=True)
                    return JSONResponse({"detail": msg_bl}, status_code=400)

        try:
            current = sav_db.appliquer_cr_et_statut(
                id_reclamation=id_rec,
                statuts_successifs=statuts_seq,
                utilisateur=claims["sub"],
                role=role,
                row_version=rec.row_version,
                id_agent=claims.get("id_agent"),
                constats_rapides=constats,
                compte_rendu=compte_rendu,
                transcription_brute=transcription_brute,
                signature_client_chemin=sig_path_str,
                canal_saisie=CanalSaisie.MOBILE_PWA,
                commentaires_statut=comms_seq,
                piece_signature=pj_sig,
                date_passage_reelle=dt_passage or datetime.now(),
            )
        except OptimisticLockError as exc:
            if sig_dest:
                sig_dest.unlink(missing_ok=True)
            return JSONResponse({"detail": str(exc)}, status_code=409)
        except WorkflowError as exc:
            if sig_dest:
                sig_dest.unlink(missing_ok=True)
            return JSONResponse({"detail": str(exc)}, status_code=400)

        payload: Dict[str, Any] = {
            "id_reclamation": id_rec,
            "statut_global": current.statut_global.value,
            "row_version": current.row_version,
        }
        if current.statut_global == StatutDossier.CLOTURE_LIVRE:
            doc_bl = doc_bl_existant or sav_db.get_document_actif(id_rec, TypeDocument.BL_REPARATION)
            if doc_bl is None:
                chauffeur_bl = _nom_agent(current.id_agent_affecte)
                doc_bl = SAVDocument(
                    id_reclamation=id_rec,
                    id_site=current.id_site,
                    type_document=TypeDocument.BL_REPARATION,
                    numero_document="",
                    signature_client_chemin=sig_path_str,
                    chauffeur=chauffeur_bl,
                    canal_emission=CanalSaisie.MOBILE_PWA,
                )
                try:
                    doc_bl = sav_db.creer_document(doc_bl, utilisateur=claims["sub"])
                except WorkflowError as exc:
                    return JSONResponse({"detail": str(exc)}, status_code=400)
            pdf_path = media_root / "pdfs" / f"{doc_bl.numero_document}.pdf"
            nom_soc = sav_db.get_nom_societe_polysoft()
            entete = sav_db.get_entete_polysoft(current.magasin_bc_erp)
            generer_bl_reparation_pdf(current, doc_bl, pdf_path, nom_societe=nom_soc, entete_lignes=entete or None)
            sav_db.maj_chemin_pdf_document(doc_bl.id_document, str(pdf_path))  # type: ignore[arg-type]
            payload["type_document"] = doc_bl.type_document.value
            payload["id_document"] = doc_bl.id_document
            payload["numero_document"] = doc_bl.numero_document
            payload["pdf_url"] = f"/api/documents/{doc_bl.id_document}/pdf"

        return JSONResponse(payload)

    async def api_bon_retour(request: Request) -> Response:
        try:
            claims = _require_auth(request)
            id_rec = int(request.path_params["id_reclamation"])
            rec = _check_reclamation_access(claims, id_rec)
        except PermissionError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=403)
        except LookupError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=404)

        try:
            body = await _read_json_body(request)
            dt_passage = _parse_iso_datetime(body.get("date_passage_reelle"))
            dt_enlev_deb = _parse_iso_datetime(body.get("date_enlevement_debut"))
            dt_enlev_fin = _parse_iso_datetime(body.get("date_enlevement_fin"))
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)

        row_version = int(body.get("row_version", rec.row_version))
        if row_version != rec.row_version:
            return JSONResponse(
                {"detail": f"Conflit de modification concurrente (version attendue {row_version}, actuelle {rec.row_version})."},
                status_code=409,
            )

        constats = [str(c).strip() for c in (body.get("constats_rapides") or []) if str(c).strip()]
        err_comb = _valider_combinaison_constats(constats)
        if err_comb:
            return JSONResponse({"detail": err_comb}, status_code=400)

        compte_rendu = body.get("compte_rendu") or ""
        emporte = bool(body.get("emporte_immediatement", True))
        chauffeur = str(body.get("chauffeur") or "").strip() or None
        camion = str(body.get("camion") or "").strip() or None

        raw_type_doc = str(body.get("type_document") or "").strip().upper()
        if raw_type_doc == TypeDocument.BON_ENLEVEMENT.value or (raw_type_doc == "" and not emporte):
            doc_type = TypeDocument.BON_ENLEVEMENT
            emporte = False
        elif raw_type_doc in ("", TypeDocument.BON_RETOUR.value):
            doc_type = TypeDocument.BON_RETOUR
            emporte = True
        else:
            return JSONResponse({"detail": "type_document doit être BON_RETOUR ou BON_ENLEVEMENT."}, status_code=400)

        if doc_type == TypeDocument.BON_ENLEVEMENT:
            if dt_enlev_deb is None:
                dt_enlev_deb = (datetime.now() + timedelta(days=1)).replace(hour=9, minute=0, second=0, microsecond=0)
            if dt_enlev_fin is None:
                dt_enlev_fin = dt_enlev_deb + timedelta(hours=2)
            if dt_enlev_fin <= dt_enlev_deb:
                return JSONResponse({"detail": "L'heure de fin d'enlèvement doit être après l'heure de début."}, status_code=400)

        date_retour: Optional[date] = None
        if body.get("date_retour_previsionnelle"):
            date_retour = date.fromisoformat(str(body["date_retour_previsionnelle"])[:10])
        elif body.get("delai_jours") is not None:
            delai = int(body["delai_jours"])
            date_retour = date.today() + timedelta(days=max(1, min(delai, 90)))

        sig_dest_br: Optional[Path] = None
        sig_path_str: Optional[str] = None
        pj_sig_br: Optional[SAVPieceJointe] = None
        if body.get("signature_base64"):
            prefix_sig = "sig_be" if doc_type == TypeDocument.BON_ENLEVEMENT else "sig_br"
            sig_dest_br = media_root / "signatures" / f"{prefix_sig}_{id_rec}_{uuid.uuid4().hex[:8]}.png"
            try:
                _save_base64_signature_png(str(body["signature_base64"]), sig_dest_br)
            except Exception:
                sig_dest_br.unlink(missing_ok=True)
                return JSONResponse({"detail": "Signature PNG invalide."}, status_code=400)
            sig_path_str = str(sig_dest_br)
            pj_sig_br = SAVPieceJointe(
                id_reclamation=id_rec,
                type_piece=TypePieceJointe.SIGNATURE_CLIENT,
                chemin_fichier=sig_path_str,
                nom_original=sig_dest_br.name,
                ajoute_par=claims["sub"],
            )

        role = RoleUtilisateur(claims["role"])
        cible = StatutDossier.BON_RETOUR_EMIS if emporte else StatutDossier.ENLEVEMENT_PLANIFIE

        # Requalification automatique en HORS_GARANTIE si "Dommage client / hors garantie" est coché
        try:
            rec = _requalifier_hors_garantie_si_besoin(rec, constats, claims)
        except (OptimisticLockError, WorkflowError) as exc:
            if sig_dest_br:
                sig_dest_br.unlink(missing_ok=True)
            return JSONResponse({"detail": str(exc)}, status_code=400)

        statuts_br: List[StatutDossier] = []
        comms_br: List[str] = []
        if rec.statut_global == StatutDossier.RDV_VISITE_PLANIFIE:
            statuts_br.append(StatutDossier.VISITE_EFFECTUEE)
            comms_br.append("Visite effectuée — retour atelier requis")
        statuts_br.append(cible)
        comms_br.append(
            "Enlèvement par camion planifié (Mobile PWA)"
            if doc_type == TypeDocument.BON_ENLEVEMENT
            else "Bon de Retour émis sur site (Mobile PWA)"
        )

        doc_existant = sav_db.get_document_actif(id_rec, doc_type)
        if doc_existant is None:
            ok_doc, msg_doc = sav_db.peut_creer_document(id_rec, doc_type, statut_simule=cible)
            if not ok_doc:
                if sig_dest_br:
                    sig_dest_br.unlink(missing_ok=True)
                return JSONResponse({"detail": msg_doc}, status_code=400)

        try:
            if dt_enlev_deb is not None:
                sav_db.planifier_rdv(
                    SAVRendezVous(
                        id_reclamation=id_rec,
                        type_rdv=TypeRdv.ENLEVEMENT,
                        date_debut=dt_enlev_deb,
                        date_fin=dt_enlev_fin or (dt_enlev_deb + timedelta(hours=2)),
                        id_agent=rec.id_agent_affecte or claims.get("id_agent"),
                        adresse=rec.adresse_intervention or rec.client.adresse,
                        constats_rapides=constats,
                        compte_rendu=compte_rendu or "Enlèvement camion planifié depuis mobile",
                        canal_saisie=CanalSaisie.MOBILE_PWA,
                    )
                )

            current = sav_db.appliquer_cr_et_statut(
                id_reclamation=id_rec,
                statuts_successifs=statuts_br,
                utilisateur=claims["sub"],
                role=role,
                row_version=rec.row_version,
                id_agent=claims.get("id_agent"),
                constats_rapides=constats,
                compte_rendu=compte_rendu,
                signature_client_chemin=sig_path_str,
                canal_saisie=CanalSaisie.MOBILE_PWA,
                commentaires_statut=comms_br,
                piece_signature=pj_sig_br,
                date_passage_reelle=dt_passage or datetime.now(),
            )
        except OptimisticLockError as exc:
            if sig_dest_br:
                sig_dest_br.unlink(missing_ok=True)
            return JSONResponse({"detail": str(exc)}, status_code=409)
        except (WorkflowError, ScheduleConflictError) as exc:
            if sig_dest_br:
                sig_dest_br.unlink(missing_ok=True)
            return JSONResponse({"detail": str(exc)}, status_code=400)

        if not chauffeur:
            chauffeur = _nom_agent(current.id_agent_affecte)

        doc = doc_existant or sav_db.get_document_actif(id_rec, doc_type)
        if doc is None:
            doc = SAVDocument(
                id_reclamation=id_rec,
                id_site=current.id_site,
                type_document=doc_type,
                numero_document="",
                date_retour_previsionnelle=date_retour if doc_type == TypeDocument.BON_RETOUR else None,
                signature_client_chemin=sig_path_str,
                chauffeur=chauffeur,
                camion=camion,
                canal_emission=CanalSaisie.MOBILE_PWA,
            )
            doc = sav_db.creer_document(doc, utilisateur=claims["sub"])

        pdf_path = media_root / "pdfs" / f"{doc.numero_document}.pdf"
        nom_soc = sav_db.get_nom_societe_polysoft()
        entete = sav_db.get_entete_polysoft(current.magasin_bc_erp)
        if doc_type == TypeDocument.BON_ENLEVEMENT:
            generer_bon_enlevement_pdf(current, doc, pdf_path, nom_societe=nom_soc, entete_lignes=entete or None)
        else:
            generer_bon_retour_pdf(current, doc, pdf_path, nom_societe=nom_soc, entete_lignes=entete or None)
        sav_db.maj_chemin_pdf_document(doc.id_document, str(pdf_path))  # type: ignore[arg-type]

        return JSONResponse(
            {
                "id_document": doc.id_document,
                "type_document": doc.type_document.value,
                "numero_document": doc.numero_document,
                "date_retour_previsionnelle": date_retour.isoformat() if date_retour else None,
                "date_enlevement_prevue": dt_enlev_deb.isoformat(timespec="minutes") if dt_enlev_deb else None,
                "statut_global": current.statut_global.value,
                "row_version": current.row_version,
                "pdf_url": f"/api/documents/{doc.id_document}/pdf",
            },
            status_code=201,
        )

    async def api_document_pdf(request: Request) -> Response:
        try:
            claims = _require_auth(request)
        except PermissionError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=401)

        id_doc = int(request.path_params["id_document"])
        doc = sav_db.get_document(id_doc)
        if doc is None:
            return JSONResponse({"detail": "Document introuvable en base."}, status_code=404)

        try:
            rec = _check_reclamation_access(claims, doc.id_reclamation)
        except PermissionError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=403)
        except LookupError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=404)

        pdf_file: Optional[Path] = None
        if doc.chemin_pdf:
            raw_pdf = doc.chemin_pdf.strip()
            cand = Path(raw_pdf)
            norm_name = Path(raw_pdf.replace("\\", "/")).name
            if cand.is_file():
                pdf_file = cand
            else:
                alt_pdf = media_root / "pdfs" / norm_name
                if alt_pdf.is_file():
                    pdf_file = alt_pdf

        # Régénération à la volée depuis la base si le fichier est absent sur disque
        if pdf_file is None:
            safe_num = (doc.numero_document or f"DOC-{id_doc}").replace("/", "_").replace("\\", "_")
            out_pdf = media_root / "pdfs" / f"{safe_num}.pdf"
            nom_soc = sav_db.get_nom_societe_polysoft()
            entete = sav_db.get_entete_polysoft(rec.magasin_bc_erp)

            if doc.type_document == TypeDocument.FICHE_PRISE_EN_CHARGE:
                generer_fiche_prise_en_charge_pdf(
                    rec, doc, out_pdf, nom_societe=nom_soc, entete_lignes=entete or None
                )
            else:
                # Couvre BON_RETOUR, BON_ENLEVEMENT, BL_REPARATION et DEVIS_SAV
                generer_document_pdf(
                    rec, doc, out_pdf, nom_societe=nom_soc, entete_lignes=entete or None
                )

            if doc.id_document is not None:
                sav_db.maj_chemin_pdf_document(doc.id_document, str(out_pdf.resolve()))
            pdf_file = out_pdf

        return FileResponse(
            str(pdf_file),
            media_type="application/pdf",
            filename=f"{doc.numero_document}.pdf",
        )

    async def api_piece_jointe_image(request: Request) -> Response:
        try:
            claims = _require_auth(request)
        except PermissionError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=401)

        id_pj = int(request.path_params["id_piece_jointe"])
        with sav_db._connection() as conn:
            row = conn.execute(
                "SELECT id_reclamation, type, chemin_fichier, nom_original FROM sav_pieces_jointes WHERE id_piece_jointe = ?",
                (id_pj,),
            ).fetchone()
        if row is None:
            return JSONResponse({"detail": "Pièce jointe introuvable."}, status_code=404)
        if row["type"] == TypePieceJointe.AUDIO_CR.value:
            return JSONResponse({"detail": "Ce fichier n'est pas une image."}, status_code=400)

        try:
            _check_reclamation_access(claims, int(row["id_reclamation"]))
        except PermissionError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=403)
        except LookupError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=404)

        raw_str = str(row["chemin_fichier"]).strip()
        raw_p = Path(raw_str)
        norm_p = Path(raw_str.replace("\\", "/"))
        candidates = [
            raw_p,
            norm_p,
            media_root / norm_p,
            media_root.parent / norm_p,
            media_root / "photos" / norm_p.name,
            media_root / "signatures" / norm_p.name,
        ]
        found = next((c for c in candidates if c.is_file()), None)
        if found is None:
            return JSONResponse({"detail": "Fichier image absent sur disque."}, status_code=404)
        ext = found.suffix.lower()
        mime = {".png": "image/png", ".webp": "image/webp", ".bmp": "image/bmp"}.get(ext, "image/jpeg")
        return FileResponse(str(found), media_type=mime, filename=row["nom_original"] or found.name)


    async def api_confirmer_enlevement(request: Request) -> Response:
        """Confirmation terrain de l'enlèvement par camion : signe le BE-, marque le RDV réalisé et passe à BON_RETOUR_EMIS (+ BR-)."""
        try:
            claims = _require_auth(request)
            id_rec = int(request.path_params["id_reclamation"])
            rec = _check_reclamation_access(claims, id_rec)
        except PermissionError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=403)
        except LookupError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=404)

        try:
            body = await _read_json_body(request)
            dt_passage = _parse_iso_datetime(body.get("date_passage_reelle"))
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)

        row_version = int(body.get("row_version", rec.row_version))
        if row_version != rec.row_version:
            return JSONResponse(
                {"detail": f"Conflit de modification concurrente (version attendue {row_version}, actuelle {rec.row_version})."},
                status_code=409,
            )

        if rec.statut_global not in (StatutDossier.ENLEVEMENT_PLANIFIE, StatutDossier.BON_RETOUR_EMIS):
            return JSONResponse(
                {
                    "detail": (
                        f"Confirmation d'enlèvement impossible au statut {rec.statut_global.value} "
                        "(attendu : ENLEVEMENT_PLANIFIE ou BON_RETOUR_EMIS)."
                    )
                },
                status_code=400,
            )

        chauffeur = str(body.get("chauffeur") or "").strip() or _nom_agent(claims.get("id_agent")) or _nom_agent(rec.id_agent_affecte)
        camion = str(body.get("camion") or "").strip() or None
        commentaire = str(body.get("commentaire") or "").strip() or "Article enlevé chez le client (Mobile PWA)"
        generer_br = bool(body.get("generer_br", True))

        sig_dest: Optional[Path] = None
        sig_path_str: Optional[str] = None
        if body.get("signature_base64"):
            sig_dest = media_root / "signatures" / f"sig_enlev_{id_rec}_{uuid.uuid4().hex[:8]}.png"
            try:
                _save_base64_signature_png(str(body["signature_base64"]), sig_dest)
            except Exception:
                sig_dest.unlink(missing_ok=True)
                return JSONResponse({"detail": "Signature PNG invalide."}, status_code=400)
            sig_path_str = str(sig_dest.resolve())

        role = RoleUtilisateur(claims["role"])
        current = rec
        if rec.statut_global == StatutDossier.ENLEVEMENT_PLANIFIE:
            try:
                current = sav_db.changer_statut(
                    id_reclamation=id_rec,
                    nouveau_statut=StatutDossier.BON_RETOUR_EMIS,
                    utilisateur=claims["sub"],
                    role=role,
                    row_version=rec.row_version,
                    commentaire=commentaire,
                )
            except OptimisticLockError as exc:
                if sig_dest:
                    sig_dest.unlink(missing_ok=True)
                return JSONResponse({"detail": str(exc)}, status_code=409)
            except WorkflowError as exc:
                if sig_dest:
                    sig_dest.unlink(missing_ok=True)
                return JSONResponse({"detail": str(exc)}, status_code=400)

        if sig_dest is not None and sig_path_str is not None:
            sav_db.ajouter_piece_jointe(
                SAVPieceJointe(
                    id_reclamation=id_rec,
                    type_piece=TypePieceJointe.SIGNATURE_CLIENT,
                    chemin_fichier=sig_path_str,
                    nom_original=sig_dest.name,
                    ajoute_par=claims["sub"],
                )
            )

        sav_db.enregistrer_cr_visite(
            id_reclamation=id_rec,
            id_agent=claims.get("id_agent") or current.id_agent_affecte,
            statut_rdv=StatutRdv.REALISE,
            compte_rendu=commentaire,
            signature_client_chemin=sig_path_str,
            canal_saisie=CanalSaisie.MOBILE_PWA,
            date_passage_reelle=dt_passage or datetime.now(),
            type_rdv=TypeRdv.ENLEVEMENT,
        )

        # Mettre à jour et régénérer le BE- actif avec la signature client
        nom_soc = sav_db.get_nom_societe_polysoft()
        entete = sav_db.get_entete_polysoft(current.magasin_bc_erp)
        doc_be = sav_db.get_document_actif(id_rec, TypeDocument.BON_ENLEVEMENT)
        if doc_be is not None and doc_be.id_document is not None:
            doc_be = sav_db.maj_document_terrain(
                doc_be.id_document,
                signature_client_chemin=sig_path_str,
                chauffeur=chauffeur or doc_be.chauffeur,
                camion=camion or doc_be.camion,
            )

        pdf_be_url: Optional[str] = None
        if doc_be is not None and doc_be.id_document is not None:
            out_be = media_root / "pdfs" / f"{doc_be.numero_document}.pdf"
            generer_bon_enlevement_pdf(current, doc_be, out_be, nom_societe=nom_soc, entete_lignes=entete or None)
            sav_db.maj_chemin_pdf_document(doc_be.id_document, str(out_be.resolve()))
            pdf_be_url = f"/api/documents/{doc_be.id_document}/pdf"

        doc_br_out: Optional[SAVDocument] = None
        pdf_br_url: Optional[str] = None
        if generer_br and current.statut_global == StatutDossier.BON_RETOUR_EMIS:
            doc_br_out = sav_db.get_document_actif(id_rec, TypeDocument.BON_RETOUR)
            if doc_br_out is None:
                doc_br_out = sav_db.creer_document(
                    SAVDocument(
                        id_reclamation=id_rec,
                        id_site=current.id_site,
                        type_document=TypeDocument.BON_RETOUR,
                        numero_document="",
                        signature_client_chemin=sig_path_str,
                        chauffeur=chauffeur,
                        camion=camion,
                        canal_emission=CanalSaisie.MOBILE_PWA,
                    ),
                    utilisateur=claims["sub"],
                )
            elif doc_br_out.id_document is not None:
                doc_br_out = sav_db.maj_document_terrain(
                    doc_br_out.id_document,
                    signature_client_chemin=sig_path_str,
                    chauffeur=chauffeur or doc_br_out.chauffeur,
                    camion=camion or doc_br_out.camion,
                )
            if doc_br_out is not None and doc_br_out.id_document is not None:
                out_br = media_root / "pdfs" / f"{doc_br_out.numero_document}.pdf"
                generer_bon_retour_pdf(current, doc_br_out, out_br, nom_societe=nom_soc, entete_lignes=entete or None)
                sav_db.maj_chemin_pdf_document(doc_br_out.id_document, str(out_br.resolve()))
                pdf_br_url = f"/api/documents/{doc_br_out.id_document}/pdf"

        primary_doc = doc_br_out or doc_be
        primary_url = pdf_br_url or pdf_be_url
        return JSONResponse(
            {
                "id_reclamation": id_rec,
                "statut_global": current.statut_global.value,
                "row_version": current.row_version,
                "id_document": primary_doc.id_document if primary_doc else None,
                "numero_document": primary_doc.numero_document if primary_doc else None,
                "pdf_url": primary_url,
                "be_pdf_url": pdf_be_url,
                "be_numero": doc_be.numero_document if doc_be else None,
                "br_pdf_url": pdf_br_url,
                "br_numero": doc_br_out.numero_document if doc_br_out else None,
            }
        )

    async def api_confirmer_livraison(request: Request) -> Response:
        """Confirmation terrain de la restitution client : vérifie RG-30, signe et émet le BL-SAV-, clôture le dossier."""
        try:
            claims = _require_auth(request)
            id_rec = int(request.path_params["id_reclamation"])
            rec = _check_reclamation_access(claims, id_rec)
        except PermissionError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=403)
        except LookupError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=404)

        try:
            body = await _read_json_body(request)
            dt_passage = _parse_iso_datetime(body.get("date_passage_reelle"))
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)

        row_version = int(body.get("row_version", rec.row_version))
        if row_version != rec.row_version:
            return JSONResponse(
                {"detail": f"Conflit de modification concurrente (version attendue {row_version}, actuelle {rec.row_version})."},
                status_code=409,
            )

        role = RoleUtilisateur(claims["role"])
        derog_req = bool(body.get("derogation_remise", False))
        derog_eff = derog_req and (role in ROLES_DEROGATION)
        ok_rem, msg_rem = rec.peut_remettre_article(derogation_responsable=derog_eff)
        if not ok_rem:
            return JSONResponse({"detail": msg_rem}, status_code=400)

        chauffeur = str(body.get("chauffeur") or "").strip() or _nom_agent(claims.get("id_agent")) or _nom_agent(rec.id_agent_affecte)
        camion = str(body.get("camion") or "").strip() or None
        commentaire = str(body.get("commentaire") or "").strip() or "Article livré et signé par le client (Mobile PWA)"

        sig_dest: Optional[Path] = None
        sig_path_str: Optional[str] = None
        if body.get("signature_base64"):
            sig_dest = media_root / "signatures" / f"sig_bl_{id_rec}_{uuid.uuid4().hex[:8]}.png"
            try:
                _save_base64_signature_png(str(body["signature_base64"]), sig_dest)
            except Exception:
                sig_dest.unlink(missing_ok=True)
                return JSONResponse({"detail": "Signature PNG invalide."}, status_code=400)
            sig_path_str = str(sig_dest.resolve())

        try:
            current = sav_db.changer_statut(
                id_reclamation=id_rec,
                nouveau_statut=StatutDossier.CLOTURE_LIVRE,
                utilisateur=claims["sub"],
                role=role,
                row_version=rec.row_version,
                commentaire=commentaire,
                derogation_remise=derog_eff,
            )
        except OptimisticLockError as exc:
            if sig_dest:
                sig_dest.unlink(missing_ok=True)
            return JSONResponse({"detail": str(exc)}, status_code=409)
        except WorkflowError as exc:
            if sig_dest:
                sig_dest.unlink(missing_ok=True)
            return JSONResponse({"detail": str(exc)}, status_code=400)

        if sig_dest is not None and sig_path_str is not None:
            sav_db.ajouter_piece_jointe(
                SAVPieceJointe(
                    id_reclamation=id_rec,
                    type_piece=TypePieceJointe.SIGNATURE_CLIENT,
                    chemin_fichier=sig_path_str,
                    nom_original=sig_dest.name,
                    ajoute_par=claims["sub"],
                )
            )

        sav_db.enregistrer_cr_visite(
            id_reclamation=id_rec,
            id_agent=claims.get("id_agent") or current.id_agent_affecte,
            statut_rdv=StatutRdv.REALISE,
            compte_rendu=commentaire,
            signature_client_chemin=sig_path_str,
            canal_saisie=CanalSaisie.MOBILE_PWA,
            date_passage_reelle=dt_passage or datetime.now(),
            type_rdv=TypeRdv.LIVRAISON,
        )

        doc_bl = sav_db.get_document_actif(id_rec, TypeDocument.BL_REPARATION)
        if doc_bl is None:
            lignes_ch, timbre = _copier_chiffrage_devis_actif(current)
            doc_bl = sav_db.creer_document(
                SAVDocument(
                    id_reclamation=id_rec,
                    id_site=current.id_site,
                    type_document=TypeDocument.BL_REPARATION,
                    numero_document="",
                    droit_timbre=timbre,
                    lignes=lignes_ch,
                    signature_client_chemin=sig_path_str,
                    chauffeur=chauffeur,
                    camion=camion,
                    canal_emission=CanalSaisie.MOBILE_PWA,
                ),
                utilisateur=claims["sub"],
            )
        elif doc_bl.id_document is not None:
            doc_bl = sav_db.maj_document_terrain(
                doc_bl.id_document,
                signature_client_chemin=sig_path_str,
                chauffeur=chauffeur or doc_bl.chauffeur,
                camion=camion or doc_bl.camion,
            )

        assert doc_bl is not None and doc_bl.id_document is not None
        out_bl = media_root / "pdfs" / f"{doc_bl.numero_document}.pdf"
        nom_soc = sav_db.get_nom_societe_polysoft()
        entete = sav_db.get_entete_polysoft(current.magasin_bc_erp)
        generer_bl_reparation_pdf(current, doc_bl, out_bl, nom_societe=nom_soc, entete_lignes=entete or None)
        sav_db.maj_chemin_pdf_document(doc_bl.id_document, str(out_bl.resolve()))

        return JSONResponse(
            {
                "id_reclamation": id_rec,
                "statut_global": current.statut_global.value,
                "row_version": current.row_version,
                "id_document": doc_bl.id_document,
                "numero_document": doc_bl.numero_document,
                "pdf_url": f"/api/documents/{doc_bl.id_document}/pdf",
            }
        )

    async def api_dossier_par_numero(request: Request) -> Response:
        """Résout un QR code `SAV-YYYY-NNNN` (scan caméra mobile ou douchette) et renvoie le détail + actions atelier."""
        try:
            claims = _require_auth(request)
        except PermissionError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=401)

        numero = str(request.path_params["numero_dossier"]).strip()
        rec_raw = sav_db.get_reclamation_by_numero(numero)
        if rec_raw is None or rec_raw.id_reclamation is None:
            return JSONResponse({"detail": f"Dossier SAV introuvable : {numero}"}, status_code=404)
        try:
            rec = _check_reclamation_access(claims, rec_raw.id_reclamation, allow_atelier_scan=True)
        except PermissionError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=403)
        return JSONResponse(_serialize_reclamation_detail(rec))

    async def api_pointage_atelier(request: Request) -> Response:
        """Pointage atelier 1-clic après scan QR (`RECU_USINE`, `EN_DIAGNOSTIC`, `EN_REPARATION`, `ATTENTE_PIECES`, `REPARE`)."""
        try:
            claims = _require_auth(request)
            id_rec = int(request.path_params["id_reclamation"])
            rec = _check_reclamation_access(claims, id_rec, allow_atelier_scan=True)
        except PermissionError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=403)
        except LookupError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=404)

        try:
            body = await _read_json_body(request)
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)

        statut_str = str(body.get("statut_cible") or "").strip().upper()
        try:
            statut_cible = StatutDossier(statut_str)
        except ValueError:
            return JSONResponse({"detail": f"Statut atelier invalide : {statut_str!r}"}, status_code=400)
        if statut_cible not in ATELIER_POINTAGE_CIBLES:
            return JSONResponse({"detail": "Ce statut n'est pas autorisé pour le pointage atelier QR."}, status_code=400)

        row_version = int(body.get("row_version", rec.row_version))
        commentaire = str(body.get("commentaire") or "").strip() or f"Pointage QR atelier → {statut_cible.value}"
        id_ag_user = claims.get("id_agent")
        id_atelier = id_ag_user if (_profil_agent(id_ag_user) in ("USINE", "POLYVALENT")) else rec.id_agent_atelier

        try:
            updated = sav_db.changer_statut(
                id_reclamation=id_rec,
                nouveau_statut=statut_cible,
                utilisateur=claims["sub"],
                role=RoleUtilisateur(claims["role"]),
                row_version=row_version,
                commentaire=commentaire,
                id_agent_atelier=id_atelier,
            )
        except OptimisticLockError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=409)
        except WorkflowError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)

        return JSONResponse(_serialize_reclamation_detail(updated))

    async def api_alertes(request: Request) -> Response:
        try:
            claims = _require_auth(request)
        except PermissionError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=401)
        if claims.get("role") not in (RoleUtilisateur.RESPONSABLE_SAV.value, RoleUtilisateur.ADMIN.value):
            return JSONResponse({"detail": "Accès réservé au Responsable SAV ou Administrateur."}, status_code=403)
        return JSONResponse({"alertes": sav_db.detecter_alertes()})

    _ALLOWED_MEDIA_KINDS = {"photos", "pdfs", "signatures", "audio"}

    async def api_media_upload(request: Request) -> Response:
        """Upload générique de média (photo, PDF, signature, audio) pour postes Desktop distants (0 partage SMB)."""
        try:
            _require_auth(request)
        except PermissionError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=401)
        form = await request.form()
        kind = str(form.get("kind") or "photos").strip().lower()
        if kind not in _ALLOWED_MEDIA_KINDS:
            return JSONResponse({"detail": f"Type média non autorisé : {kind}"}, status_code=400)
        upload = form.get("file")
        if upload is None or not hasattr(upload, "read"):
            return JSONResponse({"detail": "Fichier manquant ('file')."}, status_code=400)
        raw = await upload.read()
        if not raw or len(raw) > 15 * 1024 * 1024:
            return JSONResponse({"detail": "Fichier vide ou supérieur à 15 Mo."}, status_code=400)
        orig_name = Path(getattr(upload, "filename", "") or "media.bin").name
        ext = Path(orig_name).suffix.lower() or ".bin"
        safe_name = f"{uuid.uuid4().hex[:12]}{ext}"
        target_dir = media_root / kind
        target_dir.mkdir(parents=True, exist_ok=True)
        target_file = target_dir / safe_name
        target_file.write_bytes(raw)
        rel_path = f"media/{kind}/{safe_name}"
        return JSONResponse({"path": rel_path, "filename": safe_name, "size": len(raw)}, status_code=201)

    async def api_media_download(request: Request) -> Response:
        """Téléchargement sécurisé d'un média par les postes distants (anti-path-traversal)."""
        try:
            _require_auth(request)
        except PermissionError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=401)
        kind = str(request.path_params["kind"]).strip().lower()
        filename = str(request.path_params["filename"])
        if kind not in _ALLOWED_MEDIA_KINDS or Path(filename).name != filename or ".." in filename:
            return JSONResponse({"detail": "Chemin média invalide."}, status_code=400)
        target_file = (media_root / kind / filename).resolve()
        try:
            target_file.relative_to((media_root / kind).resolve())
        except ValueError:
            return JSONResponse({"detail": "Accès refusé."}, status_code=403)
        if not target_file.is_file():
            return JSONResponse({"detail": "Fichier introuvable."}, status_code=404)
        return FileResponse(str(target_file))

    # --- Serveur Hrana v2 natif Windows (100 % local, même protocole que libSQL/sqld & Turso) ---
    import base64 as _b64
    import secrets as _secrets
    import sqlite3 as _sqlite3
    import threading as _threading

    hrana_lock = _threading.Lock()
    hrana_sessions: Dict[str, Tuple[_sqlite3.Connection, float]] = {}
    hrana_idle_conns: List[_sqlite3.Connection] = []
    hrana_token_cache: Dict[str, Any] = {"val": "", "exp": 0.0}

    def _hrana_acquire_conn() -> _sqlite3.Connection:
        while hrana_idle_conns:
            c_idle = hrana_idle_conns.pop()
            try:
                if c_idle.in_transaction:
                    c_idle.rollback()
                return c_idle
            except Exception:
                try:
                    c_idle.close()
                except Exception:
                    pass
        c_new = _sqlite3.connect(sav_db.db_path, timeout=15.0, isolation_level=None, check_same_thread=False)
        c_new.execute("PRAGMA foreign_keys = ON")
        c_new.execute("PRAGMA busy_timeout = 15000")
        c_new.execute("PRAGMA synchronous = NORMAL")
        return c_new

    def _hrana_release_conn(conn: _sqlite3.Connection) -> None:
        try:
            if conn.in_transaction:
                conn.rollback()
            if len(hrana_idle_conns) < 8:
                hrana_idle_conns.append(conn)
                return
            conn.close()
        except Exception:
            try:
                conn.close()
            except Exception:
                pass

    def _hrana_close_all() -> None:
        with hrana_lock:
            for _k, (c_old, _ts) in list(hrana_sessions.items()):
                try:
                    if c_old.in_transaction:
                        c_old.rollback()
                    c_old.close()
                except Exception:
                    pass
            hrana_sessions.clear()
            while hrana_idle_conns:
                c_idle = hrana_idle_conns.pop()
                try:
                    c_idle.close()
                except Exception:
                    pass

    def _hrana_cleanup_expired(now_ts: float) -> None:
        expired = [k for k, (_c, ts) in hrana_sessions.items() if now_ts - ts > 60.0]
        for k in expired:
            c_old, _ = hrana_sessions.pop(k)
            try:
                c_old.rollback()
                c_old.close()
            except Exception:
                pass

    def _hrana_decode_arg(arg: Dict[str, Any]) -> Any:
        t = arg.get("type")
        if t == "null" or t is None:
            return None
        if t == "integer":
            return int(arg["value"])
        if t == "float":
            return float(arg["value"])
        if t == "blob":
            return _b64.b64decode(arg.get("base64", ""))
        return arg.get("value")

    def _hrana_encode_val(val: Any) -> Dict[str, Any]:
        if val is None:
            return {"type": "null"}
        if isinstance(val, bool):
            return {"type": "integer", "value": "1" if val else "0"}
        if isinstance(val, int):
            return {"type": "integer", "value": str(val)}
        if isinstance(val, float):
            return {"type": "float", "value": val}
        if isinstance(val, (bytes, bytearray, memoryview)):
            return {"type": "blob", "base64": _b64.b64encode(bytes(val)).decode("ascii")}
        return {"type": "text", "value": str(val)}

    def _check_hrana_auth(request: Request) -> None:
        auth = request.headers.get("authorization", "")
        if not auth.startswith("Bearer "):
            raise PermissionError("En-tête Authorization Bearer manquant.")
        tok = auth[7:].strip()
        now_t = time.monotonic()
        expected = hrana_token_cache["val"]
        if not expected or now_t > hrana_token_cache["exp"]:
            expected = sav_db.get_or_create_db_sync_token()
            hrana_token_cache["val"] = expected
            hrana_token_cache["exp"] = now_t + 30.0
        if _secrets.compare_digest(tok, expected):
            return
        # En cas de rotation récente du token en base, vérifier une fois sans cache
        fresh = sav_db.get_or_create_db_sync_token()
        hrana_token_cache["val"] = fresh
        hrana_token_cache["exp"] = now_t + 30.0
        if _secrets.compare_digest(tok, fresh):
            return
        # Accepte aussi un JWT applicatif valide (ADMIN / RESPONSABLE_SAV)
        claims = decode_access_token(tok, secret_key=jwt_secret)
        if claims.get("role") not in (RoleUtilisateur.ADMIN.value, RoleUtilisateur.RESPONSABLE_SAV.value):
            raise PermissionError("Clé d'accès base distante invalide.")

    def _exec_hrana_pipeline_sync(body: Dict[str, Any]) -> Dict[str, Any]:
        baton_in = body.get("baton")
        reqs = body.get("requests") or []
        now_ts = time.monotonic()
        with hrana_lock:
            _hrana_cleanup_expired(now_ts)
            if baton_in and baton_in in hrana_sessions:
                conn, _ = hrana_sessions[baton_in]
                baton = str(baton_in)
            else:
                conn = _hrana_acquire_conn()
                baton = uuid.uuid4().hex
                hrana_sessions[baton] = (conn, now_ts)

            results: List[Dict[str, Any]] = []
            closed = False
            for r in reqs:
                rtype = r.get("type")
                if rtype == "close":
                    hrana_sessions.pop(baton, None)
                    _hrana_release_conn(conn)
                    closed = True
                    results.append({"type": "ok", "response": {"type": "close"}})
                    break
                if rtype == "execute":
                    stmt = r.get("stmt") or {}
                    sql = str(stmt.get("sql") or "")
                    args = [_hrana_decode_arg(a) for a in (stmt.get("args") or [])]
                    try:
                        cur = conn.execute(sql, args)
                        cols = [{"name": d[0]} for d in (cur.description or [])]
                        raw_rows = cur.fetchall() if cur.description else []
                        enc_rows = [[_hrana_encode_val(v) for v in row] for row in raw_rows]
                        results.append(
                            {
                                "type": "ok",
                                "response": {
                                    "type": "execute",
                                    "result": {
                                        "cols": cols,
                                        "rows": enc_rows,
                                        "affected_row_count": max(0, cur.rowcount or 0),
                                        "last_insert_rowid": str(cur.lastrowid) if cur.lastrowid is not None else None,
                                    },
                                },
                            }
                        )
                    except _sqlite3.IntegrityError as exc:
                        results.append({"type": "error", "error": {"code": "SQLITE_CONSTRAINT", "message": str(exc)}})
                        break
                    except Exception as exc:
                        results.append({"type": "error", "error": {"code": "SQLITE_ERROR", "message": str(exc)}})
                        break
            if not closed and baton in hrana_sessions:
                hrana_sessions[baton] = (conn, time.monotonic())
            return {"baton": None if closed else baton, "results": results}

    async def api_db_hrana_pipeline(request: Request) -> Response:
        try:
            _check_hrana_auth(request)
        except Exception as exc:
            return JSONResponse({"detail": str(exc)}, status_code=401)
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"detail": "Payload JSON Hrana invalide."}, status_code=400)
        res = await asyncio.to_thread(_exec_hrana_pipeline_sync, body)
        return JSONResponse(res)

    routes: List[BaseRoute] = [
        Route("/api/health", api_health, methods=["GET"]),
        Route("/api/alertes", api_alertes, methods=["GET"]),
        Route("/api/auth/login", api_login, methods=["POST"]),
        Route("/api/db/v2/pipeline", api_db_hrana_pipeline, methods=["POST"]),
        Route("/api/media/upload", api_media_upload, methods=["POST"]),
        Route("/api/media/{kind:str}/{filename:str}", api_media_download, methods=["GET"]),
        Route("/api/visites/constats-rapides", api_constats_rapides, methods=["GET"]),
        Route("/api/visites/transport", api_transport_ref, methods=["GET"]),
        Route("/api/visites/mes-visites", api_mes_visites, methods=["GET"]),
        Route("/api/visites/historique", api_historique_visites, methods=["GET"]),
        Route("/api/visites/{id_reclamation:int}", api_detail_visite, methods=["GET"]),
        Route("/api/visites/{id_reclamation:int}/statut-rdv", api_statut_rdv, methods=["POST"]),
        Route("/api/visites/{id_reclamation:int}/audio-cr", api_audio_cr, methods=["POST"]),
        Route("/api/visites/{id_reclamation:int}/compte-rendu", api_compte_rendu, methods=["POST"]),
        Route("/api/visites/{id_reclamation:int}/bon-retour", api_bon_retour, methods=["POST"]),
        Route("/api/visites/{id_reclamation:int}/enlevement", api_confirmer_enlevement, methods=["POST"]),
        Route("/api/visites/{id_reclamation:int}/livraison", api_confirmer_livraison, methods=["POST"]),
        Route("/api/visites/{id_reclamation:int}/photos", api_photos, methods=["POST"]),
        Route("/api/dossiers/par-numero/{numero_dossier:str}", api_dossier_par_numero, methods=["GET"]),
        Route("/api/dossiers/{id_reclamation:int}/pointage-atelier", api_pointage_atelier, methods=["POST"]),
        Route("/api/documents/{id_document:int}/pdf", api_document_pdf, methods=["GET"]),
        Route("/api/pieces-jointes/{id_piece_jointe:int}", api_piece_jointe_image, methods=["GET"]),
    ]

    static_path = Path(static_dir)
    if static_path.exists():
        routes.append(Mount("/", app=StaticFiles(directory=str(static_path), html=True), name="pwa"))

    notifier = ServerAlertNotifier(
        sav_db,
        notify_fn=notify_fn or send_windows_notification,
    )

    server_logger = logging.getLogger("sav.server")

    class _RequestLoggingMiddleware(BaseHTTPMiddleware):
        async def dispatch(self, request: Request, call_next):
            t0 = time.perf_counter()
            client_id = _get_client_id(request)
            try:
                response = await call_next(request)
            except Exception:
                dur_ms = (time.perf_counter() - t0) * 1000.0
                server_logger.exception(
                    "HTTP %s %s -> 500 (%.1f ms) [client=%s]",
                    request.method,
                    request.url.path,
                    dur_ms,
                    client_id,
                )
                raise
            dur_ms = (time.perf_counter() - t0) * 1000.0
            status = response.status_code
            if status >= 500:
                server_logger.error(
                    "HTTP %s %s -> %s (%.1f ms) [client=%s]",
                    request.method,
                    request.url.path,
                    status,
                    dur_ms,
                    client_id,
                )
            elif status >= 400:
                server_logger.warning(
                    "HTTP %s %s -> %s (%.1f ms) [client=%s]",
                    request.method,
                    request.url.path,
                    status,
                    dur_ms,
                    client_id,
                )
            else:
                server_logger.info(
                    "HTTP %s %s -> %s (%.1f ms) [client=%s]",
                    request.method,
                    request.url.path,
                    status,
                    dur_ms,
                    client_id,
                )
            return response

    @contextlib.asynccontextmanager
    async def lifespan(_app: Starlette) -> AsyncGenerator[None, None]:
        stop_event = asyncio.Event()
        task: Optional[asyncio.Task[None]] = None
        server_logger.info("Serveur Mobile SAV démarré (http://%s:%s)", BIND_HOST, BIND_PORT)
        if enable_stt_preload:
            stt_service.preload_in_background(logger=server_logger)
        if enable_windows_notifications:
            task = asyncio.create_task(
                notifier.run_loop(stop_event, interval_override_sec=notif_interval_sec)
            )
        try:
            yield
        finally:
            stop_event.set()
            if task is not None:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            _hrana_close_all()
            server_logger.info("Serveur Mobile SAV arrêté.")

    starlette_app = Starlette(
        routes=routes,
        lifespan=lifespan,
        middleware=[
            Middleware(GZipMiddleware, minimum_size=1024),
            Middleware(_RequestLoggingMiddleware),
        ],
    )
    starlette_app.state.alert_notifier = notifier
    return starlette_app


def _apply_cli_workdir(argv: List[str]) -> Optional[Path]:
    """Applique `--workdir <dossier>` avant l'initialisation DB (essentiel en mode Service Windows)."""
    for idx, arg in enumerate(argv):
        if arg == "--workdir" and idx + 1 < len(argv):
            cand = Path(argv[idx + 1]).expanduser()
            if cand.is_dir():
                resolved = cand.resolve()
                os.chdir(resolved)
                return resolved
            return None
        if arg.startswith("--workdir="):
            cand = Path(arg.split("=", 1)[1]).expanduser()
            if cand.is_dir():
                resolved = cand.resolve()
                os.chdir(resolved)
                return resolved
            return None
    return None


def _disable_windows_console_quick_edit() -> None:
    """
    Désactive le mode QuickEdit de la console Windows (ENABLE_QUICK_EDIT_MODE) pour empêcher
    qu'un clic accidentel dans la fenêtre serveur ne mette Uvicorn en pause (« Sélection ... »).
    """
    if os.name != "nt":
        return
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        std_input_handle = -10
        enable_quick_edit_mode = 0x0040
        enable_extended_flags = 0x0080
        h_in = kernel32.GetStdHandle(std_input_handle)
        if not h_in or h_in == -1:
            return
        mode = ctypes.c_uint32(0)
        if kernel32.GetConsoleMode(h_in, ctypes.byref(mode)):
            new_mode = (mode.value & ~enable_quick_edit_mode) | enable_extended_flags
            kernel32.SetConsoleMode(h_in, new_mode)
    except Exception:
        pass


if __name__ != "__main__" and os.environ.get("SAV_MOBILE_LAZY_APP") != "1":
    app = create_mobile_app(enable_windows_notifications=True, enable_stt_preload=True)


if __name__ == "__main__":  # pragma: no cover
    import sys

    cli_args = sys.argv[1:]
    _apply_cli_workdir(cli_args)

    # Commandes d'administration du Service Windows (`--install-service` / `--uninstall-service`)
    if "--install-service" in cli_args:
        from win_service import install_windows_service

        ok, msg = install_windows_service(Path(sys.executable), Path.cwd(), start_now=True)
        print(msg)
        raise SystemExit(0 if ok else 1)

    if "--uninstall-service" in cli_args:
        from win_service import uninstall_windows_service

        ok, msg = uninstall_windows_service()
        print(msg)
        raise SystemExit(0 if ok else 1)

    import uvicorn

    is_service_mode = "--service" in cli_args
    if is_service_mode:
        # En mode Service Windows (Session 0 / LocalSystem), utilise sa propre clé JWT DPAPI
        os.environ.setdefault("SAV_JWT_SECRET_FILE", "data/jwt_secret_service.dpapi")

    has_console = (not is_service_mode) and sys.stdout is not None and sys.stderr is not None
    if not has_console:
        _devnull = open(os.devnull, "w", encoding="utf-8")
        if sys.stdout is None or is_service_mode:
            sys.stdout = _devnull
        if sys.stderr is None or is_service_mode:
            sys.stderr = _devnull
    else:
        _disable_windows_console_quick_edit()

    setup_logging("sav_server", attach_console=has_console, capture_uvicorn=True)
    srv_log = logging.getLogger("sav.server")

    if is_service_mode:
        from win_service import run_as_windows_service

        uv_holder: Dict[str, Any] = {"server": None}

        def _start_srv() -> None:
            try:
                srv_log.info("Initialisation Service Windows SAV (workdir=%s)...", Path.cwd())
                srv_app = create_mobile_app(
                    enable_windows_notifications=False,
                    enable_stt_preload=True,
                )
                uv_config = uvicorn.Config(srv_app, host=BIND_HOST, port=BIND_PORT, log_config=None)
                uv_server = uvicorn.Server(uv_config)
                # En Service Windows, l'arrêt est piloté par le SCM (pas par SIGINT/SIGTERM console)
                uv_server.install_signal_handlers = lambda: None  # type: ignore[method-assign]
                uv_holder["server"] = uv_server
                uv_server.run()
            except BaseException:
                srv_log.exception("Échec fatal au démarrage du Service Windows SAV.")
                raise

        def _stop_srv() -> None:
            srv = uv_holder.get("server")
            if srv is not None:
                srv.should_exit = True

        raise SystemExit(run_as_windows_service(_start_srv, _stop_srv))

    app = create_mobile_app(
        enable_windows_notifications=True,
        enable_stt_preload=True,
    )

    # Hard Constraint #9 : écoute STRICTEMENT locale (exposée uniquement via `tailscale serve --bg 8000`)
    # log_config=None évite le crash `NoneType.isatty()` d'Uvicorn lorsque compilé sans console (--windows-console-mode=disable)
    uvicorn.run(app, host=BIND_HOST, port=BIND_PORT, log_config=None)
