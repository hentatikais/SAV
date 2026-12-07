# -*- coding: utf-8 -*-
"""
tests/test_e2e_workflow.py — Scénario End-to-End complet Bureau <-> Mobile Terrain (Gate 2).

Parcours testé :
  1. Bureau : création dossier payant (hors garantie) + planification visite à domicile.
  2. Mobile PWA API : connexion technicien, dictée vocale transcrite par `faster-whisper` local,
     constats rapides 1-tap, signature tactile, émission atomique `BR-` + PDF.
  3. Bureau : réception en usine (`RECU_USINE`), diagnostic (`EN_DIAGNOSTIC`),
     devis v1 puis révision v2 (`RG-27`), accord client (`EN_REPARATION`), sortie pièce atelier (`RG-32`),
     fin réparation (`REPARE`), livraison (`RDV_LIVRAISON_PLANIFIE`), vérification blocage `RG-30`,
     encaissement règlement soldé TND (`RG-28`/`RG-29`), clôture (`CLOTURE_LIVRE`).
  4. Exports : génération Excel comptable Polysoft (`RG-31`) et CSV sorties stock (`RG-32`).
"""

from __future__ import annotations

import base64
import io
from decimal import Decimal
from pathlib import Path

import pytest
from PIL import Image
from starlette.testclient import TestClient

from exports import exporter_comptabilite_polysoft, exporter_sorties_stock_polysoft
from mobile_api import create_mobile_app
from models import (
    ModeIntervention,
    ModeReglement,
    RoleUtilisateur,
    SAVAgent,
    SAVClient,
    SAVDocument,
    SAVLigneChiffrage,
    SAVPieceConsommee,
    SAVReclamation,
    SAVReclamationLigne,
    SAVReglement,
    SAVUtilisateur,
    SourceOrigine,
    StatutDossier,
    StatutReglement,
    TypeDocument,
    TypeGarantie,
    TypeLigne,
    TypePrestation,
)
from sav_database import SAVDatabase, WorkflowError
from stt_service import LocalSTTService


