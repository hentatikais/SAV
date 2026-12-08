# -*- coding: utf-8 -*-
"""
tests/test_phase4_pwa_planning_alertes.py — Tests automatisés des évolutions Phase 4 :
  1. PWA Terrain : Enlèvement camion (BE-/BR- signés), Scan QR & Pointage Atelier 1-clic,
     Livraison signée (BL-SAV- chiffré) et verrou financier RG-30.
  2. Intégrité statique PWA : cohérence des IDs DOM (`index.html` / `app.js`), file hors-ligne
     IndexedDB et cache Service Worker `sav-pwa-v9`.
  3. Filtres avancés, pagination (`compter_reclamations`, `offset`) et recherche exacte QR (`SAV-`).
  4. Onglet Planning & Tournées : filtres (période, type, agent, camion), replanification RG-26,
     garde profil DOMICILE et export Excel/CSV.
  5. Pilotage analytique : délais par étape (`calculer_delais_etapes`), retours fournisseurs &
     coût pièces atelier (`calculer_retours_fournisseurs`) et exposition dans `calculer_kpis()`.
  6. Alertes étendues : `ENLEVEMENT_PLANIFIE` issu d'une visite domicile, `VISITE_DEPASSEE`,
     `DEVIS_EN_ATTENTE` (expiré / sans réponse), `RESTITUTION_SANS_REPARATION` et activation/désactivation.
  7. Centre de Configuration (`ui/dialog_configuration.py`) : onglet 🚨 Alertes aller-retour complet.
"""

from __future__ import annotations

import base64
import io
import re
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from PIL import Image
from pypdf import PdfReader
from starlette.testclient import TestClient

from docs_generator import generer_bon_enlevement_pdf
from mobile_api import create_mobile_app
from models import (
    ModeIntervention,
    ModeReglement,
    Priorite,
    RoleUtilisateur,
    SAVAgent,
    SAVClient,
    SAVDocument,
    SAVLigneChiffrage,
    SAVPieceConsommee,
    SAVReclamation,
    SAVReclamationLigne,
    SAVReglement,
    SAVRendezVous,
    SAVUtilisateur,
    SourceOrigine,
    StatutDocument,
    StatutDossier,
    StatutRdv,
    TypeDocument,
    TypeGarantie,
    TypeLigne,
    TypePrestation,
    TypeRdv,
)
from sav_database import SAVDatabase, ScheduleConflictError, WorkflowError


def _make_signature_png_b64() -> str:
    """Construit une signature PNG valide encodée en base64 (data URL)."""
    img = Image.new("RGBA", (180, 70), (0, 0, 0, 0))
    for x in range(15, 165):
        img.putpixel((x, 35), (15, 23, 42, 255))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def _creer_dossier_simple(
    db: SAVDatabase,
    *,
    nom_client: str = "Client Test",
    telephone: str = "22111333",
    mode: ModeIntervention = ModeIntervention.RETOUR_USINE,
    garantie: TypeGarantie = TypeGarantie.SOUS_GARANTIE,
    type_ligne: TypeLigne = TypeLigne.ARTICLE_ERP,
    designation: str = "Canapé 3 Places",
    fournisseur: str = "MEUBLES NORD",
    id_agent: int | None = None,
    numero_bc: str | None = "BC-2026-001",
    priorite: Priorite = Priorite.NORMALE,
) -> SAVReclamation:
    return db.creer_reclamation(
        SAVReclamation(
            numero_dossier="",
            source_origine=SourceOrigine.BC_ERP if type_ligne == TypeLigne.ARTICLE_ERP else SourceOrigine.EXTERNE,
            mode_intervention=mode,
            priorite=priorite,
            numero_bc_erp=numero_bc,
            client=SAVClient(
                nom_raison_sociale=nom_client,
                est_externe=True,
                telephone=telephone,
                adresse="Ariana, Tunis",
            ),
            id_agent_affecte=id_agent,
            lignes=[
                SAVReclamationLigne(
                    type_ligne=type_ligne,
                    code_article_erp="ART-01" if type_ligne == TypeLigne.ARTICLE_ERP else None,
                    designation=designation,
                    fournisseur=fournisseur,
                    type_garantie_calcule=garantie,
                    type_garantie_retenu=garantie,
                )
            ],
        ),
        utilisateur="admin",
    )


# =============================================================================
# 1. PWA TERRAIN : ENLÈVEMENT (BE-/BR-), QR ATELIER, LIVRAISON (BL-SAV-) & RG-30
# =============================================================================

