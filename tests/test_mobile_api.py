# -*- coding: utf-8 -*-
"""
tests/test_mobile_api.py — Tests Phase 2 de l'API Mobile Terrain (`mobile_api.py`).

Vérifie :
  - Authentification JWT & cloisonnement strict par `id_agent_affecte` (RG-35).
  - Constats rapides 1-tap, upload audio `/audio-cr` + archivage disque `AUDIO_CR` (RG-37).
  - Compression automatique JPEG <= 1920 px sur `/photos` (RG-16).
  - Conflit optimiste `row_version` (HTTP 409) et verrou `RG-30` sur `/compte-rendu`.
  - Création atomique `BR-` avec signature tactile PNG et téléchargement PDF `/api/documents/{id}/pdf`.
  - Audit statique : zéro import `erp_gateway`, écoute `127.0.0.1` uniquement (jamais `0.0.0.0`).
"""

from __future__ import annotations

import base64
import io
from pathlib import Path

from PIL import Image
from starlette.testclient import TestClient

from mobile_api import BIND_HOST, BIND_PORT, create_mobile_app
from models import (
    ModeIntervention,
    RoleUtilisateur,
    SAVAgent,
    SAVClient,
    SAVReclamation,
    SAVReclamationLigne,
    SAVUtilisateur,
    SourceOrigine,
    StatutDossier,
    TypeGarantie,
    TypeLigne,
)
from sav_database import SAVDatabase
from stt_service import LocalSTTService


def _make_png_b64(w: int = 200, h: int = 80) -> str:
    buf = io.BytesIO()
    Image.new("RGBA", (w, h), (15, 23, 42, 255)).save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def _make_large_jpeg_bytes(w: int = 3000, h: int = 2000) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (120, 140, 160)).save(buf, format="JPEG")
    return buf.getvalue()