def test_e2e_desktop_mobile_devis_reglement_et_exports(sav_db_path: Path, tmp_media_dir: Path) -> None:
    db = SAVDatabase(sav_db_path)
    ag = db.creer_agent(SAVAgent(nom_complet="Nabil Technicien", specialite="Mécanisme"))
    assert ag.id_agent is not None
    db.creer_utilisateur(
        SAVUtilisateur(login="nabil", nom_complet="Nabil Technicien", role=RoleUtilisateur.TECHNICIEN, id_agent=ag.id_agent),
        "Nabil#2026",
    )

    # 1. Bureau : ouverture dossier payant (hors garantie) + planification visite
    rec = db.creer_reclamation(
        SAVReclamation(
            numero_dossier="",
            source_origine=SourceOrigine.EXTERNE,
            mode_intervention=ModeIntervention.VISITE_DOMICILE,
            client=SAVClient(nom_raison_sociale="Mansouri Karim", est_externe=True, telephone="22334455", adresse="Ariana"),
            id_agent_affecte=ag.id_agent,
            lignes=[
                SAVReclamationLigne(
                    type_ligne=TypeLigne.ARTICLE_EXTERNE,
                    designation="Fauteuil relax cuir",
                    type_garantie_calcule=TypeGarantie.EXTERNE_PAYANT,
                    type_garantie_retenu=TypeGarantie.EXTERNE_PAYANT,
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

    # 2. Mobile : dictée audio + signature + Bon de Retour BR-
    stt_mock = LocalSTTService(transcribe_backend=lambda p, l: ("verin hs a changer en atelier", "fr", 9.0))
    app = create_mobile_app(db=db, stt=stt_mock, media_dir=tmp_media_dir, jwt_secret="e2e-secret-key-32-bytes-minimum!!")

    buf = io.BytesIO()
    Image.new("RGBA", (150, 60), (0, 0, 0, 255)).save(buf, format="PNG")
    sig_b64 = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")

    with TestClient(app) as client:
        tok = client.post("/api/auth/login", json={"login": "nabil", "password": "Nabil#2026"}).json()["access_token"]
        headers = {"Authorization": f"Bearer {tok}"}

        r_aud = client.post(
            f"/api/visites/{rec.id_reclamation}/audio-cr",
            headers=headers,
            files={"audio": ("cr.webm", b"AUDIOBYTES", "audio/webm")},
        )
        assert r_aud.status_code == 200

        r_br = client.post(
            f"/api/visites/{rec.id_reclamation}/bon-retour",
            headers=headers,
            json={
                "row_version": rec.row_version,
                "constats_rapides": ["Mécanisme bloqué / défectueux", "Retour atelier indispensable"],
                "compte_rendu": r_aud.json()["compte_rendu_propose"],
                "delai_jours": 3,
                "emporte_immediatement": True,
                "signature_base64": sig_b64,
            },
        )
        assert r_br.status_code == 201
    stt_mock.shutdown()

    # 3. Bureau : réception usine -> diagnostic -> devis v1 puis v2 -> réparation -> livraison -> clôture
    rec = db.get_reclamation(rec.id_reclamation)
    assert rec is not None and rec.statut_global == StatutDossier.BON_RETOUR_EMIS

    for nxt in (StatutDossier.RECU_USINE, StatutDossier.EN_DIAGNOSTIC, StatutDossier.ATTENTE_ACCORD_DEVIS):
        rec = db.changer_statut(rec.id_reclamation, nxt, "resp", RoleUtilisateur.RESPONSABLE_SAV, rec.row_version)

    devis_v1 = db.creer_document(
        SAVDocument(
            id_reclamation=rec.id_reclamation,
            type_document=TypeDocument.DEVIS_SAV,
            numero_document="",
            droit_timbre=Decimal("1.000"),
            lignes=[
                SAVLigneChiffrage(
                    type_prestation=TypePrestation.PIECE,
                    designation_prestation="Vérin relax",
                    quantite=Decimal("1.000"),
                    prix_unitaire_ht=Decimal("100.000"),
                    taux_tva=Decimal("19.00"),
                )
            ],
        ),
        utilisateur="caisse",
    )
    assert devis_v1.id_document is not None

    # Révision devis v2 (RG-27)
    devis_v2 = db.creer_nouvelle_version_devis(
        id_document_precedent=devis_v1.id_document,
        nouvelles_lignes=[
            SAVLigneChiffrage(
                type_prestation=TypePrestation.PIECE,
                designation_prestation="Vérin relax renforcé",
                quantite=Decimal("1.000"),
                prix_unitaire_ht=Decimal("120.000"),
                taux_tva=Decimal("19.00"),
            ),
            SAVLigneChiffrage(
                type_prestation=TypePrestation.MAIN_OEUVRE,
                designation_prestation="Main d'œuvre atelier",
                quantite=Decimal("1.000"),
                prix_unitaire_ht=Decimal("30.000"),
                taux_tva=Decimal("19.00"),
            ),
        ],
        utilisateur="caisse",
        droit_timbre=Decimal("1.000"),
    )
    assert devis_v2.version == 2
    assert devis_v2.id_document_remplace == devis_v1.id_document
    assert devis_v2.montant_ttc == Decimal("179.500")
    assert devis_v2.id_document is not None

    for nxt in (StatutDossier.EN_REPARATION, StatutDossier.REPARE, StatutDossier.RDV_LIVRAISON_PLANIFIE):
        rec = db.changer_statut(rec.id_reclamation, nxt, "resp", RoleUtilisateur.RESPONSABLE_SAV, rec.row_version)

    # Sortie pièce atelier (RG-32)
    db.enregistrer_piece_consommee(
        SAVPieceConsommee(
            id_reclamation=rec.id_reclamation,
            id_ligne=rec.lignes[0].id_ligne,  # type: ignore[arg-type]
            code_piece_erp="ART-MEC-99",
            designation="Vérin relax renforcé",
            quantite=Decimal("1.000"),
            cout_unitaire=Decimal("85.000"),
            id_agent=ag.id_agent,
        )
    )

    # Verrou RG-30 tant que devis v2 non soldé
    with pytest.raises(WorkflowError, match="RG-30"):
        db.changer_statut(rec.id_reclamation, StatutDossier.CLOTURE_LIVRE, "resp", RoleUtilisateur.RESPONSABLE_SAV, rec.row_version)

    # Règlement en 2 fois (acompte + solde)
    assert db.enregistrer_reglement(SAVReglement(id_document=devis_v2.id_document, montant=Decimal("79.500"), mode_reglement=ModeReglement.ESPECES, encaisse_par="caisse")) == StatutReglement.ACOMPTE
    assert db.enregistrer_reglement(SAVReglement(id_document=devis_v2.id_document, montant=Decimal("100.000"), mode_reglement=ModeReglement.CARTE, encaisse_par="caisse")) == StatutReglement.SOLDE

    rec = db.changer_statut(rec.id_reclamation, StatutDossier.CLOTURE_LIVRE, "resp", RoleUtilisateur.RESPONSABLE_SAV, rec.row_version)
    assert rec.statut_global == StatutDossier.CLOTURE_LIVRE

    # 4. Exports comptable (RG-31) & stock (RG-32)
    xlsx_compta = exporter_comptabilite_polysoft(db, tmp_media_dir / "export_compta.xlsx")
    assert xlsx_compta.exists() and xlsx_compta.stat().st_size > 1000

    csv_stock = exporter_sorties_stock_polysoft(db, tmp_media_dir / "sorties_stock.csv", marquer_reporte=True)
    assert csv_stock.exists()
    assert "ART-MEC-99" in csv_stock.read_text(encoding="utf-8-sig")
    assert db.lister_pieces_consommees(non_reportees_seulement=True) == []