def test_pwa_missions_enlevement_qr_pointage_livraison_et_verrou_rg30(tmp_path: Path) -> None:
    db = SAVDatabase(tmp_path / "data" / "sav.db")
    ag_dom = db.creer_agent(SAVAgent(nom_complet="Kamel Chauffeur", profil_technicien="DOMICILE"))
    ag_us = db.creer_agent(SAVAgent(nom_complet="Sami Atelier", profil_technicien="POLYVALENT"))

    db.creer_utilisateur(
        SAVUtilisateur(login="chauf1", nom_complet="Kamel Chauffeur", role=RoleUtilisateur.TECHNICIEN, id_agent=ag_dom.id_agent),
        "Chauf1234!",
    )
    db.creer_utilisateur(
        SAVUtilisateur(login="atelier1", nom_complet="Sami Atelier", role=RoleUtilisateur.TECHNICIEN, id_agent=ag_us.id_agent),
        "Atel1234!",
    )
    db.creer_utilisateur(
        SAVUtilisateur(login="admin", nom_complet="Admin SAV", role=RoleUtilisateur.ADMIN),
        "Admin1234!",
    )

    app = create_mobile_app(
        db=db,
        media_dir=tmp_path / "media",
        jwt_secret="test-secret-phase4-pwa-32-chars-ok",
        static_dir=tmp_path / "no_static",
    )
    client = TestClient(app)

    def _auth_headers(login: str, pwd: str) -> dict[str, str]:
        resp = client.post("/api/auth/login", json={"login": login, "password": pwd})
        assert resp.status_code == 200, resp.text
        return {"Authorization": f"Bearer {resp.json()['access_token']}"}

    hdr_chauf = _auth_headers("chauf1", "Chauf1234!")
    hdr_atelier = _auth_headers("atelier1", "Atel1234!")

    # Dossier payant en ENLEVEMENT_PLANIFIE avec BE-
    res_be = db.creer_reclamation_parcours_atomique(
        SAVReclamation(
            numero_dossier="",
            source_origine=SourceOrigine.BC_ERP,
            mode_intervention=ModeIntervention.RETOUR_USINE,
            client=SAVClient(nom_raison_sociale="Client Complet", est_externe=True, telephone="22111333", adresse="Ariana"),
            id_agent_affecte=ag_dom.id_agent,
            lignes=[
                SAVReclamationLigne(
                    type_ligne=TypeLigne.ARTICLE_ERP,
                    code_article_erp="SL-01",
                    designation="Salon Cuir",
                    type_garantie_calcule=TypeGarantie.HORS_GARANTIE,
                    type_garantie_retenu=TypeGarantie.HORS_GARANTIE,
                )
            ],
        ),
        utilisateur="admin",
        role=RoleUtilisateur.ADMIN,
        parcours="RETOUR_BE",
        dt_rdv_debut=datetime(2026, 12, 5, 9, 0),
        dt_rdv_fin=datetime(2026, 12, 5, 11, 0),
        chauffeur="Kamel Chauffeur",
        camion="187 TU 0232",
        generer_pdf_be_fn=lambda r, d, p: generer_bon_enlevement_pdf(r, d, p),
    )
    rec = res_be["rec"]
    assert rec is not None and rec.id_reclamation is not None

    # 1a. Mes missions expose la mission ENLEVEMENT et le statut financier
    r_list = client.get("/api/visites/mes-visites", headers=hdr_chauf)
    assert r_list.status_code == 200
    missions = r_list.json()["visites"]
    assert len(missions) == 1
    assert missions[0]["type_mission"] == "ENLEVEMENT"
    assert missions[0]["est_payant"] is True
    assert missions[0]["peut_remettre"] is False

    # Filtre type_mission=VISITE ne doit pas retourner cette mission ENLEVEMENT
    r_list_vis = client.get("/api/visites/mes-visites?type_mission=VISITE", headers=hdr_chauf)
    assert r_list_vis.status_code == 200
    assert r_list_vis.json()["visites"] == []

    # 1b. Confirmation terrain de l'enlèvement -> signe BE-, génère BR-, passe à BON_RETOUR_EMIS
    sig_b64 = _make_signature_png_b64()
    r_enlev = client.post(
        f"/api/visites/{rec.id_reclamation}/enlevement",
        headers=hdr_chauf,
        json={
            "row_version": rec.row_version,
            "chauffeur": "Kamel Chauffeur",
            "camion": "187 TU 0232",
            "commentaire": "Salon chargé sans choc",
            "signature_base64": sig_b64,
            "generer_br": True,
        },
    )
    assert r_enlev.status_code == 200, r_enlev.text
    enlev_data = r_enlev.json()
    assert enlev_data["statut_global"] == StatutDossier.BON_RETOUR_EMIS.value
    assert enlev_data["be_numero"].startswith("BE-")
    assert enlev_data["br_numero"].startswith("BR-")

    r_br_pdf = client.get(enlev_data["br_pdf_url"], headers=hdr_chauf)
    assert r_br_pdf.status_code == 200
    assert r_br_pdf.headers["content-type"].startswith("application/pdf")
    assert len(PdfReader(io.BytesIO(r_br_pdf.content)).pages) >= 1

    # 1c. Scan QR par technicien USINE (insensible à la casse) + pointage atelier 1-clic
    r_qr = client.get(f"/api/dossiers/par-numero/{rec.numero_dossier.lower()}", headers=hdr_atelier)
    assert r_qr.status_code == 200, r_qr.text
    qr_data = r_qr.json()
    assert qr_data["numero_dossier"] == rec.numero_dossier
    assert any(t["statut_cible"] == "RECU_USINE" for t in qr_data["transitions_rapides_atelier"])

    r_pt1 = client.post(
        f"/api/dossiers/{rec.id_reclamation}/pointage-atelier",
        headers=hdr_atelier,
        json={"statut_cible": "RECU_USINE", "row_version": qr_data["row_version"]},
    )
    assert r_pt1.status_code == 200, r_pt1.text
    assert r_pt1.json()["statut_global"] == "RECU_USINE"
    assert r_pt1.json()["id_agent_atelier"] == ag_us.id_agent

    r_pt2 = client.post(
        f"/api/dossiers/{rec.id_reclamation}/pointage-atelier",
        headers=hdr_atelier,
        json={"statut_cible": "EN_DIAGNOSTIC", "row_version": r_pt1.json()["row_version"]},
    )
    assert r_pt2.status_code == 200
    assert r_pt2.json()["statut_global"] == "EN_DIAGNOSTIC"
    # Dossier payant en diagnostic : EN_REPARATION ne doit pas être proposé en 1-clic avant devis
    assert not any(t["statut_cible"] == "EN_REPARATION" for t in r_pt2.json()["transitions_rapides_atelier"])

    # 1d. Devis (120.000 TND TTC), acceptation, réparation + pointage REPARE par QR, planification livraison
    assert rec.id_reclamation is not None
    id_rec = rec.id_reclamation
    rec = db.get_reclamation(id_rec)
    assert rec is not None
    rec = db.changer_statut(id_rec, StatutDossier.ATTENTE_ACCORD_DEVIS, "admin", RoleUtilisateur.ADMIN, rec.row_version)
    dev = db.creer_document(
        SAVDocument(
            id_reclamation=id_rec,
            type_document=TypeDocument.DEVIS_SAV,
            numero_document="",
            droit_timbre=Decimal("1.000"),
            lignes=[
                SAVLigneChiffrage(
                    type_prestation=TypePrestation.MAIN_OEUVRE,
                    designation_prestation="Réfection cuir",
                    quantite=Decimal("1.000"),
                    prix_unitaire_ht=Decimal("100.000"),
                    remise_pct=Decimal("0.00"),
                    taux_tva=Decimal("19.00"),
                )
            ],
        ),
        utilisateur="admin",
    )
    assert dev.id_document is not None and dev.montant_ttc == Decimal("120.000")

    rec = db.changer_statut(id_rec, StatutDossier.EN_REPARATION, "admin", RoleUtilisateur.ADMIN, rec.row_version)
    r_rep = client.post(
        f"/api/dossiers/{id_rec}/pointage-atelier",
        headers=hdr_atelier,
        json={"statut_cible": "REPARE", "row_version": rec.row_version},
    )
    assert r_rep.status_code == 200 and r_rep.json()["statut_global"] == "REPARE"

    rec = db.get_reclamation(id_rec)
    assert rec is not None
    rec = db.changer_statut(id_rec, StatutDossier.RDV_LIVRAISON_PLANIFIE, "admin", RoleUtilisateur.ADMIN, rec.row_version)

    # 1e. Détail LIVRAISON expose le verrou RG-30 et bloque la remise non soldée (même avec derogation_remise=True par TECHNICIEN)
    r_det = client.get(f"/api/visites/{id_rec}", headers=hdr_chauf)
    assert r_det.status_code == 200
    det = r_det.json()
    assert det["type_mission"] == "LIVRAISON"
    assert det["finances"]["peut_remettre"] is False
    assert det["finances"]["reste_a_payer"] == "120.000"
    assert det["finances"]["devis_actif"]["numero_document"] == dev.numero_document

    r_liv_block = client.post(
        f"/api/visites/{id_rec}/livraison",
        headers=hdr_chauf,
        json={"row_version": rec.row_version, "signature_base64": sig_b64, "derogation_remise": True},
    )
    assert r_liv_block.status_code == 400
    assert "RG-30" in r_liv_block.json()["detail"]

    # 1f. Encaissement complet -> livraison signée acceptée, BL-SAV- chiffré (120.000 TND) + CLOTURE_LIVRE
    db.enregistrer_reglement(
        SAVReglement(
            id_document=dev.id_document,
            montant=Decimal("120.000"),
            mode_reglement=ModeReglement.ESPECES,
            encaisse_par="caisse1",
        )
    )
    rec = db.get_reclamation(id_rec)
    assert rec is not None
    r_liv_ok = client.post(
        f"/api/visites/{id_rec}/livraison",
        headers=hdr_chauf,
        json={
            "row_version": rec.row_version,
            "chauffeur": "Kamel Chauffeur",
            "camion": "187 TU 0232",
            "commentaire": "Remis au client en bon état",
            "signature_base64": sig_b64,
        },
    )
    assert r_liv_ok.status_code == 200, r_liv_ok.text
    liv_data = r_liv_ok.json()
    assert liv_data["statut_global"] == StatutDossier.CLOTURE_LIVRE.value
    assert liv_data["numero_document"].startswith("BL-SAV-")

    bl_doc = db.get_document(liv_data["id_document"])
    assert bl_doc is not None
    assert bl_doc.montant_ttc == Decimal("120.000")
    assert bl_doc.signature_client_chemin is not None

    r_bl_pdf = client.get(liv_data["pdf_url"], headers=hdr_chauf)
    assert r_bl_pdf.status_code == 200
    assert r_bl_pdf.headers["content-type"].startswith("application/pdf")