def test_mobile_api_workflow_isolation_audio_photos_et_br(sav_db_path: Path, tmp_media_dir: Path) -> None:
    db = SAVDatabase(sav_db_path)
    ag1 = db.creer_agent(SAVAgent(nom_complet="Tech Un", specialite="Salon"))
    ag2 = db.creer_agent(SAVAgent(nom_complet="Tech Deux", specialite="Bois"))
    assert ag1.id_agent and ag2.id_agent

    db.creer_utilisateur(
        SAVUtilisateur(login="tech1", nom_complet="Tech Un", role=RoleUtilisateur.TECHNICIEN, id_agent=ag1.id_agent),
        "Tech1#2026",
    )
    db.creer_utilisateur(
        SAVUtilisateur(login="tech2", nom_complet="Tech Deux", role=RoleUtilisateur.TECHNICIEN, id_agent=ag2.id_agent),
        "Tech2#2026",
    )

    rec = db.creer_reclamation(
        SAVReclamation(
            numero_dossier="",
            source_origine=SourceOrigine.CLIENT_ERP,
            mode_intervention=ModeIntervention.VISITE_DOMICILE,
            client=SAVClient(code_client_erp="CLI001", nom_raison_sociale="Ben Ali", telephone="71234567", adresse="Tunis"),
            id_agent_affecte=ag1.id_agent,
            lignes=[
                SAVReclamationLigne(
                    type_ligne=TypeLigne.ARTICLE_ERP,
                    code_article_erp="ART-CAN-01",
                    designation="Canapé Milano",
                    type_garantie_calcule=TypeGarantie.SOUS_GARANTIE,
                    type_garantie_retenu=TypeGarantie.SOUS_GARANTIE,
                )
            ],
        ),
        utilisateur="accueil",
    )
    assert rec.id_reclamation is not None
    rec = db.changer_statut(
        rec.id_reclamation,
        StatutDossier.RDV_VISITE_PLANIFIE,
        utilisateur="accueil",
        role=RoleUtilisateur.ACCUEIL,
        row_version=rec.row_version,
    )

    captured_lang_hints: list = []

    def _mock_stt(p: str, lang_hint: str | None) -> tuple[str, str, float]:
        captured_lang_hints.append(lang_hint)
        return ("mecanisme casse a ramener a l atelier", lang_hint or "fr", 11.2)

    stt_mock = LocalSTTService(transcribe_backend=_mock_stt)
    app = create_mobile_app(
        db=db,
        stt=stt_mock,
        media_dir=tmp_media_dir,
        jwt_secret="mobile-test-secret-key-32-bytes!!",
        static_dir="mobile_web",
    )

    with TestClient(app) as client:
        assert client.get("/api/health").status_code == 200

        # Login Tech 1 & Tech 2
        r1 = client.post("/api/auth/login", json={"login": "tech1", "password": "Tech1#2026"})
        assert r1.status_code == 200
        h1 = {"Authorization": f"Bearer {r1.json()['access_token']}"}

        r2 = client.post("/api/auth/login", json={"login": "tech2", "password": "Tech2#2026"})
        assert r2.status_code == 200
        h2 = {"Authorization": f"Bearer {r2.json()['access_token']}"}

        # Isolation stricte : Tech 2 ne voit pas et ne peut pas ouvrir le dossier de Tech 1
        assert client.get("/api/visites/mes-visites", headers=h2).json()["visites"] == []
        assert client.get(f"/api/visites/{rec.id_reclamation}", headers=h2).status_code == 403

        # Tech 1 voit sa visite et les constats rapides
        visites = client.get("/api/visites/mes-visites", headers=h1).json()["visites"]
        assert len(visites) == 1
        constats = client.get("/api/visites/constats-rapides", headers=h1).json()
        assert len(constats) >= 5

        # Upload audio avec choix de langue mobile ('langue') -> transmis au backend STT
        r_aud = client.post(
            f"/api/visites/{rec.id_reclamation}/audio-cr",
            headers=h1,
            data={"langue": "ar-tn"},
            files={"audio": ("memo.webm", b"WEBM_FAKE_CONTENT_1234", "audio/webm")},
        )
        assert r_aud.status_code == 200
        assert captured_lang_hints[-1] == "ar-tn"
        aud_json = r_aud.json()
        assert aud_json["transcription_brute"] == "mecanisme casse a ramener a l atelier"
        assert (tmp_media_dir / "audio" / aud_json["nom_fichier"]).exists()

        # Upload photo 3000x2000 -> compressée automatiquement en JPEG <= 1920px (RG-16)
        r_ph = client.post(
            f"/api/visites/{rec.id_reclamation}/photos",
            headers=h1,
            data={"type_piece": "PHOTO_DEFAUT"},
            files={"photo": ("defaut.jpg", _make_large_jpeg_bytes(), "image/jpeg")},
        )
        assert r_ph.status_code == 200
        assert "chemin_fichier" not in r_ph.json()
        saved_photo = tmp_media_dir / "photos" / r_ph.json()["nom_fichier"]
        assert saved_photo.exists()
        with Image.open(saved_photo) as im:
            assert max(im.size) <= 1920

        # Conflit row_version obsolète -> 409
        r_conf = client.post(
            f"/api/visites/{rec.id_reclamation}/compte-rendu",
            headers=h1,
            json={"row_version": 999, "statut_cible": "VISITE_EFFECTUEE"},
        )
        assert r_conf.status_code == 409

        # Création atomique Bon de Retour BR- avec signature tactile + téléchargement PDF
        r_br = client.post(
            f"/api/visites/{rec.id_reclamation}/bon-retour",
            headers=h1,
            json={
                "row_version": rec.row_version,
                "constats_rapides": ["Mécanisme bloqué / défectueux"],
                "compte_rendu": aud_json["compte_rendu_propose"],
                "delai_jours": 7,
                "emporte_immediatement": True,
                "signature_base64": _make_png_b64(),
            },
        )
        assert r_br.status_code == 201
        br_data = r_br.json()
        assert br_data["numero_document"].startswith("BR-")
        assert br_data["statut_global"] == "BON_RETOUR_EMIS"

        # PDF accessible par Tech 1 mais interdit à Tech 2
        pdf_resp = client.get(br_data["pdf_url"], headers=h1)
        assert pdf_resp.status_code == 200
        assert pdf_resp.content.startswith(b"%PDF-")
        assert client.get(br_data["pdf_url"], headers=h2).status_code == 403

        # Confirmation enlèvement refusée (400) si le dossier n'est ni ENLEVEMENT_PLANIFIE ni BON_RETOUR_EMIS
        rec_cur = db.get_reclamation(rec.id_reclamation)
        assert rec_cur is not None
        rec_recu = db.changer_statut(
            rec.id_reclamation,
            StatutDossier.RECU_USINE,
            utilisateur="accueil",
            role=RoleUtilisateur.ACCUEIL,
            row_version=rec_cur.row_version,
        )
        r_bad_enlev = client.post(
            f"/api/visites/{rec.id_reclamation}/enlevement",
            headers=h1,
            json={"row_version": rec_recu.row_version},
        )
        assert r_bad_enlev.status_code == 400

        # Si le PDF a été créé sur un autre poste (chemin introuvable sur le serveur), il est régénéré à la volée (200 et non 404)
        db.maj_chemin_pdf_document(int(br_data["id_document"]), r"C:\autre_pc\inexistant\BR-REMOTE.pdf")
        local_pdf = tmp_media_dir / "pdfs" / f"{br_data['numero_document']}.pdf"
        if local_pdf.exists():
            local_pdf.unlink()
        pdf_regen = client.get(br_data["pdf_url"], headers=h1)
        assert pdf_regen.status_code == 200
        assert pdf_regen.content.startswith(b"%PDF-")

    stt_mock.shutdown()


def test_audit_isolation_mobile_api_zero_erp_et_localhost_only() -> None:
    """Vérifie Hard Constraint #1 & #9 : zéro import `erp_gateway`, bind strict `127.0.0.1`."""
    assert BIND_HOST == "127.0.0.1"
    assert BIND_PORT == 8000
    src = Path("mobile_api.py").read_text(encoding="utf-8")
    assert "import erp_gateway" not in src
    assert "from erp_gateway" not in src
    assert 'host="0.0.0.0"' not in src
    assert "host='0.0.0.0'" not in src