# =============================================================================
# 2. INTÉGRITÉ STATIQUE PWA (DOM IDs, OFFLINE INDEXEDDB, SERVICE WORKER)
# =============================================================================

def test_pwa_fichiers_statiques_offline_et_dom_ids() -> None:
    root = Path(__file__).resolve().parent.parent / "mobile_web"
    html = (root / "index.html").read_text(encoding="utf-8")
    js = (root / "app.js").read_text(encoding="utf-8")
    sw = (root / "sw.js").read_text(encoding="utf-8")

    html_ids = set(re.findall(r'id="([^"]+)"', html))
    js_ids = set(re.findall(r'\$\("([^"]+)"\)', js))
    missing = js_ids - html_ids
    assert not missing, f"IDs référencés dans app.js mais absents de index.html : {missing}"

    for token in ("sav_offline_db", "postJsonOrQueue(", "enqueueOffline(", "flushOfflineQueue(", "BarcodeDetector", "/enlevement", "/livraison", "/pointage-atelier"):
        assert token in js, f"Élément PWA manquant dans app.js : {token}"

    assert "sav-pwa-v15" in sw
    assert 'data-filter="HISTORIQUE"' in html
    assert "/api/visites/historique" in js
    assert (root / "icon-192.png").exists() and (root / "icon-512.png").exists()
    manifest = (root / "manifest.json").read_text(encoding="utf-8")
    assert "icon-192.png" in manifest and "icon-512.png" in manifest


# =============================================================================
# 3. FILTRES AVANCÉS, PAGINATION & RECHERCHE EXACTE QR (`SAV-`)
# =============================================================================

def test_filtres_avances_pagination_et_recherche_qr_numero(tmp_path: Path) -> None:
    db = SAVDatabase(tmp_path / "sav.db")
    ag1 = db.creer_agent(SAVAgent(nom_complet="Tech Alpha", profil_technicien="DOMICILE"))
    ag2 = db.creer_agent(SAVAgent(nom_complet="Tech Beta", profil_technicien="POLYVALENT"))

    r1 = _creer_dossier_simple(db, nom_client="Client 1", mode=ModeIntervention.VISITE_DOMICILE, garantie=TypeGarantie.SOUS_GARANTIE, id_agent=ag1.id_agent)
    r2 = _creer_dossier_simple(db, nom_client="Client 2", mode=ModeIntervention.RETOUR_USINE, garantie=TypeGarantie.HORS_GARANTIE, id_agent=ag2.id_agent)
    r3 = _creer_dossier_simple(db, nom_client="Client 3", mode=ModeIntervention.RETOUR_USINE, garantie=TypeGarantie.SOUS_GARANTIE, id_agent=ag1.id_agent)
    r4 = _creer_dossier_simple(db, nom_client="Client 4", mode=ModeIntervention.VISITE_DOMICILE, garantie=TypeGarantie.EXTERNE_PAYANT, type_ligne=TypeLigne.ARTICLE_EXTERNE, id_agent=ag2.id_agent)
    r5 = _creer_dossier_simple(db, nom_client="Client 5", mode=ModeIntervention.RETOUR_USINE, garantie=TypeGarantie.SOUS_GARANTIE, id_agent=ag1.id_agent)

    # Fixer des dates de création distinctes pour tester le filtre période
    with db._connection() as conn:
        conn.execute("UPDATE sav_reclamations SET date_creation = '2026-10-05 10:00:00' WHERE id_reclamation = ?", (r1.id_reclamation,))
        conn.execute("UPDATE sav_reclamations SET date_creation = '2026-11-15 10:00:00' WHERE id_reclamation = ?", (r2.id_reclamation,))
        conn.execute("UPDATE sav_reclamations SET date_creation = '2026-11-20 10:00:00' WHERE id_reclamation = ?", (r3.id_reclamation,))
        conn.execute("UPDATE sav_reclamations SET date_creation = '2026-11-25 10:00:00' WHERE id_reclamation = ?", (r4.id_reclamation,))
        conn.execute("UPDATE sav_reclamations SET date_creation = '2026-11-28 10:00:00' WHERE id_reclamation = ?", (r5.id_reclamation,))

    assert db.compter_reclamations() == 5
    assert db.compter_reclamations(mode_intervention=ModeIntervention.RETOUR_USINE) == 3
    assert db.compter_reclamations(garantie_filtre="PAYANT") == 2
    assert db.compter_reclamations(garantie_filtre="SOUS_GARANTIE") == 3
    assert db.compter_reclamations(date_debut=date(2026, 11, 1), date_fin=date(2026, 11, 30)) == 4
    assert db.compter_reclamations(id_agent_affecte=ag2.id_agent, garantie_filtre="PAYANT") == 2

    # Pagination stricte sans recouvrement
    page1 = db.lister_reclamations(limit=2, offset=0)
    page2 = db.lister_reclamations(limit=2, offset=2)
    page3 = db.lister_reclamations(limit=2, offset=4)
    assert len(page1) == 2 and len(page2) == 2 and len(page3) == 1
    ids_all = [x["id_reclamation"] for x in page1 + page2 + page3]
    assert len(set(ids_all)) == 5

    # Recherche exacte par numéro (scan douchette / QR)
    found = db.get_reclamation_by_numero(f"  {r3.numero_dossier.lower()}  ")
    assert found is not None and found.id_reclamation == r3.id_reclamation
    assert db.get_reclamation_by_numero("SAV-9999-9999") is None


# =============================================================================
# 4. PLANNING & TOURNÉES : REPLANIFICATION RG-26, PROFIL DOMICILE & EXPORT
# =============================================================================

def test_planning_tournees_replanification_rg26_et_export(tmp_path: Path) -> None:
    from ui.tab_planning import _export_rows_excel_or_csv

    db = SAVDatabase(tmp_path / "sav.db")
    ag_dom = db.creer_agent(SAVAgent(nom_complet="Kamel Dom", profil_technicien="DOMICILE"))
    ag_poly = db.creer_agent(SAVAgent(nom_complet="Ali Poly", profil_technicien="POLYVALENT"))
    ag_us = db.creer_agent(SAVAgent(nom_complet="Sami Usine", profil_technicien="USINE"))
    db.ajouter_camion("187 TU 0232", "Isuzu NPR")

    r1 = _creer_dossier_simple(db, nom_client="Client Visite", mode=ModeIntervention.VISITE_DOMICILE, id_agent=ag_dom.id_agent)
    r2 = _creer_dossier_simple(db, nom_client="Client Enlev", mode=ModeIntervention.RETOUR_USINE, id_agent=ag_dom.id_agent)
    assert r1.id_reclamation is not None and r2.id_reclamation is not None

    rdv1 = db.planifier_rdv(
        SAVRendezVous(
            id_reclamation=r1.id_reclamation,
            type_rdv=TypeRdv.VISITE,
            date_debut=datetime(2026, 12, 2, 9, 0),
            date_fin=datetime(2026, 12, 2, 11, 0),
            id_agent=ag_dom.id_agent,
            adresse="Tunis",
        )
    )
    rdv2 = db.planifier_rdv(
        SAVRendezVous(
            id_reclamation=r2.id_reclamation,
            type_rdv=TypeRdv.ENLEVEMENT,
            date_debut=datetime(2026, 12, 2, 14, 0),
            date_fin=datetime(2026, 12, 2, 16, 0),
            id_agent=ag_dom.id_agent,
            adresse="Ariana",
        )
    )
    assert rdv1.id_rdv is not None and rdv2.id_rdv is not None

    # Passer r2 en ENLEVEMENT_PLANIFIE et associer un BE- avec camion
    assert r2.id_reclamation is not None
    id_r2 = r2.id_reclamation
    r2 = db.changer_statut(id_r2, StatutDossier.ENLEVEMENT_PLANIFIE, "admin", RoleUtilisateur.ADMIN, r2.row_version)
    db.creer_document(
        SAVDocument(
            id_reclamation=id_r2,
            type_document=TypeDocument.BON_ENLEVEMENT,
            numero_document="",
            chauffeur="Kamel Dom",
            camion="187 TU 0232 (Isuzu NPR)",
        ),
        utilisateur="admin",
    )

    plan_semaine = db.lister_planning_rdv(date_debut=date(2026, 12, 1), date_fin=date(2026, 12, 7))
    assert len(plan_semaine) == 2

    plan_camion = db.lister_planning_rdv(date_debut=date(2026, 12, 1), date_fin=date(2026, 12, 7), camion="187 TU 0232")
    assert len(plan_camion) == 1 and plan_camion[0]["id_reclamation"] == r2.id_reclamation

    # Replanification en conflit d'agenda -> ScheduleConflictError (RG-26)
    with pytest.raises(ScheduleConflictError):
        db.replanifier_rdv(
            rdv2.id_rdv,
            datetime(2026, 12, 2, 10, 0),
            datetime(2026, 12, 2, 12, 0),
            id_agent=ag_dom.id_agent,
            utilisateur="admin",
        )

    # Replanification d'une VISITE vers un technicien USINE seul -> WorkflowError
    with pytest.raises(WorkflowError):
        db.replanifier_rdv(
            rdv1.id_rdv,
            datetime(2026, 12, 3, 9, 0),
            datetime(2026, 12, 3, 11, 0),
            id_agent=ag_us.id_agent,
            utilisateur="admin",
        )

    # Replanification valide vers un technicien POLYVALENT + trace d'audit
    db.replanifier_rdv(
        rdv1.id_rdv,
        datetime(2026, 12, 3, 9, 0),
        datetime(2026, 12, 3, 11, 0),
        id_agent=ag_poly.id_agent,
        utilisateur="admin",
    )
    plan_j3 = db.lister_planning_rdv(date_debut=date(2026, 12, 3), date_fin=date(2026, 12, 3), id_agent=ag_poly.id_agent)
    assert len(plan_j3) == 1 and plan_j3[0]["id_rdv"] == rdv1.id_rdv
    rec1_after = db.get_reclamation(r1.id_reclamation)
    assert rec1_after is not None
    assert any("Replanification RDV VISITE" in (h.commentaire_technique or "") for h in rec1_after.historique)

    # Export Excel (.xlsx) et CSV (.csv)
    out_xlsx = _export_rows_excel_or_csv(tmp_path / "feuille_route.xlsx", ["Date", "Dossier"], [["2026-12-03", r1.numero_dossier]])
    out_csv = _export_rows_excel_or_csv(tmp_path / "feuille_route.csv", ["Date", "Dossier"], [["2026-12-03", r1.numero_dossier]])
    assert out_xlsx.exists() and out_xlsx.stat().st_size > 0
    assert out_csv.exists() and r1.numero_dossier in out_csv.read_text(encoding="utf-8-sig")


# =============================================================================
# 5. DÉLAIS PAR ÉTAPE & RETOURS FOURNISSEURS (PILOTAGE + KPI)
# =============================================================================

def test_delais_par_etape_et_retours_fournisseurs_kpis(tmp_path: Path) -> None:
    db = SAVDatabase(tmp_path / "sav.db")
    ag_us = db.creer_agent(SAVAgent(nom_complet="Sami Atelier", profil_technicien="USINE"))

    r1 = _creer_dossier_simple(db, nom_client="Cli Nord 1", garantie=TypeGarantie.SOUS_GARANTIE, fournisseur="MEUBLES NORD")
    r2 = _creer_dossier_simple(db, nom_client="Cli Nord 2", garantie=TypeGarantie.SOUS_GARANTIE, fournisseur="MEUBLES NORD")
    r3 = _creer_dossier_simple(db, nom_client="Cli Italia", garantie=TypeGarantie.HORS_GARANTIE, fournisseur="ITALIA SOFA")
    assert r1.id_reclamation is not None and r1.lignes[0].id_ligne is not None

    # Injecter des horodatages précis sur r1 : OUVERT->USINE = 1 j, USINE->REPARE = 3 j, REPARE->CLOTURE = 1 j, Global = 5 j
    with db._connection() as conn:
        conn.execute(
            """
            UPDATE sav_reclamations
            SET date_creation = '2026-11-01 08:00:00',
                date_reception_usine = '2026-11-02 08:00:00',
                date_fin_reparation = '2026-11-05 08:00:00',
                date_cloture = '2026-11-06 08:00:00'
            WHERE id_reclamation = ?
            """,
            (r1.id_reclamation,),
        )
        conn.execute(
            """
            INSERT INTO sav_historique_statuts (
                id_reclamation, ancien_statut, nouveau_statut, date_changement, utilisateur_action, commentaire_technique
            ) VALUES (?, 'RDV_VISITE_PLANIFIE', 'VISITE_EFFECTUEE', '2026-11-01 20:00:00', 'tech1', 'Visite faite')
            """,
            (r1.id_reclamation,),
        )

    delais = {d["code"]: d for d in db.calculer_delais_etapes()}
    assert delais["OUVERT_VISITE"]["moyenne_heures"] == 12.0
    assert delais["OUVERT_USINE"]["moyenne_jours"] == 1.0
    assert delais["USINE_REPARE"]["moyenne_jours"] == 3.0
    assert delais["REPARE_CLOTURE"]["moyenne_jours"] == 1.0
    assert delais["CYCLE_GLOBAL"]["moyenne_jours"] == 5.0

    # Consommation de pièces atelier sur r1 (2 x 45.500 = 91.000 TND)
    db.enregistrer_piece_consommee(
        SAVPieceConsommee(
            id_reclamation=r1.id_reclamation,
            id_ligne=r1.lignes[0].id_ligne,
            code_piece_erp="MEC-01",
            designation="Mécanisme relax",
            quantite=Decimal("2.000"),
            cout_unitaire=Decimal("45.500"),
            id_agent=ag_us.id_agent,  # type: ignore[arg-type]
        )
    )

    fourn_sg = db.calculer_retours_fournisseurs(sous_garantie_seulement=True)
    assert len(fourn_sg) == 1
    assert fourn_sg[0]["fournisseur"] == "MEUBLES NORD"
    assert fourn_sg[0]["nb_dossiers"] == 2
    assert fourn_sg[0]["cout_pieces_tnd"] == Decimal("91.000")

    fourn_tous = db.calculer_retours_fournisseurs(sous_garantie_seulement=False)
    assert len(fourn_tous) == 2

    kpis = db.calculer_kpis()
    assert "delais_etapes" in kpis and "retours_fournisseurs" in kpis
    assert len(kpis["delais_etapes"]) == 5


# =============================================================================
# 6. ALERTES ÉTENDUES (ENLEVEMENT VISITE_DOMICILE, VISITE, DEVIS, RESTITUTION)
# =============================================================================

def test_nouvelles_alertes_enlevement_visite_devis_et_restitution(tmp_path: Path) -> None:
    db = SAVDatabase(tmp_path / "sav.db")
    with db._connection() as conn:
        conn.execute("INSERT INTO sav_clients (id_client_sav, nom_raison_sociale, telephone) VALUES (1, 'CLIENT ALERTE', '25 821 446')")
        dossiers = [
            # 1. Clôturé : jamais d'alerte
            ("SAV-2026-0001", "2026-11-29 10:00:00", "2026-11-29 12:00:00", "VISITE_DOMICILE", "CLOTURE_LIVRE", None),
            # 2. Attente accord devis sans devis émis (bloqué)
            ("SAV-2026-0002", "2026-11-29 10:00:00", "2026-11-29 15:00:00", "VISITE_DOMICILE", "ATTENTE_ACCORD_DEVIS", None),
            # 3. Réparé en attente livraison
            ("SAV-2026-0003", "2026-11-30 09:00:00", "2026-11-30 14:00:00", "RETOUR_USINE", "REPARE", "2026-11-30 14:00:00"),
            # 4. ENLEVEMENT_PLANIFIE issu d'une VISITE_DOMICILE (cas qui échappait avant correctif)
            ("SAV-2026-0004", "2026-11-30 10:00:00", "2026-11-30 11:00:00", "VISITE_DOMICILE", "ENLEVEMENT_PLANIFIE", None),
            # 5. RDV visite à domicile dépassé
            ("SAV-2026-0005", "2026-11-30 10:00:00", "2026-11-30 10:00:00", "VISITE_DOMICILE", "RDV_VISITE_PLANIFIE", None),
            # 6. Restitution sans réparation en attente
            ("SAV-2026-0006", "2026-11-30 10:00:00", "2026-12-01 10:00:00", "RETOUR_USINE", "RESTITUTION_SANS_REPARATION", None),
        ]
        for num, dcrea, dmod, mode, st, drep in dossiers:
            conn.execute(
                """
                INSERT INTO sav_reclamations (
                    numero_dossier, date_creation, cree_par, date_modification, modifie_par,
                    canal_reception, priorite, source_origine, id_client_sav,
                    mode_intervention, statut_global, date_fin_reparation
                ) VALUES (?, ?, 'admin', ?, 'admin', 'MAGASIN', 'NORMALE', 'EXTERNE', 1, ?, ?, ?)
                """,
                (num, dcrea, dmod, mode, st, drep),
            )
        conn.execute(
            "INSERT INTO sav_rendez_vous (id_reclamation, type_rdv, date_debut, statut_rdv) VALUES (4, 'ENLEVEMENT', '2026-12-02 09:00:00', 'PLANIFIE')"
        )
        conn.execute(
            "INSERT INTO sav_rendez_vous (id_reclamation, type_rdv, date_debut, statut_rdv) VALUES (5, 'VISITE', '2026-12-01 10:00:00', 'PLANIFIE')"
        )

    # Le jour même (30/11/2026) : aucune alerte
    assert db.detecter_alertes(reference_date=date(2026, 11, 30)) == []

    # Au 10/12/2026 : les 5 dossiers ouverts remontent tous avec le bon type et la bonne gravité
    alertes = db.detecter_alertes(reference_date=date(2026, 12, 10))
    by_num = {a["numero_dossier"]: a for a in alertes}
    assert "SAV-2026-0001" not in by_num
    assert by_num["SAV-2026-0002"]["type_alerte"] == "DEVIS_EN_ATTENTE" and by_num["SAV-2026-0002"]["gravite"] == "CRITIQUE"
    assert by_num["SAV-2026-0003"]["type_alerte"] == "RETARD_LIVRAISON"
    assert by_num["SAV-2026-0004"]["type_alerte"] == "BR_NON_EFFECTUE" and by_num["SAV-2026-0004"]["gravite"] == "CRITIQUE"
    assert by_num["SAV-2026-0005"]["type_alerte"] == "VISITE_DEPASSEE" and by_num["SAV-2026-0005"]["gravite"] == "CRITIQUE"
    assert by_num["SAV-2026-0006"]["type_alerte"] == "RETARD_LIVRAISON"

    # Désactivation sélective via config alertes
    db.set_config_alertes({"active_visite": False, "active_devis": False})
    alertes_filtrees = db.detecter_alertes(reference_date=date(2026, 12, 10))
    types_restants = {a["type_alerte"] for a in alertes_filtrees}
    assert "VISITE_DEPASSEE" not in types_restants
    assert "DEVIS_EN_ATTENTE" not in types_restants
    assert "BR_NON_EFFECTUE" in types_restants


# =============================================================================
# 7. UI CONFIGURATION : ONGLET ALERTES + SMOKE IMPORT NOUVEAUX ONGLETS
# =============================================================================

def test_dialog_configuration_onglet_alertes_aller_retour(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from PySide6.QtWidgets import QApplication, QMessageBox
    import ui.tab_pilotage  # noqa: F401
    import ui.tab_planning  # noqa: F401
    from ui.dialog_configuration import DialogConfigurationSAV

    _app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **kw: QMessageBox.StandardButton.Ok)

    db = SAVDatabase(tmp_path / "sav.db")
    dlg = DialogConfigurationSAV(db)
    try:
        assert dlg.chk_al_visite.isChecked() is True
        assert dlg.chk_al_devis.isChecked() is True
        assert dlg.spn_devis.value() == 5 and dlg.spn_devis.isEnabled() is True

        # Désactiver l'alerte devis désactive son spinbox
        dlg.chk_al_devis.setChecked(False)
        assert dlg.spn_devis.isEnabled() is False
        dlg.chk_al_devis.setChecked(True)
        assert dlg.spn_devis.isEnabled() is True

        dlg.chk_al_visite.setChecked(False)
        dlg.spn_devis.setValue(8)
        dlg.spn_br.setValue(4)
        dlg._save_seuils()

        cfg = db.get_config_alertes()
        assert cfg["active_visite"] is False
        assert cfg["active_devis"] is True
        assert cfg["seuil_devis_jours"] == 8
        assert cfg["seuil_br_jours"] == 4
    finally:
        dlg.close()


def test_pwa_technicien_sans_agent_lie_et_chauffeur_sur_rdv_enlevement(tmp_path: Path) -> None:
    db = SAVDatabase(tmp_path / "data" / "sav.db")
    ag_vis = db.creer_agent(SAVAgent(nom_complet="Tech Visite", profil_technicien="DOMICILE"))
    ag_chauf = db.creer_agent(SAVAgent(nom_complet="Chauffeur Camion", profil_technicien="DOMICILE"))

    # Compte TECHNICIEN sans id_agent (cas d'erreur de paramétrage)
    db.creer_utilisateur(
        SAVUtilisateur(login="tech_non_lie", nom_complet="Tech Non Lié", role=RoleUtilisateur.TECHNICIEN, id_agent=None),
        "Pass1234!",
    )
    # Compte chauffeur lié à ag_chauf
    db.creer_utilisateur(
        SAVUtilisateur(login="chauf2", nom_complet="Chauffeur Camion", role=RoleUtilisateur.TECHNICIEN, id_agent=ag_chauf.id_agent),
        "Pass1234!",
    )

    rec = _creer_dossier_simple(db, nom_client="Client Enlev", mode=ModeIntervention.VISITE_DOMICILE, id_agent=ag_vis.id_agent)
    assert rec.id_reclamation is not None
    id_rec = rec.id_reclamation
    rec = db.changer_statut(id_rec, StatutDossier.ENLEVEMENT_PLANIFIE, "admin", RoleUtilisateur.ADMIN, rec.row_version)
    # RDV enlèvement affecté au chauffeur ag_chauf (différent du technicien de visite ag_vis)
    db.planifier_rdv(
        SAVRendezVous(
            id_reclamation=id_rec,
            type_rdv=TypeRdv.ENLEVEMENT,
            date_debut=datetime(2026, 12, 8, 9, 0),
            date_fin=datetime(2026, 12, 8, 11, 0),
            id_agent=ag_chauf.id_agent,
            adresse="Tunis",
        )
    )

    app = create_mobile_app(db=db, media_dir=tmp_path / "media", jwt_secret="secret-test-403-32-chars-minimum", static_dir=tmp_path / "no")
    client = TestClient(app)

    def _hdr(login: str) -> dict[str, str]:
        r = client.post("/api/auth/login", json={"login": login, "password": "Pass1234!"})
        assert r.status_code == 200
        return {"Authorization": f"Bearer {r.json()['access_token']}"}

    # 1. Technicien non lié ne doit voir AUCUN dossier et reçoit un warning clair + 403 explicite sur le détail
    h_unlinked = _hdr("tech_non_lie")
    r_list_u = client.get("/api/visites/mes-visites", headers=h_unlinked)
    assert r_list_u.status_code == 200
    assert r_list_u.json()["visites"] == []
    assert "warning" in r_list_u.json()
    r_det_u = client.get(f"/api/visites/{rec.id_reclamation}", headers=h_unlinked)
    assert r_det_u.status_code == 403

    # 2. Chauffeur affecté sur le RDV ENLEVEMENT voit le dossier ET peut l'ouvrir (200)
    h_ch = _hdr("chauf2")
    r_list_c = client.get("/api/visites/mes-visites", headers=h_ch)
    assert r_list_c.status_code == 200
    assert len(r_list_c.json()["visites"]) == 1
    r_det_c = client.get(f"/api/visites/{rec.id_reclamation}", headers=h_ch)
    assert r_det_c.status_code == 200 and r_det_c.json()["id_reclamation"] == rec.id_reclamation

    # 3. Vue des anciennes opérations (/api/visites/historique) : clôture + isolation technicien
    rec_hist = _creer_dossier_simple(db, nom_client="Client Cloture", mode=ModeIntervention.VISITE_DOMICILE, id_agent=ag_chauf.id_agent)
    assert rec_hist.id_reclamation is not None
    rec_hist, bl_hist = db.cloturer_rapide(rec_hist.id_reclamation, "admin", RoleUtilisateur.ADMIN, rec_hist.row_version)
    assert bl_hist is not None

    r_hist_c = client.get("/api/visites/historique", headers=h_ch)
    assert r_hist_c.status_code == 200
    ops_c = r_hist_c.json()["operations"]
    assert len(ops_c) == 1
    assert ops_c[0]["numero_dossier"] == rec_hist.numero_dossier
    assert ops_c[0]["statut_global"] == "CLOTURE_LIVRE"
    assert any(d["numero_document"] == bl_hist.numero_document for d in ops_c[0]["documents"])
    # Le technicien non lié ne voit aucune ancienne opération
    assert client.get("/api/visites/historique", headers=h_unlinked).json()["operations"] == []


def test_garde_attente_accord_devis_sous_garantie_et_deblocage_legacy(tmp_path: Path) -> None:
    db = SAVDatabase(tmp_path / "sav.db")
    ag_dom = db.creer_agent(SAVAgent(nom_complet="Tech Visite Garde", specialite="Salon", profil_technicien="DOMICILE"))
    assert ag_dom.id_agent is not None

    # 1. Un dossier 100 % SOUS_GARANTIE ne peut jamais entrer en ATTENTE_ACCORD_DEVIS
    rec_sg = _creer_dossier_simple(
        db,
        nom_client="Client Garantie",
        mode=ModeIntervention.VISITE_DOMICILE,
        garantie=TypeGarantie.SOUS_GARANTIE,
        id_agent=ag_dom.id_agent,
    )
    assert rec_sg.id_reclamation is not None
    id_sg = rec_sg.id_reclamation
    rec_sg = db.changer_statut(id_sg, StatutDossier.RDV_VISITE_PLANIFIE, "admin", RoleUtilisateur.ADMIN, rec_sg.row_version)
    rec_sg = db.changer_statut(id_sg, StatutDossier.VISITE_EFFECTUEE, "admin", RoleUtilisateur.ADMIN, rec_sg.row_version)
    with pytest.raises(WorkflowError):
        db.changer_statut(id_sg, StatutDossier.ATTENTE_ACCORD_DEVIS, "admin", RoleUtilisateur.ADMIN, rec_sg.row_version)

    # 2. Si un ancien dossier SOUS_GARANTIE se trouve déjà bloqué en ATTENTE_ACCORD_DEVIS,
    #    il peut en sortir vers EN_REPARATION même avec exiger_devis_pour_accord=True
    with db._connection() as conn:
        conn.execute("UPDATE sav_reclamations SET statut_global = 'ATTENTE_ACCORD_DEVIS' WHERE id_reclamation = ?", (id_sg,))
    rec_sg = db.get_reclamation(id_sg)
    assert rec_sg is not None
    rec_sg = db.changer_statut(
        id_sg,
        StatutDossier.EN_REPARATION,
        "admin",
        RoleUtilisateur.ADMIN,
        rec_sg.row_version,
        exiger_devis_pour_accord=True,
    )
    assert rec_sg.statut_global == StatutDossier.EN_REPARATION
    assert any("Sortie sans devis" in (h.commentaire_technique or "") for h in rec_sg.historique)

    # 3. Pour un dossier HORS_GARANTIE, l'entrée en ATTENTE_ACCORD_DEVIS est autorisée
    #    et la sortie avec exiger_devis_pour_accord=True reste bloquée tant qu'aucun devis n'est émis
    rec_hg = _creer_dossier_simple(
        db,
        nom_client="Client Payant",
        mode=ModeIntervention.VISITE_DOMICILE,
        garantie=TypeGarantie.HORS_GARANTIE,
        id_agent=ag_dom.id_agent,
    )
    assert rec_hg.id_reclamation is not None
    id_hg = rec_hg.id_reclamation
    rec_hg = db.changer_statut(id_hg, StatutDossier.RDV_VISITE_PLANIFIE, "admin", RoleUtilisateur.ADMIN, rec_hg.row_version)
    rec_hg = db.changer_statut(id_hg, StatutDossier.VISITE_EFFECTUEE, "admin", RoleUtilisateur.ADMIN, rec_hg.row_version)
    rec_hg = db.changer_statut(id_hg, StatutDossier.ATTENTE_ACCORD_DEVIS, "admin", RoleUtilisateur.ADMIN, rec_hg.row_version)
    assert rec_hg.statut_global == StatutDossier.ATTENTE_ACCORD_DEVIS
    with pytest.raises(WorkflowError):
        db.changer_statut(
            id_hg,
            StatutDossier.EN_REPARATION,
            "admin",
            RoleUtilisateur.ADMIN,
            rec_hg.row_version,
            exiger_devis_pour_accord=True,
        )


def test_non_conformite_en_reparation_retour_usine_et_report_acompte_devis(tmp_path: Path) -> None:
    db = SAVDatabase(tmp_path / "sav.db")
    ag_dom = db.creer_agent(SAVAgent(nom_complet="Kamel Domicile", profil_technicien="DOMICILE"))
    ag_us = db.creer_agent(SAVAgent(nom_complet="Mohamed Usine", profil_technicien="USINE"))

    # 1. Visite domicile -> Devis (120.000 TND) + acompte 50.000 TND -> EN_REPARATION sur place
    rec = _creer_dossier_simple(
        db,
        nom_client="Client Non Conf",
        mode=ModeIntervention.VISITE_DOMICILE,
        garantie=TypeGarantie.HORS_GARANTIE,
        id_agent=ag_dom.id_agent,
    )
    assert rec.id_reclamation is not None
    id_rec = rec.id_reclamation
    rec = db.changer_statut(id_rec, StatutDossier.RDV_VISITE_PLANIFIE, "admin", RoleUtilisateur.ADMIN, rec.row_version)
    rec = db.changer_statut(id_rec, StatutDossier.VISITE_EFFECTUEE, "admin", RoleUtilisateur.ADMIN, rec.row_version)
    rec = db.changer_statut(id_rec, StatutDossier.ATTENTE_ACCORD_DEVIS, "admin", RoleUtilisateur.ADMIN, rec.row_version)
    dev_v1 = db.creer_document(
        SAVDocument(
            id_reclamation=id_rec,
            type_document=TypeDocument.DEVIS_SAV,
            numero_document="",
            droit_timbre=Decimal("1.000"),
            lignes=[
                SAVLigneChiffrage(
                    type_prestation=TypePrestation.MAIN_OEUVRE,
                    designation_prestation="Réparation sur place",
                    quantite=Decimal("1.000"),
                    prix_unitaire_ht=Decimal("100.000"),
                    taux_tva=Decimal("19.00"),
                )
            ],
        ),
        utilisateur="admin",
    )
    assert dev_v1.id_document is not None and dev_v1.montant_ttc == Decimal("120.000")
    db.enregistrer_reglement(
        SAVReglement(
            id_document=dev_v1.id_document,
            montant=Decimal("50.000"),
            mode_reglement=ModeReglement.ESPECES,
            encaisse_par="caisse",
        )
    )

    rec = db.get_reclamation(id_rec)
    assert rec is not None
    rec = db.changer_statut(id_rec, StatutDossier.EN_REPARATION, "admin", RoleUtilisateur.ADMIN, rec.row_version, exiger_devis_pour_accord=True)
    assert rec.statut_global == StatutDossier.EN_REPARATION

    # 2. Non-conformité sur place : motif obligatoire pour EN_REPARATION -> ENLEVEMENT_PLANIFIE
    with pytest.raises(WorkflowError):
        db.changer_statut(id_rec, StatutDossier.ENLEVEMENT_PLANIFIE, "admin", RoleUtilisateur.ADMIN, rec.row_version)

    # Avec motif écrit -> bascule proprement en ENLEVEMENT_PLANIFIE, puis BE- et BR-, sans fausser nb_reouvertures
    rec = db.changer_statut(
        id_rec,
        StatutDossier.ENLEVEMENT_PLANIFIE,
        "admin",
        RoleUtilisateur.ADMIN,
        rec.row_version,
        motif="Non-conformité réparation sur place — retour usine obligatoire",
    )
    assert rec.statut_global == StatutDossier.ENLEVEMENT_PLANIFIE
    assert rec.nb_reouvertures == 0
    doc_be = db.creer_document(
        SAVDocument(id_reclamation=id_rec, type_document=TypeDocument.BON_ENLEVEMENT, numero_document=""),
        utilisateur="admin",
    )
    assert doc_be.numero_document.startswith("BE-")

    rec = db.changer_statut(id_rec, StatutDossier.BON_RETOUR_EMIS, "admin", RoleUtilisateur.ADMIN, rec.row_version)
    doc_br = db.creer_document(
        SAVDocument(id_reclamation=id_rec, type_document=TypeDocument.BON_RETOUR, numero_document=""),
        utilisateur="admin",
    )
    assert doc_br.numero_document.startswith("BR-")

    rec = db.changer_statut(id_rec, StatutDossier.RECU_USINE, "admin", RoleUtilisateur.ADMIN, rec.row_version, id_agent_atelier=ag_us.id_agent)
    rec = db.changer_statut(id_rec, StatutDossier.EN_DIAGNOSTIC, "admin", RoleUtilisateur.ADMIN, rec.row_version)

    # 3. Révision du devis à l'usine (v2 = 179.500 TND TTC) : l'acompte de 50.000 TND est automatiquement reporté !
    dev_v2 = db.creer_nouvelle_version_devis(
        dev_v1.id_document,
        nouvelles_lignes=[
            SAVLigneChiffrage(
                type_prestation=TypePrestation.MAIN_OEUVRE,
                designation_prestation="Réfection complète atelier",
                quantite=Decimal("1.000"),
                prix_unitaire_ht=Decimal("150.000"),
                taux_tva=Decimal("19.00"),
            )
        ],
        utilisateur="admin",
        droit_timbre=Decimal("1.000"),
        motif="Surcoût atelier après non-conformité",
    )
    assert dev_v2.version == 2
    assert dev_v2.montant_ttc == Decimal("179.500")
    assert dev_v2.total_regle == Decimal("50.000")
    assert dev_v2.reste_a_payer == Decimal("129.500")
    assert dev_v2.statut_reglement.value == "ACOMPTE"

    # 4. Une fois en EN_REPARATION à l'usine (avec BR actif), impossible de reboucler vers ENLEVEMENT_PLANIFIE
    rec = db.get_reclamation(id_rec)
    assert rec is not None
    rec = db.changer_statut(id_rec, StatutDossier.EN_REPARATION, "admin", RoleUtilisateur.ADMIN, rec.row_version)
    with pytest.raises(WorkflowError):
        db.changer_statut(
            id_rec,
            StatutDossier.ENLEVEMENT_PLANIFIE,
            "admin",
            RoleUtilisateur.ADMIN,
            rec.row_version,
            motif="Déjà en usine",
        )


def test_utilisateur_technicien_lie_domicile_ou_polyvalent_uniquement(tmp_path: Path) -> None:
    from PySide6.QtWidgets import QApplication
    from ui.dialog_configuration import DialogConfigurationSAV

    _app = QApplication.instance() or QApplication([])
    db = SAVDatabase(tmp_path / "sav.db")
    ag_dom = db.creer_agent(SAVAgent(nom_complet="Kamel Domicile", profil_technicien="DOMICILE"))
    ag_poly = db.creer_agent(SAVAgent(nom_complet="Ali Polyvalent", profil_technicien="POLYVALENT"))
    ag_us = db.creer_agent(SAVAgent(nom_complet="Mohamed Usine", profil_technicien="USINE"))

    # 1. Impossible de créer un utilisateur lié à un technicien USINE uniquement
    with pytest.raises(ValueError):
        db.creer_utilisateur(
            SAVUtilisateur(login="u_usine", nom_complet="Mohamed Usine", role=RoleUtilisateur.TECHNICIEN, id_agent=ag_us.id_agent),
            "Pass1234!",
        )

    # 2. Création autorisée pour DOMICILE et POLYVALENT (Domicile/Usine)
    u_dom = db.creer_utilisateur(
        SAVUtilisateur(login="u_dom", nom_complet="Kamel", role=RoleUtilisateur.TECHNICIEN, id_agent=ag_dom.id_agent),
        "Pass1234!",
    )
    u_poly = db.creer_utilisateur(
        SAVUtilisateur(login="u_poly", nom_complet="Ali", role=RoleUtilisateur.TECHNICIEN, id_agent=ag_poly.id_agent),
        "Pass1234!",
    )
    assert u_dom.id_utilisateur is not None and u_poly.id_utilisateur is not None

    # 3. Impossible de modifier un utilisateur pour le lier à un technicien USINE
    with pytest.raises(ValueError):
        db.modifier_utilisateur(
            id_utilisateur=u_dom.id_utilisateur,
            login="u_dom",
            nom_complet="Kamel",
            role=RoleUtilisateur.TECHNICIEN,
            id_agent=ag_us.id_agent,
        )

    # 4. Impossible de basculer en USINE un technicien déjà lié à un compte utilisateur
    assert ag_dom.id_agent is not None
    with pytest.raises(ValueError):
        db.modifier_agent(
            id_agent=ag_dom.id_agent,
            nom_complet="Kamel Domicile",
            profil_technicien="USINE",
        )

    # 5. Dans Configuration -> Utilisateurs, la liste "Technicien lié (web)" exclut les agents USINE
    dlg = DialogConfigurationSAV(db)
    try:
        ids_combo = [dlg.cmb_u_agent.itemData(i) for i in range(dlg.cmb_u_agent.count())]
        assert None in ids_combo
        assert ag_dom.id_agent in ids_combo
        assert ag_poly.id_agent in ids_combo
        assert ag_us.id_agent not in ids_combo
    finally:
        dlg.close()
