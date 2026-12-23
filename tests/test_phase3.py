# -*- coding: utf-8 -*-
"""
tests/test_phase3.py — Tests Phase 3 : KPI SAV, rapprochement ERP (RG-18), admin constats rapides,
rate-limiting login (HTTP 429), étiquette atelier QR Code PDF, Dashboard PyQtGraph & audit final.
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from docs_generator import generer_etiquette_qr_pdf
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
    TypeDocument,
    TypeGarantie,
    TypeLigne,
    TypePrestation,
)
from sav_database import SAVDatabase
from stt_service import LocalSTTService


def test_kpis_rapprochement_rg18_et_admin_constats(sav_db_path: Path) -> None:
    db = SAVDatabase(sav_db_path)
    ag = db.creer_agent(SAVAgent(nom_complet="Hichem Tech"))
    assert ag.id_agent is not None

    # Admin constats rapides
    c = db.ajouter_constat_rapide("Pied cassé au transport", ordre=80)
    assert c.id_constat is not None
    db.maj_constat_rapide(c.id_constat, actif=False)
    actifs = [x.libelle for x in db.lister_constats_rapides(actifs_seulement=True)]
    assert "Pied cassé au transport" not in actifs

    # Client créé en mode dégradé (a_rapprocher_erp=True) -> rapprochement RG-18
    cli_local = SAVClient(nom_raison_sociale="Client Hors Ligne", est_externe=False, a_rapprocher_erp=True, telephone="71000000")
    rec = db.creer_reclamation(
        SAVReclamation(
            numero_dossier="",
            source_origine=SourceOrigine.EXTERNE,
            mode_intervention=ModeIntervention.RETOUR_USINE,
            client=cli_local,
            id_agent_affecte=ag.id_agent,
            lignes=[
                SAVReclamationLigne(
                    type_ligne=TypeLigne.ARTICLE_EXTERNE,
                    designation="Canapé cuir",
                    type_garantie_calcule=TypeGarantie.EXTERNE_PAYANT,
                    type_garantie_retenu=TypeGarantie.EXTERNE_PAYANT,
                )
            ],
        ),
        utilisateur="accueil",
    )
    assert rec.id_reclamation is not None and rec.client.id_client_sav is not None

    target_id = db.rapprocher_client_erp(rec.client.id_client_sav, "CLI-NEW-99")
    rec_after = db.get_reclamation(rec.id_reclamation)
    assert rec_after is not None
    assert rec_after.client.id_client_sav == target_id
    assert rec_after.client.code_client_erp == "CLI-NEW-99"
    assert rec_after.client.a_rapprocher_erp is False

    # Bon de retour en retard + devis + règlement + pièce consommée pour tester calculer_kpis()
    # (chaque document est émis à l'étape du workflow correspondante : BR à BON_RETOUR_EMIS, devis dès le diagnostic)
    rec = db.changer_statut(
        rec.id_reclamation, StatutDossier.BON_RETOUR_EMIS, "resp", RoleUtilisateur.RESPONSABLE_SAV, rec_after.row_version
    )
    assert rec.id_reclamation is not None
    db.creer_document(
        SAVDocument(
            id_reclamation=rec.id_reclamation,
            type_document=TypeDocument.BON_RETOUR,
            numero_document="",
            date_retour_previsionnelle=date.today() - timedelta(days=2),
        ),
        utilisateur="accueil",
    )
    for nxt in (StatutDossier.RECU_USINE, StatutDossier.EN_DIAGNOSTIC):
        rec = db.changer_statut(rec.id_reclamation, nxt, "resp", RoleUtilisateur.RESPONSABLE_SAV, rec.row_version)
        assert rec.id_reclamation is not None
    devis = db.creer_document(
        SAVDocument(
            id_reclamation=rec.id_reclamation,
            type_document=TypeDocument.DEVIS_SAV,
            numero_document="",
            droit_timbre=Decimal("1.000"),
            lignes=[
                SAVLigneChiffrage(
                    type_prestation=TypePrestation.MAIN_OEUVRE,
                    designation_prestation="Réparation",
                    quantite=Decimal("1.000"),
                    prix_unitaire_ht=Decimal("100.000"),
                    taux_tva=Decimal("19.00"),
                )
            ],
        ),
        utilisateur="caisse",
    )
    assert devis.id_document is not None
    db.enregistrer_reglement(
        SAVReglement(id_document=devis.id_document, montant=Decimal("120.000"), mode_reglement=ModeReglement.ESPECES, encaisse_par="caisse")
    )
    db.enregistrer_piece_consommee(
        SAVPieceConsommee(
            id_reclamation=rec.id_reclamation,
            id_ligne=rec.lignes[0].id_ligne,  # type: ignore[arg-type]
            designation="Ressort",
            quantite=Decimal("2.000"),
            cout_unitaire=Decimal("15.500"),
            id_agent=ag.id_agent,
        )
    )

    kpis = db.calculer_kpis()
    assert kpis["total_dossiers"] == 1
    assert kpis["nb_retards"] == 1
    assert kpis["ca_sav_ttc"] == Decimal("120.000")
    assert kpis["total_encaisse"] == Decimal("120.000")
    assert kpis["cout_pieces_atelier"] == Decimal("31.000")
    assert kpis["charge_agents"][0]["dossiers_actifs"] == 1


def test_mobile_login_rate_limiting_429(sav_db_path: Path, tmp_media_dir: Path) -> None:
    db = SAVDatabase(sav_db_path)
    db.creer_utilisateur(
        SAVUtilisateur(login="tech_rl", nom_complet="Tech RL", role=RoleUtilisateur.TECHNICIEN),
        "ValidPass#1",
    )
    app = create_mobile_app(db=db, stt=LocalSTTService(), media_dir=tmp_media_dir, jwt_secret="rl-secret-32-bytes-minimum-key!!")
    with TestClient(app) as client:
        for _ in range(5):
            r = client.post("/api/auth/login", json={"login": "tech_rl", "password": "wrong"})
            assert r.status_code == 401
        r6 = client.post("/api/auth/login", json={"login": "tech_rl", "password": "wrong"})
        assert r6.status_code == 429


def test_generer_etiquette_qr_pdf_et_audit_final(tmp_media_dir: Path) -> None:
    rec = SAVReclamation(
        id_reclamation=1,
        numero_dossier="SAV-2026-0042",
        source_origine=SourceOrigine.CLIENT_ERP,
        mode_intervention=ModeIntervention.RETOUR_USINE,
        client=SAVClient(code_client_erp="CLI001", nom_raison_sociale="Ben Ali Mohamed", telephone="71234567"),
        lignes=[
            SAVReclamationLigne(
                type_ligne=TypeLigne.ARTICLE_ERP,
                code_article_erp="ART-CAN-01",
                designation="Canapé Milano",
                type_garantie_calcule=TypeGarantie.SOUS_GARANTIE,
                type_garantie_retenu=TypeGarantie.SOUS_GARANTIE,
            )
        ],
    )
    out_qr = generer_etiquette_qr_pdf(rec, tmp_media_dir / "qr_SAV-2026-0042.pdf")
    assert out_qr.exists()
    assert out_qr.read_bytes().startswith(b"%PDF-")

    # Audit final tailscale_acl.json + Dashboard PyQtGraph import
    acl = json.loads(Path("deploy/tailscale_acl.json").read_text(encoding="utf-8"))
    assert acl["acls"][0]["src"] == ["tag:sav-mobile"]
    assert acl["acls"][0]["dst"] == ["tag:sav-server:443"]

    import ui.tab_dashboard
    import ui.dialog_alertes

    assert hasattr(ui.tab_dashboard, "DashboardKPITab")
    assert hasattr(ui.dialog_alertes, "DialogAlertesSAV")


def test_detection_alertes_br_reparation_livraison(sav_db_path: Path) -> None:
    db = SAVDatabase(sav_db_path)

    def _new_rec(nom: str, mode: ModeIntervention = ModeIntervention.RETOUR_USINE) -> SAVReclamation:
        return db.creer_reclamation(
            SAVReclamation(
                numero_dossier="",
                source_origine=SourceOrigine.EXTERNE,
                mode_intervention=mode,
                client=SAVClient(nom_raison_sociale=nom, est_externe=True, telephone="71000001"),
                lignes=[
                    SAVReclamationLigne(
                        type_ligne=TypeLigne.ARTICLE_EXTERNE,
                        designation="Canapé Test",
                        type_garantie_calcule=TypeGarantie.EXTERNE_PAYANT,
                        type_garantie_retenu=TypeGarantie.EXTERNE_PAYANT,
                    )
                ],
            ),
            utilisateur="accueil",
        )

    # 1. BR non effectué (ouvert retour usine sans BR)
    r_br = _new_rec("Client BR")
    assert r_br.id_reclamation is not None

    # 2. Retard de réparation (en atelier avec date_retour_previsionnelle dépassée)
    r_rep = _new_rec("Client Reparation")
    assert r_rep.id_reclamation is not None
    id_rep = r_rep.id_reclamation
    r_rep = db.changer_statut(id_rep, StatutDossier.BON_RETOUR_EMIS, "resp", RoleUtilisateur.RESPONSABLE_SAV, r_rep.row_version)
    db.creer_document(
        SAVDocument(
            id_reclamation=id_rep,
            type_document=TypeDocument.BON_RETOUR,
            numero_document="",
            date_retour_previsionnelle=date.today() - timedelta(days=3),
        ),
        utilisateur="accueil",
    )
    for nxt in (StatutDossier.RECU_USINE, StatutDossier.EN_DIAGNOSTIC, StatutDossier.EN_REPARATION):
        r_rep = db.changer_statut(id_rep, nxt, "resp", RoleUtilisateur.RESPONSABLE_SAV, r_rep.row_version)

    # 3. Retard de livraison (réparé avec date prévisionnelle dépassée)
    r_liv = _new_rec("Client Livraison")
    assert r_liv.id_reclamation is not None
    id_liv = r_liv.id_reclamation
    r_liv = db.changer_statut(id_liv, StatutDossier.BON_RETOUR_EMIS, "resp", RoleUtilisateur.RESPONSABLE_SAV, r_liv.row_version)
    db.creer_document(
        SAVDocument(
            id_reclamation=id_liv,
            type_document=TypeDocument.BON_RETOUR,
            numero_document="",
            date_retour_previsionnelle=date.today() - timedelta(days=1),
        ),
        utilisateur="accueil",
    )
    for nxt in (
        StatutDossier.RECU_USINE,
        StatutDossier.EN_DIAGNOSTIC,
        StatutDossier.EN_REPARATION,
        StatutDossier.REPARE,
    ):
        r_liv = db.changer_statut(id_liv, nxt, "resp", RoleUtilisateur.RESPONSABLE_SAV, r_liv.row_version)

    # Évaluation à J+5 : les 3 alertes doivent être détectées
    alertes = db.detecter_alertes(reference_date=date.today() + timedelta(days=5))
    types = {a["type_alerte"] for a in alertes}
    assert types == {"BR_NON_EFFECTUE", "RETARD_REPARATION", "RETARD_LIVRAISON"}
    assert all(a["jours_retard"] > 0 for a in alertes)

    # Configuration alertes : désactivation sélective de BR_NON_EFFECTUE
    cfg = db.get_config_alertes()
    cfg["active_br"] = False
    cfg["intervalle_min"] = 10
    db.set_config_alertes(cfg)
    assert db.get_config_alertes()["intervalle_min"] == 10
    types_after = {a["type_alerte"] for a in db.detecter_alertes(reference_date=date.today() + timedelta(days=5))}
    assert types_after == {"RETARD_REPARATION", "RETARD_LIVRAISON"}


def test_garantie_configurable_et_recherche_par_bc(sav_db_path: Path) -> None:
    import ui.dialog_garanties
    import ui.wizard_transition

    db = SAVDatabase(sav_db_path)
    assert db.get_duree_garantie_defaut_mois() == 12
    db.set_duree_garantie_defaut_mois(24)
    assert db.get_duree_garantie_defaut_mois() == 24

    db.definir_garantie_famille("LITERIE", 36)
    assert db.resoudre_duree_garantie_mois(famille="LITERIE", duree_erp=12) == 36
    assert db.resoudre_duree_garantie_mois(famille="AUTRE", duree_erp=None) == 24

    # Recherche réclamation par N° BC
    db.creer_reclamation(
        SAVReclamation(
            numero_dossier="",
            source_origine=SourceOrigine.BC_ERP,
            mode_intervention=ModeIntervention.RETOUR_USINE,
            client=SAVClient(code_client_erp="CLI1", nom_raison_sociale="Client BC", telephone="71111111"),
            numero_bc_erp="BC2026-7788",
            lignes=[
                SAVReclamationLigne(
                    type_ligne=TypeLigne.ARTICLE_ERP,
                    code_article_erp="ART1",
                    designation="Canapé",
                    type_garantie_calcule=TypeGarantie.SOUS_GARANTIE,
                    type_garantie_retenu=TypeGarantie.SOUS_GARANTIE,
                )
            ],
        ),
        utilisateur="accueil",
    )
    res = db.lister_reclamations(recherche="7788")
    assert len(res) == 1
    assert res[0]["numero_bc_erp"] == "BC2026-7788"
    assert hasattr(ui.dialog_garanties, "DialogParametresGarantie")
    assert hasattr(ui.wizard_transition, "WizardTransitionStatut")


def test_non_reception_livraison_nouveau_sav_meme_bc_et_historique(sav_db_path: Path) -> None:
    import ui.dialog_historique

    db = SAVDatabase(sav_db_path)
    cli = SAVClient(code_client_erp="CLI-H1", nom_raison_sociale="Client Hist", telephone="71999888")
    r1 = db.creer_reclamation(
        SAVReclamation(
            numero_dossier="",
            source_origine=SourceOrigine.BC_ERP,
            mode_intervention=ModeIntervention.RETOUR_USINE,
            client=cli,
            numero_bc_erp="BC2026-5555",
            lignes=[
                SAVReclamationLigne(
                    type_ligne=TypeLigne.ARTICLE_ERP,
                    code_article_erp="ART-1",
                    designation="Canapé",
                    type_garantie_calcule=TypeGarantie.SOUS_GARANTIE,
                    type_garantie_retenu=TypeGarantie.SOUS_GARANTIE,
                )
            ],
        ),
        utilisateur="accueil",
    )
    assert r1.id_reclamation is not None
    id1 = r1.id_reclamation
    for nxt in (
        StatutDossier.BON_RETOUR_EMIS,
        StatutDossier.RECU_USINE,
        StatutDossier.EN_DIAGNOSTIC,
        StatutDossier.EN_REPARATION,
        StatutDossier.REPARE,
        StatutDossier.RDV_LIVRAISON_PLANIFIE,
    ):
        r1 = db.changer_statut(id1, nxt, "resp", RoleUtilisateur.RESPONSABLE_SAV, r1.row_version)

    # 1a. Client absent -> report livraison (RDV_LIVRAISON_PLANIFIE -> RDV_LIVRAISON_PLANIFIE)
    r1 = db.changer_statut(
        id1, StatutDossier.RDV_LIVRAISON_PLANIFIE, "resp", RoleUtilisateur.RESPONSABLE_SAV, r1.row_version, commentaire="Client absent"
    )
    assert r1.statut_global == StatutDossier.RDV_LIVRAISON_PLANIFIE

    # 1b. Non conforme -> redémarrage du circuit (RDV_LIVRAISON_PLANIFIE -> OUVERT)
    r1 = db.changer_statut(
        id1, StatutDossier.OUVERT, "resp", RoleUtilisateur.RESPONSABLE_SAV, r1.row_version, motif="Défaut encore présent"
    )
    assert r1.statut_global == StatutDossier.OUVERT
    assert r1.nb_reouvertures == 1

    # Clôture complète du 1er dossier
    for nxt in (
        StatutDossier.BON_RETOUR_EMIS,
        StatutDossier.RECU_USINE,
        StatutDossier.EN_DIAGNOSTIC,
        StatutDossier.EN_REPARATION,
        StatutDossier.REPARE,
        StatutDossier.RDV_LIVRAISON_PLANIFIE,
        StatutDossier.CLOTURE_LIVRE,
    ):
        r1 = db.changer_statut(id1, nxt, "resp", RoleUtilisateur.RESPONSABLE_SAV, r1.row_version)

    # 2. Nouveau SAV sur le même BC après clôture (0 doublon bloquant)
    assert db.verifier_doublon_ouvert(code_client_erp="CLI-H1", code_article_erp="ART-1") == []
    r2 = db.creer_reclamation(
        SAVReclamation(
            numero_dossier="",
            source_origine=SourceOrigine.BC_ERP,
            mode_intervention=ModeIntervention.RETOUR_USINE,
            client=SAVClient(code_client_erp="CLI-H1", nom_raison_sociale="Client Hist", telephone="71999888"),
            numero_bc_erp="BC2026-5555",
            lignes=[
                SAVReclamationLigne(
                    type_ligne=TypeLigne.ARTICLE_ERP,
                    code_article_erp="ART-1",
                    designation="Canapé",
                    type_garantie_calcule=TypeGarantie.SOUS_GARANTIE,
                    type_garantie_retenu=TypeGarantie.SOUS_GARANTIE,
                )
            ],
        ),
        utilisateur="accueil",
    )
    assert r2.id_reclamation is not None and r2.id_reclamation != id1

    # 3. Historique complet par client et par BC
    hist_bc = db.lister_historique_client_bc(numero_bc_erp="BC2026-5555")
    hist_cli = db.lister_historique_client_bc(code_client_erp="CLI-H1")
    assert len(hist_bc) == 2
    assert len(hist_cli) == 2
    assert len(hist_bc[1]["etapes"]) >= 10
    assert hasattr(ui.dialog_historique, "DialogHistoriqueClientBC")


def test_utilisateurs_backup_et_api_transport(sav_db_path: Path, tmp_path: Path) -> None:
    from starlette.testclient import TestClient

    from mobile_api import create_mobile_app
    from models import SAVAgent, SAVUtilisateur

    db = SAVDatabase(sav_db_path)
    agent = db.creer_agent(SAVAgent(nom_complet="Sami Tech"))
    user = db.creer_utilisateur(
        SAVUtilisateur(
            login="sami.tech",
            nom_complet="Sami Tech",
            role=RoleUtilisateur.TECHNICIEN,
            id_agent=agent.id_agent,
        ),
        "InitPass!1",
    )
    assert user.id_utilisateur is not None
    uid = user.id_utilisateur
    users = db.lister_utilisateurs()
    assert any(u["id_utilisateur"] == uid and u["login"] == "sami.tech" for u in users)

    db.changer_mot_de_passe_utilisateur(uid, "NewPass!2")
    assert db.authentifier_utilisateur("sami.tech", "NewPass!2") is not None

    db.set_utilisateur_actif(uid, False)
    assert db.authentifier_utilisateur("sami.tech", "NewPass!2") is None
    db.set_utilisateur_actif(uid, True)

    backup_dir = tmp_path / "backups"
    bkp = db.sauvegarder_base_sqlite(backup_dir, max_backups=2)
    assert bkp.exists() and bkp.stat().st_size > 0

    db.ajouter_chauffeur("Ali Chauffeur")
    db.ajouter_camion("185 TU 4421")
    app = create_mobile_app(db=db, jwt_secret="secret-test-transport-1234567890-32bytes")
    client = TestClient(app)
    resp_login = client.post("/api/auth/login", json={"login": "sami.tech", "password": "NewPass!2"})
    assert resp_login.status_code == 200
    token = resp_login.json()["access_token"]
    resp_tr = client.get("/api/visites/transport", headers={"Authorization": f"Bearer {token}"})
    assert resp_tr.status_code == 200
    data = resp_tr.json()
    assert "Ali Chauffeur" in data["chauffeurs"]
    assert "185 TU 4421" in data["camions"]


def test_deux_techniciens_domicile_et_usine_sur_br(sav_db_path: Path) -> None:
    from starlette.testclient import TestClient

    from mobile_api import create_mobile_app
    from models import SAVAgent, SAVUtilisateur

    db = SAVDatabase(sav_db_path)
    ag_dom = db.creer_agent(SAVAgent(nom_complet="Karim Domicile", profil_technicien="DOMICILE"))
    ag_us = db.creer_agent(SAVAgent(nom_complet="Hedi Usine", profil_technicien="USINE"))
    ag_autre = db.creer_agent(SAVAgent(nom_complet="Autre Tech", profil_technicien="DOMICILE"))

    db.creer_utilisateur(
        SAVUtilisateur(login="karim.dom", nom_complet="Karim Domicile", role=RoleUtilisateur.TECHNICIEN, id_agent=ag_dom.id_agent),
        "PassDom!1",
    )
    # Un technicien USINE uniquement ne peut pas être lié à un compte utilisateur web/mobile
    with pytest.raises(ValueError, match="USINE uniquement"):
        db.creer_utilisateur(
            SAVUtilisateur(login="hedi.us", nom_complet="Hedi Usine", role=RoleUtilisateur.TECHNICIEN, id_agent=ag_us.id_agent),
            "PassUs!1",
        )
    db.creer_utilisateur(
        SAVUtilisateur(login="autre.t", nom_complet="Autre Tech", role=RoleUtilisateur.TECHNICIEN, id_agent=ag_autre.id_agent),
        "PassAutre!1",
    )

    rec = db.creer_reclamation(
        SAVReclamation(
            numero_dossier="",
            source_origine=SourceOrigine.BC_ERP,
            mode_intervention=ModeIntervention.VISITE_DOMICILE,
            client=SAVClient(code_client_erp="CLI-2T", nom_raison_sociale="Client 2 Techs", telephone="22334455"),
            id_agent_affecte=ag_dom.id_agent,
            lignes=[
                SAVReclamationLigne(
                    type_ligne=TypeLigne.ARTICLE_ERP,
                    code_article_erp="ART-2T",
                    designation="Fauteuil",
                    type_garantie_calcule=TypeGarantie.SOUS_GARANTIE,
                    type_garantie_retenu=TypeGarantie.SOUS_GARANTIE,
                )
            ],
        ),
        utilisateur="accueil",
    )
    assert rec.id_reclamation is not None
    assert rec.id_agent_affecte == ag_dom.id_agent
    assert rec.id_agent_atelier is None

    # Passage à BON_RETOUR_EMIS -> affectation automatique du technicien USINE
    rec = db.changer_statut(
        rec.id_reclamation,
        StatutDossier.BON_RETOUR_EMIS,
        "karim.dom",
        RoleUtilisateur.TECHNICIEN,
        rec.row_version,
    )
    assert rec.id_agent_affecte == ag_dom.id_agent
    assert rec.id_agent_atelier == ag_us.id_agent

    app = create_mobile_app(db=db, jwt_secret="secret-2-techs-1234567890-32bytes-minimum")
    client = TestClient(app)
    tok_dom = client.post("/api/auth/login", json={"login": "karim.dom", "password": "PassDom!1"}).json()["access_token"]
    tok_autre = client.post("/api/auth/login", json={"login": "autre.t", "password": "PassAutre!1"}).json()["access_token"]

    # Le technicien domicile affecté voit le dossier après BR- ; un autre technicien reste bloqué (403)
    assert client.get(f"/api/visites/{rec.id_reclamation}", headers={"Authorization": f"Bearer {tok_dom}"}).status_code == 200
    assert client.get(f"/api/visites/{rec.id_reclamation}", headers={"Authorization": f"Bearer {tok_autre}"}).status_code == 403


def test_droits_acces_granulaires_utilisateur(sav_db_path: Path) -> None:
    from starlette.testclient import TestClient

    from mobile_api import create_mobile_app
    from models import SAVUtilisateur
    from sav_security import utilisateur_a_permission

    db = SAVDatabase(sav_db_path)
    u = db.creer_utilisateur(
        SAVUtilisateur(
            login="nadia.acc",
            nom_complet="Nadia Accueil",
            role=RoleUtilisateur.ACCUEIL,
            permissions=["reclamation:create", "kpi:read"],
        ),
        "NadiaPass!1",
    )
    assert u.id_utilisateur is not None
    auth = db.authentifier_utilisateur("nadia.acc", "NadiaPass!1")
    assert auth is not None
    assert utilisateur_a_permission(auth, "reclamation:create") is True
    assert utilisateur_a_permission(auth, "kpi:read") is True
    assert utilisateur_a_permission(auth, "config:admin") is False
    assert utilisateur_a_permission(auth, "rdv:mobile_access") is False

    # Modification des droits : ajout de config:admin et retrait de kpi:read
    db.modifier_utilisateur(
        id_utilisateur=u.id_utilisateur,
        login="nadia.resp",
        nom_complet="Nadia Responsable",
        role=RoleUtilisateur.RESPONSABLE_SAV,
        permissions=["reclamation:create", "config:admin"],
    )
    auth2 = db.authentifier_utilisateur("nadia.resp", "NadiaPass!1")
    assert auth2 is not None
    assert utilisateur_a_permission(auth2, "config:admin") is True
    assert utilisateur_a_permission(auth2, "kpi:read") is False

    # Sans droit rdv:mobile_access, le login API mobile est refusé (401)
    app = create_mobile_app(db=db, jwt_secret="secret-droits-acces-1234567890123456")
    client = TestClient(app)
    assert client.post("/api/auth/login", json={"login": "nadia.resp", "password": "NadiaPass!1"}).status_code == 401


def test_modifier_agent_pieces_atelier_et_bon_enlevement_pdf(sav_db_path: Path, tmp_path: Path) -> None:
    import ui.dialog_pieces_photos
    from docs_generator import generer_bon_enlevement_pdf
    from models import SAVAgent, SAVPieceConsommee

    db = SAVDatabase(sav_db_path)
    ag = db.creer_agent(SAVAgent(nom_complet="Mourad", specialite="Bois", profil_technicien="DOMICILE"))
    assert ag.id_agent is not None
    db.modifier_agent(ag.id_agent, "Mourad Atelier", "Tapisserie", "USINE", actif=True)
    updated = [a for a in db.lister_agents(actifs_seulement=False) if a.id_agent == ag.id_agent][0]
    assert updated.nom_complet == "Mourad Atelier"
    assert updated.profil_technicien == "USINE"

    rec = db.creer_reclamation(
        SAVReclamation(
            numero_dossier="",
            source_origine=SourceOrigine.BC_ERP,
            mode_intervention=ModeIntervention.RETOUR_USINE,
            client=SAVClient(code_client_erp="CLI-BE", nom_raison_sociale="Client BE", telephone="22556677"),
            lignes=[
                SAVReclamationLigne(
                    type_ligne=TypeLigne.ARTICLE_ERP,
                    code_article_erp="ART-BE",
                    designation="Canapé",
                    type_garantie_calcule=TypeGarantie.SOUS_GARANTIE,
                    type_garantie_retenu=TypeGarantie.SOUS_GARANTIE,
                )
            ],
        ),
        utilisateur="accueil",
    )
    assert rec.id_reclamation is not None and rec.lignes[0].id_ligne is not None
    db.enregistrer_piece_consommee(
        SAVPieceConsommee(
            id_reclamation=rec.id_reclamation,
            id_ligne=rec.lignes[0].id_ligne,
            designation="Vérin coffre",
            quantite=Decimal("2"),
            cout_unitaire=Decimal("18.500"),
            id_agent=ag.id_agent,
        )
    )
    pcs = db.lister_pieces_consommees(id_reclamation=rec.id_reclamation)
    assert len(pcs) == 1 and pcs[0]["designation"] == "Vérin coffre"

    db.changer_statut(
        rec.id_reclamation, StatutDossier.ENLEVEMENT_PLANIFIE, "resp", RoleUtilisateur.RESPONSABLE_SAV, rec.row_version
    )
    doc_be = db.creer_document(
        SAVDocument(id_reclamation=rec.id_reclamation, type_document=TypeDocument.BON_ENLEVEMENT, numero_document=""),
        utilisateur="accueil",
    )
    pdf_be = generer_bon_enlevement_pdf(rec, doc_be, tmp_path / "be.pdf", nom_societe="MEUBLES CINQ ETOILES")
    assert pdf_be.exists() and pdf_be.stat().st_size > 1000
    assert hasattr(ui.dialog_pieces_photos, "DialogGaleriePhotos")
    assert hasattr(ui.dialog_pieces_photos, "DialogPiecesAtelier")


def test_durcissement_securite_api_exif_et_atomicite(sav_db_path: Path, tmp_media_dir: Path, tmp_path: Path) -> None:
    import io
    import jwt as pyjwt
    from PIL import Image
    from starlette.testclient import TestClient

    from mobile_api import MAX_PHOTO_BYTES, create_mobile_app
    from models import SAVAgent, SAVUtilisateur
    from sav_security import decode_access_token
    from stt_service import LocalSTTService

    secret = "super-secret-jwt-key-32-bytes-minimum!!"

    # 1. decode_access_token exige le claim exp
    no_exp_tok = pyjwt.encode({"sub": "x", "role": "TECHNICIEN"}, secret, algorithm="HS256")
    with pytest.raises(pyjwt.MissingRequiredClaimError):
        decode_access_token(no_exp_tok, secret_key=secret)

    db = SAVDatabase(sav_db_path)
    ag = db.creer_agent(SAVAgent(nom_complet="Lotfi Tech", profil_technicien="DOMICILE"))
    u = db.creer_utilisateur(
        SAVUtilisateur(login="lotfi", nom_complet="Lotfi Tech", role=RoleUtilisateur.TECHNICIEN, id_agent=ag.id_agent),
        "LotfiPass!1",
    )
    assert u.id_utilisateur is not None

    rec = db.creer_reclamation(
        SAVReclamation(
            numero_dossier="",
            source_origine=SourceOrigine.BC_ERP,
            mode_intervention=ModeIntervention.VISITE_DOMICILE,
            client=SAVClient(code_client_erp="CLI-SEC", nom_raison_sociale="Client Sec", telephone="22998877"),
            id_agent_affecte=ag.id_agent,
            lignes=[
                SAVReclamationLigne(
                    type_ligne=TypeLigne.ARTICLE_ERP,
                    code_article_erp="ART-SEC",
                    designation="Table",
                    type_garantie_calcule=TypeGarantie.SOUS_GARANTIE,
                    type_garantie_retenu=TypeGarantie.SOUS_GARANTIE,
                )
            ],
        ),
        utilisateur="accueil",
    )
    assert rec.id_reclamation is not None
    rec = db.changer_statut(
        rec.id_reclamation, StatutDossier.RDV_VISITE_PLANIFIE, "accueil", RoleUtilisateur.ACCUEIL, rec.row_version
    )

    stt_long = LocalSTTService(transcribe_backend=lambda p, l: ("trop long", "fr", 180.0))
    app = create_mobile_app(db=db, stt=stt_long, media_dir=tmp_media_dir, jwt_secret=secret)

    with TestClient(app) as client:
        # JSON invalide -> 400 propre
        r_bad_json = client.post("/api/auth/login", content=b"{bad", headers={"Content-Type": "application/json"})
        assert r_bad_json.status_code == 400

        tok = client.post("/api/auth/login", json={"login": "lotfi", "password": "LotfiPass!1"}).json()["access_token"]
        headers = {"Authorization": f"Bearer {tok}"}

        # 2. Photo portrait avec EXIF Orientation=6 (1200x800 brut -> redressée en 800x1200)
        im_orig = Image.new("RGB", (1200, 800), (20, 40, 80))
        exif = im_orig.getexif()
        exif[0x0112] = 6  # Rotate 90 CW / 270
        buf = io.BytesIO()
        im_orig.save(buf, format="JPEG", exif=exif.tobytes())
        r_ph = client.post(
            f"/api/visites/{rec.id_reclamation}/photos",
            headers=headers,
            files={"photo": ("portrait.jpg", buf.getvalue(), "image/jpeg")},
        )
        assert r_ph.status_code == 200
        saved = tmp_media_dir / "photos" / r_ph.json()["nom_fichier"]
        with Image.open(saved) as rotated:
            assert rotated.size == (800, 1200)

        # Photo > 10 Mo -> rejetée 400
        r_big = client.post(
            f"/api/visites/{rec.id_reclamation}/photos",
            headers=headers,
            files={"photo": ("big.jpg", b"0" * (MAX_PHOTO_BYTES + 1), "image/jpeg")},
        )
        assert r_big.status_code == 400

        # 3. Audio trop long (>120s) -> 400 SANS créer de pièce jointe orpheline
        assert rec.id_reclamation is not None
        before_pjs = len(db.get_reclamation(rec.id_reclamation).pieces_jointes)  # type: ignore[union-attr]
        r_aud = client.post(
            f"/api/visites/{rec.id_reclamation}/audio-cr",
            headers=headers,
            files={"audio": ("long.webm", b"FAKEWEBM", "audio/webm")},
        )
        assert r_aud.status_code == 400
        assert len(db.get_reclamation(rec.id_reclamation).pieces_jointes) == before_pjs  # type: ignore[union-attr]
        assert list((tmp_media_dir / "audio").glob("*")) == []

        # 4. Atomicité compte-rendu : conflit row_version n'enregistre ni statut ni CR
        r_cr_fail = client.post(
            f"/api/visites/{rec.id_reclamation}/compte-rendu",
            headers=headers,
            json={"row_version": 999, "constats_rapides": ["Réglage effectué sur place"], "statut_cible": "CLOTURE_LIVRE"},
        )
        assert r_cr_fail.status_code == 409
        rec_after = db.get_reclamation(rec.id_reclamation)
        assert rec_after is not None and rec_after.statut_global == StatutDossier.RDV_VISITE_PLANIFIE
        assert rec_after.rendez_vous == []

        # 5. Brute-force derrière proxy Tailscale : IP/user distincts ne se bloquent pas mutuellement
        for _ in range(5):
            client.post(
                "/api/auth/login",
                json={"login": "lotfi", "password": "bad"},
                headers={"Tailscale-User-Login": "attaquant@tailnet"},
            )
        r_blocked = client.post(
            "/api/auth/login",
            json={"login": "lotfi", "password": "bad"},
            headers={"Tailscale-User-Login": "attaquant@tailnet"},
        )
        assert r_blocked.status_code == 429
        r_real_user = client.post(
            "/api/auth/login",
            json={"login": "lotfi", "password": "LotfiPass!1"},
            headers={"Tailscale-User-Login": "lotfi@tailnet"},
        )
        assert r_real_user.status_code == 200

        # 6. Désactivation du compte en base -> jeton déjà émis révoqué immédiatement
        db.set_utilisateur_actif(u.id_utilisateur, False)
        assert client.get("/api/visites/mes-visites", headers=headers).status_code == 401

    stt_long.shutdown()

    # 7. Backup externe configurable
    ext_dir = tmp_path / "external_usb" / "backups"
    db.set_backup_dir(str(ext_dir))
    assert db.get_backup_dir() == str(ext_dir)
    bkp = db.sauvegarder_base_sqlite()
    assert bkp.parent == ext_dir and bkp.exists()


def test_wizard_reclamation_comportement_atomicite_exif_et_doublon_externe(
    sav_db_path: Path, tmp_path: Path
) -> None:
    import io
    from PIL import Image
    from PySide6.QtWidgets import QApplication

    from models import ERPBonCommandeDTO, ERPClientDTO, ERPLigneBCDTO
    from ui.wizard_reclamation import WizardReclamationDialog

    app = QApplication.instance() or QApplication([])
    assert app is not None

    db = SAVDatabase(sav_db_path)

    # 1. Création atomique : panne simulée du générateur PDF -> rollback complet en base (0 dossier, 0 BR)
    rec_err = SAVReclamation(
        numero_dossier="",
        source_origine=SourceOrigine.EXTERNE,
        mode_intervention=ModeIntervention.RETOUR_USINE,
        client=SAVClient(est_externe=True, nom_raison_sociale="Client Rollback", telephone="22112233"),
        lignes=[
            SAVReclamationLigne(
                type_ligne=TypeLigne.ARTICLE_EXTERNE,
                designation="Canapé Rollback",
                type_garantie_calcule=TypeGarantie.EXTERNE_PAYANT,
                type_garantie_retenu=TypeGarantie.EXTERNE_PAYANT,
            )
        ],
    )

    def _boom_pdf(_r, _d, _p) -> None:
        raise RuntimeError("Erreur simulée génération PDF BR-")

    with pytest.raises(RuntimeError, match="Erreur simulée"):
        db.creer_reclamation_complete(
            rec_err,
            utilisateur="accueil",
            role=RoleUtilisateur.ACCUEIL,
            auto_transition=True,
            generer_pdf_fn=_boom_pdf,
        )
    assert db.lister_reclamations() == []

    # 2. Photo corrompue -> rejetée avant écriture en base
    bad_img = tmp_path / "corrupt.jpg"
    bad_img.write_bytes(b"NOT_AN_IMAGE")
    with pytest.raises(ValueError, match="Photo invalide"):
        db.creer_reclamation_complete(
            SAVReclamation(
                numero_dossier="",
                source_origine=SourceOrigine.EXTERNE,
                mode_intervention=ModeIntervention.RETOUR_USINE,
                client=SAVClient(est_externe=True, nom_raison_sociale="Client Img", telephone="22112244"),
                lignes=[
                    SAVReclamationLigne(
                        type_ligne=TypeLigne.ARTICLE_EXTERNE,
                        designation="Chaise",
                        type_garantie_calcule=TypeGarantie.EXTERNE_PAYANT,
                        type_garantie_retenu=TypeGarantie.EXTERNE_PAYANT,
                    )
                ],
            ),
            utilisateur="accueil",
            role=RoleUtilisateur.ACCUEIL,
            photos_sources=[bad_img],
        )
    assert db.lister_reclamations() == []

    # 3. Photo EXIF portrait (200x100 avec tag 6 -> 100x200) + création atomique réussie + doublon hors ERP RG-17
    exif_img = tmp_path / "portrait.jpg"
    im = Image.new("RGB", (200, 100), (10, 20, 30))
    ex = im.getexif()
    ex[0x0112] = 6
    buf = io.BytesIO()
    im.save(buf, format="JPEG", exif=ex.tobytes())
    exif_img.write_bytes(buf.getvalue())

    created, _ = db.creer_reclamation_complete(
        SAVReclamation(
            numero_dossier="",
            source_origine=SourceOrigine.EXTERNE,
            mode_intervention=ModeIntervention.RETOUR_USINE,
            client=SAVClient(est_externe=True, nom_raison_sociale="Sonia Externe", telephone="55443322"),
            lignes=[
                SAVReclamationLigne(
                    type_ligne=TypeLigne.ARTICLE_EXTERNE,
                    designation="Table Basse",
                    type_garantie_calcule=TypeGarantie.EXTERNE_PAYANT,
                    type_garantie_retenu=TypeGarantie.EXTERNE_PAYANT,
                )
            ],
        ),
        utilisateur="accueil",
        role=RoleUtilisateur.ACCUEIL,
        photos_sources=[exif_img],
    )
    assert len(created.pieces_jointes) == 1
    with Image.open(created.pieces_jointes[0].chemin_fichier) as saved_im:
        assert saved_im.size == (100, 200)

    # Doublon hors ERP détecté par nom + téléphone
    assert db.verifier_doublon_ouvert(
        designation="Table Basse", nom_client="Sonia Externe", telephone="55 44 33 22"
    ) == [created.numero_dossier]

    # 4. Comportement WizardReclamationDialog (RBAC dérogation + reset client/BC + visite domicile sans agent)
    wiz_acc = WizardReclamationDialog(db, erp=None, utilisateur="accueil1", role=RoleUtilisateur.ACCUEIL)
    assert wiz_acc._has_derogation_perm() is False
    assert wiz_acc.cmb_garantie_choix.findData(TypeGarantie.SOUS_GARANTIE) == -1

    # Sélection client C001 + BC1, puis modification manuelle du nom -> reset ERP & BC
    cli1 = ERPClientDTO(code_client="C001", nom_raison_sociale="Client Un", telephone="71000001")
    bc1 = ERPBonCommandeDTO(numero_bc="BC-001", date_bc=None, code_client="C001", nom_client="Client Un")
    wiz_acc._fill_client_fields(cli1)
    wiz_acc._selected_bc = bc1
    wiz_acc._on_client_nom_edited("PERSONNE DIFFERENTE")
    assert wiz_acc._selected_erp_client is None
    assert wiz_acc._selected_bc is None

    # Sélection autre client C777 après BC de C001 -> purge BC1
    wiz_acc._selected_bc = bc1
    wiz_acc._lignes_bc_cache = [
        ERPLigneBCDTO(numero_bc="BC-001", code_article="ART1", designation="Meuble", quantite=Decimal("6"))
    ]
    cli2 = ERPClientDTO(code_client="C777", nom_raison_sociale="Client Sept", telephone="71000777")
    wiz_acc._fill_client_fields(cli2)
    assert wiz_acc._selected_bc is None
    assert wiz_acc._lignes_bc_cache == []
    wiz_acc.close()


def test_securisation_creation_documents_avant_le_temps(sav_db_path: Path) -> None:
    """Aucun document (BE, BR, Devis, BL) ne peut être créé avant l'étape correspondante ni en doublon actif."""
    from PySide6.QtWidgets import QApplication

    from sav_database import WorkflowError
    from ui.dialog_devis import DialogDevisReglements

    app = QApplication.instance() or QApplication([])
    assert app is not None

    db = SAVDatabase(sav_db_path)

    # 1. Dossier payant au statut OUVERT : aucun document émissible avant le temps
    rec = db.creer_reclamation(
        SAVReclamation(
            numero_dossier="",
            source_origine=SourceOrigine.EXTERNE,
            mode_intervention=ModeIntervention.RETOUR_USINE,
            client=SAVClient(est_externe=True, nom_raison_sociale="Client Doc Garde", telephone="22000111"),
            lignes=[
                SAVReclamationLigne(
                    type_ligne=TypeLigne.ARTICLE_EXTERNE,
                    designation="Buffet",
                    type_garantie_calcule=TypeGarantie.EXTERNE_PAYANT,
                    type_garantie_retenu=TypeGarantie.EXTERNE_PAYANT,
                )
            ],
        ),
        utilisateur="accueil",
    )
    assert rec.id_reclamation is not None
    id_rec = rec.id_reclamation

    for doc_type in (
        TypeDocument.BON_ENLEVEMENT,
        TypeDocument.BON_RETOUR,
        TypeDocument.DEVIS_SAV,
        TypeDocument.BL_REPARATION,
    ):
        ok, _ = db.peut_creer_document(id_rec, doc_type)
        assert ok is False
        lignes_doc = (
            [
                SAVLigneChiffrage(
                    type_prestation=TypePrestation.MAIN_OEUVRE,
                    designation_prestation="Test",
                    quantite=Decimal("1.000"),
                    prix_unitaire_ht=Decimal("50.000"),
                )
            ]
            if doc_type == TypeDocument.DEVIS_SAV
            else []
        )
        with pytest.raises(WorkflowError, match="non émissible"):
            db.creer_document(
                SAVDocument(id_reclamation=id_rec, type_document=doc_type, numero_document="", lignes=lignes_doc),
                utilisateur="accueil",
            )

    # UI DialogDevisReglements : bouton d'émission désactivé avant le diagnostic
    dlg_early = DialogDevisReglements(db, rec, "accueil")
    assert dlg_early.btn_emit.isEnabled() is False
    dlg_early.close()

    # 2. Passage à BON_RETOUR_EMIS -> BR autorisé une seule fois, BL & Devis toujours bloqués
    rec = db.changer_statut(
        id_rec, StatutDossier.BON_RETOUR_EMIS, "accueil", RoleUtilisateur.ACCUEIL, rec.row_version
    )
    br1 = db.creer_document(
        SAVDocument(id_reclamation=id_rec, type_document=TypeDocument.BON_RETOUR, numero_document=""),
        utilisateur="accueil",
    )
    assert br1.numero_document.startswith("BR-")
    with pytest.raises(WorkflowError, match="actif existe déjà"):
        db.creer_document(
            SAVDocument(id_reclamation=id_rec, type_document=TypeDocument.BON_RETOUR, numero_document=""),
            utilisateur="accueil",
        )
    with pytest.raises(WorkflowError, match="non émissible"):
        db.creer_document(
            SAVDocument(id_reclamation=id_rec, type_document=TypeDocument.BL_REPARATION, numero_document=""),
            utilisateur="accueil",
        )

    # 3. Passage à EN_DIAGNOSTIC -> Devis autorisé, puis révision autorisée, mais BL toujours bloqué
    for nxt in (StatutDossier.RECU_USINE, StatutDossier.EN_DIAGNOSTIC):
        rec = db.changer_statut(id_rec, nxt, "resp", RoleUtilisateur.RESPONSABLE_SAV, rec.row_version)
    devis_v1 = db.creer_document(
        SAVDocument(
            id_reclamation=id_rec,
            type_document=TypeDocument.DEVIS_SAV,
            numero_document="",
            lignes=[
                SAVLigneChiffrage(
                    type_prestation=TypePrestation.MAIN_OEUVRE,
                    designation_prestation="Réparation",
                    quantite=Decimal("1.000"),
                    prix_unitaire_ht=Decimal("100.000"),
                )
            ],
        ),
        utilisateur="resp",
    )
    assert devis_v1.id_document is not None

    # 4. Passage à CLOTURE_LIVRE -> BL autorisé une seule fois, Devis et révision de devis bloqués après clôture
    for nxt in (
        StatutDossier.EN_REPARATION,
        StatutDossier.REPARE,
        StatutDossier.RDV_LIVRAISON_PLANIFIE,
        StatutDossier.CLOTURE_LIVRE,
    ):
        rec = db.changer_statut(
            id_rec,
            nxt,
            "resp",
            RoleUtilisateur.RESPONSABLE_SAV,
            rec.row_version,
            derogation_remise=(nxt == StatutDossier.CLOTURE_LIVRE),
        )
    with pytest.raises(WorkflowError, match="non émissible"):
        db.creer_nouvelle_version_devis(
            devis_v1.id_document,
            nouvelles_lignes=[
                SAVLigneChiffrage(
                    type_prestation=TypePrestation.MAIN_OEUVRE,
                    designation_prestation="Révision tardive",
                    quantite=Decimal("1.000"),
                    prix_unitaire_ht=Decimal("120.000"),
                )
            ],
            utilisateur="resp",
        )

    bl = db.creer_document(
        SAVDocument(id_reclamation=id_rec, type_document=TypeDocument.BL_REPARATION, numero_document=""),
        utilisateur="resp",
    )
    assert bl.numero_document.startswith("BL-SAV-")
    with pytest.raises(WorkflowError, match="actif existe déjà"):
        db.creer_document(
            SAVDocument(id_reclamation=id_rec, type_document=TypeDocument.BL_REPARATION, numero_document=""),
            utilisateur="resp",
        )

    # 5. Dossier sous garantie (aucune ligne payante) : Devis refusé même en EN_DIAGNOSTIC
    rec_gar = db.creer_reclamation(
        SAVReclamation(
            numero_dossier="",
            source_origine=SourceOrigine.CLIENT_ERP,
            mode_intervention=ModeIntervention.RETOUR_USINE,
            client=SAVClient(est_externe=False, code_client_erp="C-GAR", nom_raison_sociale="Client Gar"),
            lignes=[
                SAVReclamationLigne(
                    type_ligne=TypeLigne.ARTICLE_ERP,
                    code_article_erp="ART-GAR",
                    designation="Fauteuil Garanti",
                    type_garantie_calcule=TypeGarantie.SOUS_GARANTIE,
                    type_garantie_retenu=TypeGarantie.SOUS_GARANTIE,
                )
            ],
        ),
        utilisateur="accueil",
    )
    assert rec_gar.id_reclamation is not None
    id_rec_gar = rec_gar.id_reclamation
    for nxt in (StatutDossier.BON_RETOUR_EMIS, StatutDossier.RECU_USINE, StatutDossier.EN_DIAGNOSTIC):
        rec_gar = db.changer_statut(id_rec_gar, nxt, "resp", RoleUtilisateur.RESPONSABLE_SAV, rec_gar.row_version)
    with pytest.raises(WorkflowError, match="Aucune ligne payante"):
        db.creer_document(
            SAVDocument(
                id_reclamation=id_rec_gar,
                type_document=TypeDocument.DEVIS_SAV,
                numero_document="",
                lignes=[
                    SAVLigneChiffrage(
                        type_prestation=TypePrestation.MAIN_OEUVRE,
                        designation_prestation="Devis interdit",
                        quantite=Decimal("1.000"),
                        prix_unitaire_ht=Decimal("50.000"),
                    )
                ],
            ),
            utilisateur="resp",
        )


def test_rbac_derogation_remise_caisse_et_permissions_personnalisees(sav_db_path: Path) -> None:
    """Vérifie le contrôle base sur derogation_remise, les droits personnalisés et l'accès CAISSE."""
    from sav_database import WorkflowError
    from sav_security import utilisateur_a_permission

    db = SAVDatabase(sav_db_path)

    # 1. Dossier payant avec devis non soldé arrivé à RDV_LIVRAISON_PLANIFIE
    rec = db.creer_reclamation(
        SAVReclamation(
            numero_dossier="",
            source_origine=SourceOrigine.EXTERNE,
            mode_intervention=ModeIntervention.RETOUR_USINE,
            client=SAVClient(est_externe=True, nom_raison_sociale="Client RBAC", telephone="22110099"),
            lignes=[
                SAVReclamationLigne(
                    type_ligne=TypeLigne.ARTICLE_EXTERNE,
                    designation="Table",
                    type_garantie_calcule=TypeGarantie.EXTERNE_PAYANT,
                    type_garantie_retenu=TypeGarantie.EXTERNE_PAYANT,
                )
            ],
        ),
        utilisateur="accueil",
    )
    assert rec.id_reclamation is not None
    id_rec = rec.id_reclamation
    for nxt in (StatutDossier.BON_RETOUR_EMIS, StatutDossier.RECU_USINE, StatutDossier.EN_DIAGNOSTIC):
        rec = db.changer_statut(id_rec, nxt, "resp", RoleUtilisateur.RESPONSABLE_SAV, rec.row_version)
    db.creer_document(
        SAVDocument(
            id_reclamation=id_rec,
            type_document=TypeDocument.DEVIS_SAV,
            numero_document="",
            lignes=[
                SAVLigneChiffrage(
                    type_prestation=TypePrestation.MAIN_OEUVRE,
                    designation_prestation="Réparation",
                    quantite=Decimal("1.000"),
                    prix_unitaire_ht=Decimal("100.000"),
                )
            ],
        ),
        utilisateur="resp",
    )
    for nxt in (StatutDossier.EN_REPARATION, StatutDossier.REPARE, StatutDossier.RDV_LIVRAISON_PLANIFIE):
        rec = db.changer_statut(id_rec, nxt, "resp", RoleUtilisateur.RESPONSABLE_SAV, rec.row_version)

    # Un rôle ACCUEIL ne peut pas forcer derogation_remise=True côté base (RG-30)
    with pytest.raises(WorkflowError, match="Dérogation de remise réservée"):
        db.changer_statut(
            id_rec,
            StatutDossier.CLOTURE_LIVRE,
            "accueil",
            RoleUtilisateur.ACCUEIL,
            rec.row_version,
            derogation_remise=True,
        )

    # Un RESPONSABLE_SAV peut accorder derogation_remise=True
    rec = db.changer_statut(
        id_rec,
        StatutDossier.CLOTURE_LIVRE,
        "resp",
        RoleUtilisateur.RESPONSABLE_SAV,
        rec.row_version,
        derogation_remise=True,
    )
    assert rec.statut_global == StatutDossier.CLOTURE_LIVRE

    # 2. Permission personnalisée reclamation:annuler sur un compte ACCUEIL -> autorise réouverture RG-24
    db.creer_utilisateur(
        SAVUtilisateur(
            login="accueil_super",
            nom_complet="Accueil Super",
            role=RoleUtilisateur.ACCUEIL,
            permissions=["reclamation:create", "reclamation:annuler"],
        ),
        "Pass1234!",
    )
    rec = db.changer_statut(
        id_rec,
        StatutDossier.OUVERT,
        "accueil_super",
        RoleUtilisateur.ACCUEIL,
        rec.row_version,
        motif="Défaut persistant",
    )
    assert rec.statut_global == StatutDossier.OUVERT

    # 3. Compte CAISSE : dispose de document:bl_reparation et export:comptable
    u_caisse = SAVUtilisateur(login="caisse1", nom_complet="Caisse", role=RoleUtilisateur.CAISSE)
    assert utilisateur_a_permission(u_caisse, "document:bl_reparation") is True
    assert utilisateur_a_permission(u_caisse, "export:comptable") is True


def test_prise_en_charge_initiale_remarques_client_et_techniciens_domicile_usine(
    sav_db_path: Path, tmp_path: Path
) -> None:
    """
    1. Sans réception article (VISITE_DOMICILE) : remarques client actives & imprimées sur la Fiche Visite,
       technicien domicile actif/obligatoire, technicien usine grisé.
    2. Article reçu (RETOUR_USINE) : technicien usine actif/obligatoire, technicien domicile grisé.
    """
    from PySide6.QtWidgets import QApplication

    from docs_generator import generer_fiche_visite_pdf
    from ui.dialog_saisie_rapide import DialogSaisieRapide
    from ui.wizard_reclamation import WizardReclamationDialog

    app = QApplication.instance() or QApplication([])
    assert app is not None

    db = SAVDatabase(sav_db_path)
    ag_dom = db.creer_agent(SAVAgent(nom_complet="Karim Domicile", profil_technicien="DOMICILE"))
    ag_us = db.creer_agent(SAVAgent(nom_complet="Mourad Usine", profil_technicien="USINE"))
    assert ag_dom.id_agent is not None and ag_us.id_agent is not None

    # 1. Persistance remarques_client en base + génération Fiche Visite PDF
    rec = db.creer_reclamation(
        SAVReclamation(
            numero_dossier="",
            source_origine=SourceOrigine.EXTERNE,
            mode_intervention=ModeIntervention.VISITE_DOMICILE,
            client=SAVClient(est_externe=True, nom_raison_sociale="Client Remarque", telephone="22334455", adresse="Tunis"),
            adresse_intervention="Tunis",
            remarques_client="Le client signale un bruit anormal sur la charnière droite depuis 3 jours.",
            id_agent_affecte=ag_dom.id_agent,
            lignes=[
                SAVReclamationLigne(
                    type_ligne=TypeLigne.ARTICLE_EXTERNE,
                    designation="Armoire 3 portes",
                    type_garantie_calcule=TypeGarantie.EXTERNE_PAYANT,
                    type_garantie_retenu=TypeGarantie.EXTERNE_PAYANT,
                )
            ],
        ),
        utilisateur="accueil",
    )
    assert rec.id_reclamation is not None
    loaded = db.get_reclamation(rec.id_reclamation)
    assert loaded is not None
    assert "charnière droite" in loaded.remarques_client

    pdf_vis = tmp_path / "fiche_visite_remarques.pdf"
    generer_fiche_visite_pdf(loaded, pdf_vis, nom_technicien="Karim Domicile")
    assert pdf_vis.exists() and pdf_vis.stat().st_size > 500

    # 2. WizardReclamationDialog : bascule Article reçu (RETOUR_USINE) <-> Sans réception (VISITE_DOMICILE)
    wiz = WizardReclamationDialog(db, erp=None, utilisateur="accueil", role=RoleUtilisateur.ACCUEIL)
    idx_ret = wiz.cmb_mode.findData(ModeIntervention.RETOUR_USINE)
    idx_vis = wiz.cmb_mode.findData(ModeIntervention.VISITE_DOMICILE)

    wiz.cmb_mode.setCurrentIndex(idx_ret)
    wiz._sync_action_panel()
    assert wiz.cmb_agent.isEnabled() is False
    assert wiz.cmb_agent.currentData() is None
    assert wiz.cmb_agent_atelier.isEnabled() is True
    assert wiz.txt_remarques_client.isEnabled() is False
    assert wiz.grp_panne.isHidden() is False

    wiz.cmb_mode.setCurrentIndex(idx_vis)
    wiz._sync_action_panel()
    assert wiz.cmb_agent.isEnabled() is True
    assert wiz.cmb_agent_atelier.isEnabled() is False
    assert wiz.cmb_agent_atelier.currentData() is None
    assert wiz.txt_remarques_client.isEnabled() is True
    assert wiz.grp_panne.isHidden() is True
    wiz.close()

    # 3. DialogSaisieRapide : même comportement
    dlg = DialogSaisieRapide(db, erp=None, utilisateur="accueil", role=RoleUtilisateur.ACCUEIL)
    dlg.cmb_mode.setCurrentIndex(dlg.cmb_mode.findData(ModeIntervention.RETOUR_USINE))
    dlg._sync_action_panel()
    assert dlg.cmb_agent.isEnabled() is False
    assert dlg.cmb_agent_atelier.isEnabled() is True
    assert dlg.txt_remarques_client.isEnabled() is False
    assert dlg.grp_panne.isHidden() is False

    dlg.cmb_mode.setCurrentIndex(dlg.cmb_mode.findData(ModeIntervention.VISITE_DOMICILE))
    dlg._sync_action_panel()
    assert dlg.cmb_agent.isEnabled() is True
    assert dlg.cmb_agent_atelier.isEnabled() is False
    assert dlg.txt_remarques_client.isEnabled() is True
    assert dlg.grp_panne.isHidden() is True
    dlg.close()


def test_prise_en_charge_initiale_sans_planification_date_predictive_et_pc_sav(
    sav_db_path: Path, tmp_path: Path
) -> None:
    """
    État PRISE_EN_CHARGE : accepte l'absence de technicien domicile et de camion,
    enregistre date_visite_predictive, émet le document intermédiaire PC-SAV- avant la Fiche Visite,
    puis autorise la transition vers RDV_VISITE_PLANIFIE.
    """
    from PySide6.QtWidgets import QApplication

    from docs_generator import generer_fiche_prise_en_charge_pdf
    from ui.dialog_saisie_rapide import DialogSaisieRapide
    from ui.wizard_reclamation import WizardReclamationDialog

    app = QApplication.instance() or QApplication([])
    assert app is not None

    db = SAVDatabase(sav_db_path)
    dt_pred = date.today() + timedelta(days=3)

    res = db.creer_reclamation_parcours_atomique(
        reclamation=SAVReclamation(
            numero_dossier="",
            source_origine=SourceOrigine.EXTERNE,
            mode_intervention=ModeIntervention.VISITE_DOMICILE,
            client=SAVClient(est_externe=True, nom_raison_sociale="Client Sans Planif", telephone="22998877", adresse="Sfax"),
            adresse_intervention="Sfax",
            remarques_client="Client demande passage en fin de semaine.",
            date_visite_predictive=dt_pred,
            id_agent_affecte=None,
            id_agent_atelier=None,
            lignes=[
                SAVReclamationLigne(
                    type_ligne=TypeLigne.ARTICLE_EXTERNE,
                    designation="Canapé Angle",
                    type_garantie_calcule=TypeGarantie.EXTERNE_PAYANT,
                    type_garantie_retenu=TypeGarantie.EXTERNE_PAYANT,
                )
            ],
        ),
        utilisateur="accueil",
        role=RoleUtilisateur.ACCUEIL,
        parcours="PRISE_EN_CHARGE",
        media_dir=tmp_path / "media",
        emettre_document=True,
        generer_pdf_pc_fn=lambda r, d, p: generer_fiche_prise_en_charge_pdf(r, d, p),
    )

    rec = res["rec"]
    assert rec is not None and rec.id_reclamation is not None
    assert rec.statut_global == StatutDossier.PRISE_EN_CHARGE
    assert rec.id_agent_affecte is None
    assert rec.date_visite_predictive == dt_pred
    assert rec.rendez_vous == []
    assert res["pdf_pc"] is not None and Path(res["pdf_pc"]).exists()
    assert any(
        d.type_document == TypeDocument.FICHE_PRISE_EN_CHARGE and d.numero_document.startswith("PC-SAV-")
        for d in rec.documents
    )

    # WizardTransitionStatut en PRISE_EN_CHARGE : PC-SAV- actif, Fiche Visite bloquée avant RDV_VISITE_PLANIFIE
    from ui.wizard_transition import WizardTransitionStatut

    wiz_tr_pc = WizardTransitionStatut(db, rec, "accueil", RoleUtilisateur.ACCUEIL)
    assert wiz_tr_pc.btn_pc_pdf.isEnabled() is True
    assert wiz_tr_pc.btn_vis_pdf.isEnabled() is False
    wiz_tr_pc.close()

    # Transition PRISE_EN_CHARGE -> RDV_VISITE_PLANIFIE refusée sans technicien, puis autorisée avec technicien
    from sav_database import WorkflowError

    with pytest.raises(WorkflowError, match="technicien visite à domicile"):
        db.changer_statut(
            rec.id_reclamation,
            StatutDossier.RDV_VISITE_PLANIFIE,
            "accueil",
            RoleUtilisateur.ACCUEIL,
            rec.row_version,
        )
    ag_dom = db.creer_agent(SAVAgent(nom_complet="Sami Domicile", profil_technicien="DOMICILE"))
    assert ag_dom.id_agent is not None
    rec2 = db.changer_statut(
        rec.id_reclamation,
        StatutDossier.RDV_VISITE_PLANIFIE,
        "accueil",
        RoleUtilisateur.ACCUEIL,
        rec.row_version,
        id_agent_affecte=ag_dom.id_agent,
    )
    assert rec2.statut_global == StatutDossier.RDV_VISITE_PLANIFIE
    assert rec2.id_agent_affecte == ag_dom.id_agent

    # Une fois en RDV_VISITE_PLANIFIE : Fiche Visite débloquée dans WizardTransitionStatut
    wiz_tr_vis = WizardTransitionStatut(db, rec2, "accueil", RoleUtilisateur.ACCUEIL)
    assert wiz_tr_vis.btn_vis_pdf.isEnabled() is True
    wiz_tr_vis.close()

    # UI WizardReclamationDialog & DialogSaisieRapide :
    # - chk_sans_planification supprimé
    # - Mode par défaut : PRISE_EN_CHARGE_RETOUR (apporter l'article → BR-)
    # - En VISITE_DOMICILE : transition auto activée -> NOUVELLE_VISITE, désactivée -> PRISE_EN_CHARGE + date prédictive + PC-SAV-
    wiz = WizardReclamationDialog(db, erp=None, utilisateur="accueil", role=RoleUtilisateur.ACCUEIL)
    assert not hasattr(wiz, "chk_sans_planification")
    assert wiz.cmb_mode.currentData() == "PRISE_EN_CHARGE_RETOUR"
    assert wiz._resolve_workflow_kind() == "RETOUR_BR"
    wiz.cmb_mode.setCurrentIndex(wiz.cmb_mode.findData(ModeIntervention.VISITE_DOMICILE))
    wiz._sync_action_panel()
    assert wiz.cmb_mode.currentData() == ModeIntervention.VISITE_DOMICILE
    assert wiz.cmb_agent.currentData() is None
    assert wiz.chk_auto_transition.isChecked() is True
    assert wiz._resolve_workflow_kind() == "NOUVELLE_VISITE"
    assert wiz.w_transport.isHidden() is True
    assert wiz.grp_panne.isHidden() is True
    assert wiz.w_date_predictive.isHidden() is True
    wiz.chk_auto_transition.setChecked(False)
    wiz._sync_action_panel()
    assert wiz._resolve_workflow_kind() == "PRISE_EN_CHARGE"
    assert wiz.w_date_predictive.isHidden() is False
    assert wiz.w_rdv_slot.isHidden() is True
    wiz.close()

    dlg = DialogSaisieRapide(db, erp=None, utilisateur="accueil", role=RoleUtilisateur.ACCUEIL)
    assert not hasattr(dlg, "chk_sans_planification")
    assert dlg.cmb_mode.currentData() == "PRISE_EN_CHARGE_RETOUR"
    assert dlg._resolve_workflow_kind() == "RETOUR_BR"
    dlg.cmb_mode.setCurrentIndex(dlg.cmb_mode.findData(ModeIntervention.VISITE_DOMICILE))
    dlg._sync_action_panel()
    assert dlg.cmb_mode.currentData() == ModeIntervention.VISITE_DOMICILE
    assert dlg.cmb_agent.currentData() is None
    assert dlg._resolve_workflow_kind() == "PRISE_EN_CHARGE"
    assert dlg.w_transport.isHidden() is True
    assert dlg.grp_panne.isHidden() is True
    dlg.close()


def test_notifications_serveur_windows_deduplication_et_lifespan(sav_db_path: Path, tmp_path: Path) -> None:
    """Vérifie que le serveur mobile déclenche des notifications système Windows sans l'app Desktop."""
    import time as _time
    from datetime import datetime as _datetime
    from starlette.testclient import TestClient

    from mobile_api import create_mobile_app
    from windows_notifications import ServerAlertNotifier

    db = SAVDatabase(sav_db_path)
    # Créer un dossier en retard de réception BR (BR_NON_EFFECTUE)
    rec = db.creer_reclamation(
        SAVReclamation(
            numero_dossier="",
            source_origine=SourceOrigine.EXTERNE,
            mode_intervention=ModeIntervention.RETOUR_USINE,
            client=SAVClient(est_externe=True, nom_raison_sociale="Client Notif", telephone="22556677"),
            lignes=[
                SAVReclamationLigne(
                    type_ligne=TypeLigne.ARTICLE_EXTERNE,
                    designation="Meuble TV",
                    type_garantie_calcule=TypeGarantie.EXTERNE_PAYANT,
                    type_garantie_retenu=TypeGarantie.EXTERNE_PAYANT,
                )
            ],
        ),
        utilisateur="accueil",
    )
    assert rec.id_reclamation is not None
    rec = db.changer_statut(
        rec.id_reclamation, StatutDossier.BON_RETOUR_EMIS, "accueil", RoleUtilisateur.ACCUEIL, rec.row_version
    )
    assert rec.id_reclamation is not None
    db.creer_document(
        SAVDocument(
            id_reclamation=rec.id_reclamation,
            type_document=TypeDocument.BON_RETOUR,
            numero_document="",
            date_retour_previsionnelle=date.today() - timedelta(days=5),
        ),
        utilisateur="accueil",
    )
    # Antidater l'historique BON_RETOUR_EMIS de 10 jours pour déclencher BR_NON_EFFECTUE
    old_dt = (_datetime.now() - timedelta(days=10)).strftime("%Y-%m-%d %H:%M:%S")
    with db._connection() as conn:
        conn.execute(
            "UPDATE sav_historique_statuts SET date_changement = ? WHERE id_reclamation = ?",
            (old_dt, rec.id_reclamation),
        )
        conn.execute(
            "UPDATE sav_reclamations SET date_creation = ?, date_modification = ? WHERE id_reclamation = ?",
            (old_dt, old_dt, rec.id_reclamation),
        )

    sent: list[tuple[str, str, bool]] = []
    fake_now = [1000.0]

    def fake_notify(title: str, msg: str, *, is_critical: bool = False) -> bool:
        sent.append((title, msg, is_critical))
        return True

    notifier = ServerAlertNotifier(db, notify_fn=fake_notify, cooldown_minutes=60, clock_fn=lambda: fake_now[0])
    assert notifier.check_once() >= 1
    assert len(sent) == 1
    assert rec.numero_dossier in sent[0][1]

    # Déduplication immédiate : 0 nouvelle notification
    assert notifier.check_once() == 0
    assert len(sent) == 1

    # Après expiration du cooldown (61 min) -> rappel notifié
    fake_now[0] += 61 * 60
    assert notifier.check_once() >= 1
    assert len(sent) == 2

    # Intégration lifespan Starlette côté serveur (sans app Desktop)
    sent_srv: list[tuple[str, str, bool]] = []
    srv_app = create_mobile_app(
        db=db,
        media_dir=tmp_path / "media",
        enable_windows_notifications=True,
        notify_fn=lambda t, m, is_critical=False: (sent_srv.append((t, m, is_critical)) or True),
        notif_interval_sec=0.2,
    )
    with TestClient(srv_app) as client:
        assert client.get("/api/health").status_code == 200
        deadline = _time.monotonic() + 2.0
        while not sent_srv and _time.monotonic() < deadline:
            _time.sleep(0.05)
    assert len(sent_srv) >= 1
    assert rec.numero_dossier in sent_srv[0][1]


def test_support_arabe_i18n_pdf_notifications_et_pwa(sav_db_path: Path, tmp_path: Path) -> None:
    """Vérifie le support arabe (FR/AR + RTL) : i18n, BDD, notifications serveur, PDF et PWA."""
    from datetime import datetime as _datetime

    from docs_generator import (
        generer_bon_retour_pdf,
        generer_fiche_prise_en_charge_pdf,
        generer_fiche_visite_pdf,
    )
    from i18n import get_langue, is_rtl, set_langue, tr, tr_constat, tr_statut, tr_type_alerte
    from windows_notifications import ServerAlertNotifier

    db = SAVDatabase(sav_db_path)
    assert db.get_langue_interface() == "fr"
    assert db.set_langue_interface("ar") == "ar"
    assert db.get_langue_interface() == "ar"

    try:
        set_langue("ar")
        assert get_langue() == "ar"
        assert is_rtl() is True
        assert tr("tab.dossiers") == "ملفات الصيانة"
        assert tr_statut("PRISE_EN_CHARGE") == "تكفل أولي (في انتظار الجدولة)"
        assert tr_constat("Réglage effectué sur place") == "تم التعديل في عين المكان"
        assert tr_type_alerte("BR_NON_EFFECTUE") == "تأخر استلام وصل الإرجاع"

        # PDF arabe (PC-SAV-, Fiche Visite, BR-)
        rec = db.creer_reclamation(
            SAVReclamation(
                numero_dossier="",
                source_origine=SourceOrigine.EXTERNE,
                mode_intervention=ModeIntervention.VISITE_DOMICILE,
                client=SAVClient(est_externe=True, nom_raison_sociale="أحمد بن علي", telephone="22112233", adresse="تونس"),
                adresse_intervention="تونس",
                remarques_client="العميل يطلب الزيارة صباحا",
                date_visite_predictive=date.today() + timedelta(days=2),
                lignes=[
                    SAVReclamationLigne(
                        type_ligne=TypeLigne.ARTICLE_EXTERNE,
                        designation="أريكة صالون",
                        type_garantie_calcule=TypeGarantie.EXTERNE_PAYANT,
                        type_garantie_retenu=TypeGarantie.EXTERNE_PAYANT,
                    )
                ],
            ),
            utilisateur="accueil",
        )
        assert rec.id_reclamation is not None
        assert rec.statut_global == StatutDossier.PRISE_EN_CHARGE
        rec_pc = rec
        doc_pc = db.creer_document(
            SAVDocument(id_reclamation=rec.id_reclamation, type_document=TypeDocument.FICHE_PRISE_EN_CHARGE, numero_document=""),
            utilisateur="accueil",
        )
        p_pc = tmp_path / "pc_ar.pdf"
        p_vis = tmp_path / "vis_ar.pdf"
        generer_fiche_prise_en_charge_pdf(rec_pc, doc_pc, p_pc, nom_societe="أثاث خمس نجوم")
        generer_fiche_visite_pdf(rec_pc, p_vis, nom_societe="أثاث خمس نجوم")
        assert p_pc.exists() and p_pc.stat().st_size > 500
        assert p_vis.exists() and p_vis.stat().st_size > 500

        # Notification serveur Windows en arabe
        rec_br = db.changer_statut(
            rec.id_reclamation, StatutDossier.BON_RETOUR_EMIS, "accueil", RoleUtilisateur.ACCUEIL, rec_pc.row_version
        )
        doc_br = db.creer_document(
            SAVDocument(
                id_reclamation=rec.id_reclamation,
                type_document=TypeDocument.BON_RETOUR,
                numero_document="",
                date_retour_previsionnelle=date.today() - timedelta(days=5),
            ),
            utilisateur="accueil",
        )
        p_br = tmp_path / "br_ar.pdf"
        generer_bon_retour_pdf(rec_br, doc_br, p_br, nom_societe="أثاث خمس نجوم")
        assert p_br.exists() and p_br.stat().st_size > 500

        old_dt = (_datetime.now() - timedelta(days=10)).strftime("%Y-%m-%d %H:%M:%S")
        with db._connection() as conn:
            conn.execute("UPDATE sav_historique_statuts SET date_changement = ? WHERE id_reclamation = ?", (old_dt, rec.id_reclamation))
            conn.execute("UPDATE sav_reclamations SET date_creation = ?, date_modification = ? WHERE id_reclamation = ?", (old_dt, old_dt, rec.id_reclamation))

        sent_ar: list[tuple[str, str, bool]] = []
        notifier = ServerAlertNotifier(
            db,
            notify_fn=lambda t, m, is_critical=False: (sent_ar.append((t, m, is_critical)) or True),
        )
        assert notifier.check_once() >= 1
        assert "خدمة ما بعد البيع" in sent_ar[0][0]
        assert "تأخر استلام وصل الإرجاع" in sent_ar[0][1]

        # PWA mobile : fichier i18n.js & boutons de bascule présents
        html = Path("mobile_web/index.html").read_text(encoding="utf-8")
        assert "/i18n.js" in html
        assert "btn-lang-login" in html and "btn-lang-list" in html
        assert Path("mobile_web/i18n.js").exists()
    finally:
        set_langue("fr")


def test_reimpression_br_en_statut_repare_si_br_en_historique(sav_db_path: Path) -> None:
    """En statut REPARE, si un Bon de Retour existe dans l'historique, son impression reste active."""
    from PySide6.QtWidgets import QApplication

    from ui.wizard_transition import WizardTransitionStatut

    app = QApplication.instance() or QApplication([])
    assert app is not None

    db = SAVDatabase(sav_db_path)
    ag_us = db.creer_agent(SAVAgent(nom_complet="Atelier BR", profil_technicien="USINE"))
    assert ag_us.id_agent is not None

    rec = db.creer_reclamation(
        SAVReclamation(
            numero_dossier="",
            source_origine=SourceOrigine.EXTERNE,
            mode_intervention=ModeIntervention.RETOUR_USINE,
            client=SAVClient(est_externe=True, nom_raison_sociale="Client BR Repare", telephone="22778899"),
            id_agent_atelier=ag_us.id_agent,
            lignes=[
                SAVReclamationLigne(
                    type_ligne=TypeLigne.ARTICLE_EXTERNE,
                    designation="Commode",
                    type_garantie_calcule=TypeGarantie.EXTERNE_PAYANT,
                    type_garantie_retenu=TypeGarantie.EXTERNE_PAYANT,
                )
            ],
        ),
        utilisateur="accueil",
    )
    assert rec.id_reclamation is not None
    id_rec = rec.id_reclamation
    rec = db.changer_statut(id_rec, StatutDossier.BON_RETOUR_EMIS, "accueil", RoleUtilisateur.ACCUEIL, rec.row_version)
    br = db.creer_document(
        SAVDocument(id_reclamation=id_rec, type_document=TypeDocument.BON_RETOUR, numero_document=""),
        utilisateur="accueil",
    )
    for nxt in (StatutDossier.RECU_USINE, StatutDossier.EN_DIAGNOSTIC, StatutDossier.EN_REPARATION, StatutDossier.REPARE):
        rec = db.changer_statut(id_rec, nxt, "resp", RoleUtilisateur.RESPONSABLE_SAV, rec.row_version)
    assert rec.statut_global == StatutDossier.REPARE

    wiz = WizardTransitionStatut(db, rec, "resp", RoleUtilisateur.RESPONSABLE_SAV)
    assert wiz.btn_br_pdf is not None
    assert wiz.btn_br_pdf.isEnabled() is True
    assert br.numero_document in wiz.btn_br_pdf.text()
    # Circuit 100 % retour usine sans visite -> Fiche Visite désactivée
    assert wiz.btn_vis_pdf.isEnabled() is False
    wiz.close()

    # En ENLEVEMENT_PLANIFIE : BE- autorisé, mais BR- interdit (réservé à BON_RETOUR_EMIS)
    rec_enlev = db.creer_reclamation(
        SAVReclamation(
            numero_dossier="",
            source_origine=SourceOrigine.EXTERNE,
            mode_intervention=ModeIntervention.RETOUR_USINE,
            client=SAVClient(est_externe=True, nom_raison_sociale="Client BE Only", telephone="22009988"),
            lignes=[
                SAVReclamationLigne(
                    type_ligne=TypeLigne.ARTICLE_EXTERNE,
                    designation="Lit",
                    type_garantie_calcule=TypeGarantie.EXTERNE_PAYANT,
                    type_garantie_retenu=TypeGarantie.EXTERNE_PAYANT,
                )
            ],
        ),
        utilisateur="accueil",
    )
    assert rec_enlev.id_reclamation is not None
    rec_enlev = db.changer_statut(
        rec_enlev.id_reclamation, StatutDossier.ENLEVEMENT_PLANIFIE, "accueil", RoleUtilisateur.ACCUEIL, rec_enlev.row_version
    )
    assert rec_enlev.id_reclamation is not None
    assert db.peut_creer_document(rec_enlev.id_reclamation, TypeDocument.BON_ENLEVEMENT)[0] is True
    assert db.peut_creer_document(rec_enlev.id_reclamation, TypeDocument.BON_RETOUR)[0] is False
    wiz_enlev = WizardTransitionStatut(db, rec_enlev, "resp", RoleUtilisateur.RESPONSABLE_SAV)
    assert wiz_enlev.btn_devis.isEnabled() is False
    assert wiz_enlev.btn_br_pdf is not None and wiz_enlev.btn_br_pdf.isEnabled() is False
    assert wiz_enlev.btn_be_pdf is not None and wiz_enlev.btn_be_pdf.isEnabled() is True
    wiz_enlev.close()


def test_mode_parcours_simplifie_configuration_wizard_et_rg30(tmp_path: Path) -> None:
    """Mode Parcours SAV simplifié : paramètre persistant, filtrage wizard, circuit 4 étapes et verrou RG-30 conservé."""
    import os
    from decimal import Decimal
    from models import SAVLigneChiffrage, TypePrestation
    from sav_database import WorkflowError

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from ui.dialog_configuration import DialogConfigurationSAV
    from ui.wizard_transition import WizardTransitionStatut

    _app = QApplication.instance() or QApplication([])
    db = SAVDatabase(tmp_path / "sav.db")

    assert db.est_parcours_simplifie() is False
    dlg_cfg = DialogConfigurationSAV(db)
    assert dlg_cfg.chk_parcours_simplifie.isChecked() is False
    dlg_cfg.chk_parcours_simplifie.setChecked(True)
    assert db.est_parcours_simplifie() is True
    dlg_cfg.close()

    # Dossier sous garantie : parcours simplifié OUVERT -> BON_RETOUR_EMIS -> RECU_USINE -> CLOTURE_LIVRE
    rec = db.creer_reclamation(
        SAVReclamation(
            numero_dossier="",
            source_origine=SourceOrigine.CLIENT_ERP,
            mode_intervention=ModeIntervention.RETOUR_USINE,
            client=SAVClient(est_externe=False, code_client_erp="CL001", nom_raison_sociale="Client Simplifie", telephone="22110099"),
            lignes=[
                SAVReclamationLigne(
                    type_ligne=TypeLigne.ARTICLE_ERP,
                    code_article_erp="ART001",
                    designation="Table",
                    type_garantie_calcule=TypeGarantie.SOUS_GARANTIE,
                    type_garantie_retenu=TypeGarantie.SOUS_GARANTIE,
                )
            ],
        ),
        utilisateur="accueil",
    )
    assert rec.id_reclamation is not None
    id_rec = rec.id_reclamation

    # En OUVERT : PRISE_EN_CHARGE et ENLEVEMENT_PLANIFIE sont masqués dans le wizard
    wiz1 = WizardTransitionStatut(db, rec, "resp", RoleUtilisateur.RESPONSABLE_SAV)
    cibles_ouv = {wiz1.cmb_cible.itemData(i) for i in range(wiz1.cmb_cible.count())}
    assert StatutDossier.BON_RETOUR_EMIS in cibles_ouv
    assert StatutDossier.RDV_VISITE_PLANIFIE in cibles_ouv
    assert StatutDossier.PRISE_EN_CHARGE not in cibles_ouv
    assert StatutDossier.ENLEVEMENT_PLANIFIE not in cibles_ouv
    wiz1.close()

    rec = db.changer_statut(id_rec, StatutDossier.BON_RETOUR_EMIS, "resp", RoleUtilisateur.RESPONSABLE_SAV, rec.row_version)
    rec = db.changer_statut(id_rec, StatutDossier.RECU_USINE, "resp", RoleUtilisateur.RESPONSABLE_SAV, rec.row_version)

    # En RECU_USINE : EN_DIAGNOSTIC est masqué, CLOTURE_LIVRE est sélectionné par défaut
    wiz2 = WizardTransitionStatut(db, rec, "resp", RoleUtilisateur.RESPONSABLE_SAV)
    cibles_recu = {wiz2.cmb_cible.itemData(i) for i in range(wiz2.cmb_cible.count())}
    assert StatutDossier.CLOTURE_LIVRE in cibles_recu
    assert StatutDossier.RDV_LIVRAISON_PLANIFIE in cibles_recu
    assert StatutDossier.EN_DIAGNOSTIC not in cibles_recu
    assert wiz2.cmb_cible.currentData() == StatutDossier.CLOTURE_LIVRE
    wiz2.close()

    rec = db.changer_statut(id_rec, StatutDossier.CLOTURE_LIVRE, "resp", RoleUtilisateur.RESPONSABLE_SAV, rec.row_version)
    assert rec.statut_global == StatutDossier.CLOTURE_LIVRE

    # Dossier payant avec devis non soldé : le verrou RG-30 bloque toujours la clôture directe depuis RECU_USINE
    rec_p = db.creer_reclamation(
        SAVReclamation(
            numero_dossier="",
            source_origine=SourceOrigine.EXTERNE,
            mode_intervention=ModeIntervention.RETOUR_USINE,
            client=SAVClient(est_externe=True, nom_raison_sociale="Client Payant", telephone="22998877"),
            lignes=[
                SAVReclamationLigne(
                    type_ligne=TypeLigne.ARTICLE_EXTERNE,
                    designation="Canapé",
                    type_garantie_calcule=TypeGarantie.EXTERNE_PAYANT,
                    type_garantie_retenu=TypeGarantie.EXTERNE_PAYANT,
                )
            ],
        ),
        utilisateur="accueil",
    )
    assert rec_p.id_reclamation is not None
    id_p = rec_p.id_reclamation
    rec_p = db.changer_statut(id_p, StatutDossier.BON_RETOUR_EMIS, "resp", RoleUtilisateur.RESPONSABLE_SAV, rec_p.row_version)
    rec_p = db.changer_statut(id_p, StatutDossier.RECU_USINE, "resp", RoleUtilisateur.RESPONSABLE_SAV, rec_p.row_version)
    dev = db.creer_document(
        SAVDocument(
            id_reclamation=id_p,
            type_document=TypeDocument.DEVIS_SAV,
            numero_document="",
            lignes=[
                SAVLigneChiffrage(
                    type_prestation=TypePrestation.MAIN_OEUVRE,
                    designation_prestation="Réparation",
                    quantite=Decimal("1"),
                    prix_unitaire_ht=Decimal("100.000"),
                    taux_tva=Decimal("19"),
                )
            ],
        ),
        utilisateur="caisse",
    )
    assert dev.id_document is not None
    rec_p = db.get_reclamation(id_p)
    assert rec_p is not None
    with pytest.raises(WorkflowError, match="RG-30|règlement|solde|impayé|Remise"):
        db.changer_statut(id_p, StatutDossier.CLOTURE_LIVRE, "accueil", RoleUtilisateur.ACCUEIL, rec_p.row_version)


def test_options_a_et_c_raccourcis_et_cloture_rapide_atomique(tmp_path: Path) -> None:
    """Option A (RECU_USINE -> REPARE -> CLOTURE_LIVRE) et Option C (cloturer_rapide atomique + BL-SAV- + RG-30)."""
    import os
    from decimal import Decimal
    from models import SAVLigneChiffrage, TypePrestation
    from sav_database import WorkflowError

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from ui.wizard_transition import WizardTransitionStatut

    _app = QApplication.instance() or QApplication([])
    db = SAVDatabase(tmp_path / "sav.db")

    # Option A : RECU_USINE -> REPARE -> CLOTURE_LIVRE
    rec_a = db.creer_reclamation(
        SAVReclamation(
            numero_dossier="",
            source_origine=SourceOrigine.CLIENT_ERP,
            mode_intervention=ModeIntervention.RETOUR_USINE,
            client=SAVClient(est_externe=False, code_client_erp="CL100", nom_raison_sociale="Client OptA", telephone="22001122"),
            lignes=[
                SAVReclamationLigne(
                    type_ligne=TypeLigne.ARTICLE_ERP,
                    code_article_erp="ART100",
                    designation="Buffet",
                    type_garantie_calcule=TypeGarantie.SOUS_GARANTIE,
                    type_garantie_retenu=TypeGarantie.SOUS_GARANTIE,
                )
            ],
        ),
        utilisateur="accueil",
    )
    assert rec_a.id_reclamation is not None
    id_a = rec_a.id_reclamation
    rec_a = db.changer_statut(id_a, StatutDossier.BON_RETOUR_EMIS, "resp", RoleUtilisateur.RESPONSABLE_SAV, rec_a.row_version)
    rec_a = db.changer_statut(id_a, StatutDossier.RECU_USINE, "resp", RoleUtilisateur.RESPONSABLE_SAV, rec_a.row_version)
    rec_a = db.changer_statut(id_a, StatutDossier.REPARE, "resp", RoleUtilisateur.RESPONSABLE_SAV, rec_a.row_version)
    rec_a = db.changer_statut(id_a, StatutDossier.CLOTURE_LIVRE, "resp", RoleUtilisateur.RESPONSABLE_SAV, rec_a.row_version)
    assert rec_a.statut_global == StatutDossier.CLOTURE_LIVRE

    # Option C : cloturer_rapide depuis OUVERT (RETOUR_USINE) enchaîne BON_RETOUR_EMIS -> RECU_USINE -> CLOTURE_LIVRE + BL-SAV-
    rec_c = db.creer_reclamation(
        SAVReclamation(
            numero_dossier="",
            source_origine=SourceOrigine.CLIENT_ERP,
            mode_intervention=ModeIntervention.RETOUR_USINE,
            client=SAVClient(est_externe=False, code_client_erp="CL200", nom_raison_sociale="Client OptC", telephone="22003344"),
            lignes=[
                SAVReclamationLigne(
                    type_ligne=TypeLigne.ARTICLE_ERP,
                    code_article_erp="ART200",
                    designation="Armoire",
                    type_garantie_calcule=TypeGarantie.SOUS_GARANTIE,
                    type_garantie_retenu=TypeGarantie.SOUS_GARANTIE,
                )
            ],
        ),
        utilisateur="accueil",
    )
    assert rec_c.id_reclamation is not None
    wiz_c = WizardTransitionStatut(db, rec_c, "resp", RoleUtilisateur.RESPONSABLE_SAV)
    assert wiz_c.btn_cloture_rapide.isEnabled() is True
    wiz_c.close()

    rec_c_fin, bl_c = db.cloturer_rapide(
        rec_c.id_reclamation,
        utilisateur="resp",
        role=RoleUtilisateur.RESPONSABLE_SAV,
        row_version=rec_c.row_version,
        chauffeur="Sami",
        camion="123 TUN 4567",
    )
    assert rec_c_fin.statut_global == StatutDossier.CLOTURE_LIVRE
    assert bl_c is not None and bl_c.numero_document.startswith("BL-SAV-")
    assert bl_c.chauffeur == "Sami"
    assert bl_c.camion == "123 TUN 4567"
    hist_statuts = [h.nouveau_statut for h in rec_c_fin.historique]
    assert StatutDossier.BON_RETOUR_EMIS in hist_statuts
    assert StatutDossier.RECU_USINE in hist_statuts
    assert hist_statuts[-1] == StatutDossier.CLOTURE_LIVRE

    # Option C + RG-30 : si un devis est impayé, cloturer_rapide échoue ET rollback entièrement (statut inchangé)
    rec_lock = db.creer_reclamation(
        SAVReclamation(
            numero_dossier="",
            source_origine=SourceOrigine.EXTERNE,
            mode_intervention=ModeIntervention.RETOUR_USINE,
            client=SAVClient(est_externe=True, nom_raison_sociale="Client RG30", telephone="22556677"),
            lignes=[
                SAVReclamationLigne(
                    type_ligne=TypeLigne.ARTICLE_EXTERNE,
                    designation="Fauteuil",
                    type_garantie_calcule=TypeGarantie.EXTERNE_PAYANT,
                    type_garantie_retenu=TypeGarantie.EXTERNE_PAYANT,
                )
            ],
        ),
        utilisateur="accueil",
    )
    assert rec_lock.id_reclamation is not None
    id_lock = rec_lock.id_reclamation
    rec_lock = db.changer_statut(id_lock, StatutDossier.BON_RETOUR_EMIS, "resp", RoleUtilisateur.RESPONSABLE_SAV, rec_lock.row_version)
    rec_lock = db.changer_statut(id_lock, StatutDossier.RECU_USINE, "resp", RoleUtilisateur.RESPONSABLE_SAV, rec_lock.row_version)
    rec_lock = db.changer_statut(id_lock, StatutDossier.EN_DIAGNOSTIC, "resp", RoleUtilisateur.RESPONSABLE_SAV, rec_lock.row_version)
    db.creer_document(
        SAVDocument(
            id_reclamation=id_lock,
            type_document=TypeDocument.DEVIS_SAV,
            numero_document="",
            lignes=[
                SAVLigneChiffrage(
                    type_prestation=TypePrestation.MAIN_OEUVRE,
                    designation_prestation="Réfection",
                    quantite=Decimal("1"),
                    prix_unitaire_ht=Decimal("150.000"),
                    taux_tva=Decimal("19"),
                )
            ],
        ),
        utilisateur="caisse",
    )
    rec_lock = db.get_reclamation(id_lock)
    assert rec_lock is not None
    with pytest.raises(WorkflowError, match="RG-30|règlement|solde|impayé|Remise"):
        db.cloturer_rapide(id_lock, "accueil", RoleUtilisateur.ACCUEIL, rec_lock.row_version)
    rec_after = db.get_reclamation(id_lock)
    assert rec_after is not None and rec_after.statut_global == StatutDossier.EN_DIAGNOSTIC


def test_auto_decalage_prochain_creneau_libre_rg26(tmp_path: Path) -> None:
    """Prise automatique du prochain créneau libre RG-26 (même jour, lendemain 08:00, planifier/replanifier)."""
    from datetime import datetime
    from models import SAVRendezVous, TypeRdv

    db = SAVDatabase(tmp_path / "sav.db")
    ag = db.creer_agent(SAVAgent(nom_complet="Tech Créneau", specialite="Salon", profil_technicien="DOMICILE"))
    assert ag.id_agent is not None

    rec = db.creer_reclamation(
        SAVReclamation(
            numero_dossier="",
            source_origine=SourceOrigine.CLIENT_ERP,
            mode_intervention=ModeIntervention.VISITE_DOMICILE,
            client=SAVClient(est_externe=False, code_client_erp="CL300", nom_raison_sociale="Client Creneau", telephone="22112233"),
            lignes=[
                SAVReclamationLigne(
                    type_ligne=TypeLigne.ARTICLE_ERP,
                    code_article_erp="ART300",
                    designation="Chaise",
                    type_garantie_calcule=TypeGarantie.SOUS_GARANTIE,
                    type_garantie_retenu=TypeGarantie.SOUS_GARANTIE,
                )
            ],
        ),
        utilisateur="accueil",
    )
    assert rec.id_reclamation is not None

    # 1. Réserver 10:00 -> 12:00 le lundi 2026-12-07
    d0 = datetime(2026, 12, 7, 10, 0)
    db.planifier_rdv(
        SAVRendezVous(
            id_reclamation=rec.id_reclamation,
            type_rdv=TypeRdv.VISITE,
            date_debut=d0,
            date_fin=datetime(2026, 12, 7, 12, 0),
            id_agent=ag.id_agent,
        )
    )

    # 2. Demander 10:30 -> 12:30 avec auto_decaler_conflit=True => décale automatiquement à 12:00 -> 14:00
    rdv2 = db.planifier_rdv(
        SAVRendezVous(
            id_reclamation=rec.id_reclamation,
            type_rdv=TypeRdv.VISITE,
            date_debut=datetime(2026, 12, 7, 10, 30),
            date_fin=datetime(2026, 12, 7, 12, 30),
            id_agent=ag.id_agent,
        ),
        auto_decaler_conflit=True,
    )
    assert rdv2.date_debut == datetime(2026, 12, 7, 12, 0)
    assert rdv2.date_fin == datetime(2026, 12, 7, 14, 0)

    # 3. En fin de journée (16:30 -> 18:00 occupé le samedi 2026-12-12) => saute dimanche et passe au lundi 2026-12-14 08:00 -> 10:00
    db.planifier_rdv(
        SAVRendezVous(
            id_reclamation=rec.id_reclamation,
            type_rdv=TypeRdv.VISITE,
            date_debut=datetime(2026, 12, 12, 16, 30),
            date_fin=datetime(2026, 12, 12, 18, 0),
            id_agent=ag.id_agent,
        )
    )
    n_deb, n_fin = db.trouver_prochain_creneau_libre(ag.id_agent, datetime(2026, 12, 12, 16, 30), duree_minutes=120)
    assert n_deb == datetime(2026, 12, 14, 8, 0)
    assert n_fin == datetime(2026, 12, 14, 10, 0)

    # 4. Replanifier rdv2 sur 10:00 -> 12:00 (occupé) avec auto_decaler_conflit=True => 12:00 -> 14:00 (sans se bloquer lui-même)
    assert rdv2.id_rdv is not None
    r_deb, r_fin = db.replanifier_rdv(
        rdv2.id_rdv,
        datetime(2026, 12, 7, 10, 0),
        datetime(2026, 12, 7, 12, 0),
        id_agent=ag.id_agent,
        auto_decaler_conflit=True,
    )
    assert r_deb == datetime(2026, 12, 7, 12, 0)
    assert r_fin == datetime(2026, 12, 7, 14, 0)


def test_dialogues_unifies_ajout_technicien_chauffeur_camion(tmp_path: Path) -> None:
    """Ajout unifié technicien/chauffeur/camion : synchronisation domicile <-> chauffeur et création camion."""
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from ui.dialog_quick_add import DialogQuickAddAgent, DialogQuickAddCamion, DialogQuickAddChauffeur

    _app = QApplication.instance() or QApplication([])
    db = SAVDatabase(tmp_path / "sav.db")

    # 1. Ajout technicien DOMICILE -> case chauffeur cochée par défaut -> présent dans agents ET chauffeurs
    dlg_ag = DialogQuickAddAgent(db, profil_defaut="DOMICILE")
    assert dlg_ag.chk_sync_chauffeur.isChecked() is True
    dlg_ag.txt_nom.setText("Karim Domicile")
    dlg_ag.txt_spec.setText("Salon")
    dlg_ag.txt_tel.setText("22123456")
    dlg_ag._save()
    assert dlg_ag.agent_cree is not None and dlg_ag.agent_cree.profil_technicien == "DOMICILE"
    assert dlg_ag.chauffeur_ajoute == "Karim Domicile"
    assert any(c["nom_complet"] == "Karim Domicile" for c in db.lister_chauffeurs())

    # 2. Ajout chauffeur avec case technicien cochée -> présent dans chauffeurs ET agents DOMICILE
    dlg_ch = DialogQuickAddChauffeur(db)
    dlg_ch.txt_nom.setText("Nabil Chauffeur")
    dlg_ch.txt_tel.setText("22654321")
    dlg_ch.chk_sync_agent.setChecked(True)
    dlg_ch._save()
    assert dlg_ch.chauffeur_nom == "Nabil Chauffeur"
    assert dlg_ch.agent_cree is not None and dlg_ch.agent_cree.profil_technicien == "DOMICILE"
    assert any(a.nom_complet == "Nabil Chauffeur" for a in db.lister_agents(profil="DOMICILE"))

    # 3. Ajout camion avec matricule + libellé
    dlg_cm = DialogQuickAddCamion(db)
    dlg_cm.txt_mat.setText("215 TU 4521")
    dlg_cm.txt_lib.setText("Isuzu NPR")
    dlg_cm._save()
    assert dlg_cm.camion_label == "215 TU 4521 (Isuzu NPR)"
    assert any(c["matricule"] == "215 TU 4521" for c in db.lister_camions())


def test_logging_rotatif_desktop_et_serveur_web(tmp_path: Path) -> None:
    """Journalisation rotative UTF-8 Desktop + Middleware HTTP serveur mobile (sans fuite de token)."""
    import logging
    from starlette.testclient import TestClient
    from mobile_api import create_mobile_app
    from sav_logging import setup_logging, tail_log_file

    log_dir = tmp_path / "logs"
    p_desk = setup_logging("sav_desktop", log_dir)
    # Idempotence : un second appel ne duplique pas le handler
    setup_logging("sav_desktop", log_dir)
    logging.getLogger("sav.desktop").info("Test démarrage Desktop — العربية OK")

    p_srv = setup_logging("sav_server", log_dir, capture_uvicorn=True)
    db = SAVDatabase(tmp_path / "sav.db")
    app = create_mobile_app(db=db, media_dir=tmp_path / "media", jwt_secret="secret-log-test-32-chars-minimum", static_dir=tmp_path / "no")
    with TestClient(app) as client:
        r_ok = client.get("/api/health")
        assert r_ok.status_code == 200
        r_unauth = client.get("/api/visites/mes-visites", headers={"Authorization": "Bearer SUPER_SECRET_TOKEN_XYZ"})
        assert r_unauth.status_code == 401

    for h in list(logging.getLogger().handlers):
        h.flush()

    _, desk_txt = tail_log_file(p_desk)
    _, srv_txt = tail_log_file(p_srv)
    assert "Test démarrage Desktop — العربية OK" in desk_txt
    assert "HTTP GET /api/health -> 200" in srv_txt
    assert "HTTP GET /api/visites/mes-visites -> 401" in srv_txt
    assert "SUPER_SECRET_TOKEN_XYZ" not in srv_txt


def test_dialog_rdv_dictee_audio_desktop_et_archivage(tmp_path: Path) -> None:
    """DialogRDV Desktop : bouton dictée micro présent, ajout au CR sans écraser, archivage AUDIO_CR."""
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from ui.dialog_rdv import DialogRDV

    _app = QApplication.instance() or QApplication([])
    db = SAVDatabase(tmp_path / "sav.db")
    rec = db.creer_reclamation(
        SAVReclamation(
            numero_dossier="",
            source_origine=SourceOrigine.CLIENT_ERP,
            mode_intervention=ModeIntervention.VISITE_DOMICILE,
            client=SAVClient(est_externe=False, code_client_erp="CL400", nom_raison_sociale="Client Audio", telephone="22445566"),
            lignes=[
                SAVReclamationLigne(
                    type_ligne=TypeLigne.ARTICLE_ERP,
                    code_article_erp="ART400",
                    designation="Fauteuil",
                    type_garantie_calcule=TypeGarantie.SOUS_GARANTIE,
                    type_garantie_retenu=TypeGarantie.SOUS_GARANTIE,
                )
            ],
        ),
        utilisateur="accueil",
    )
    assert rec.id_reclamation is not None

    dlg = DialogRDV(db, rec)
    assert dlg.btn_rec_audio is not None
    assert dlg.btn_rec_audio.isEnabled() is True
    dlg.txt_cr_edit.setPlainText("Note initiale.")

    fake_wav = tmp_path / "memo_desktop.wav"
    fake_wav.write_bytes(b"RIFF\x00\x00\x00\x00WAVEfmt ")

    dlg._on_transcription_done(
        {
            "texte_brut": "charnière droite cassée",
            "texte_propre": "Charnière droite cassée.",
            "langue": "fr",
            "duree": 2.5,
            "audio_path": str(fake_wav),
            "deja_archive": False,
        }
    )
    assert "Note initiale." in dlg.txt_cr_edit.toPlainText()
    assert "Charnière droite cassée." in dlg.txt_cr_edit.toPlainText()
    assert dlg.btn_play_audio.isEnabled() is True
    rec_maj = db.get_reclamation(rec.id_reclamation)
    assert rec_maj is not None
    assert any(p.type_piece.value == "AUDIO_CR" for p in rec_maj.pieces_jointes)
    dlg.close()


def test_sauvegarde_complete_zip_et_restauration_base_plus_config(tmp_path: Path) -> None:
    """Vérifie la sauvegarde complète .zip (SQLite + erp_config.json + secrets) et sa restauration à chaud."""
    import os
    import zipfile

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from ui.dialog_configuration import DialogConfigurationSAV

    _app = QApplication.instance() or QApplication([])

    app_root = tmp_path / "sav_app"
    data_dir = app_root / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "sav.db"

    erp_cfg = app_root / "erp_config.json"
    erp_cfg.write_text('{"server": "192.168.1.10", "database": "POLYSOFT_PROD"}', encoding="utf-8")
    jwt_sec = data_dir / "jwt_secret.dpapi"
    jwt_sec.write_bytes(b"SECRET-JWT-ORIGINAL-123")

    db = SAVDatabase(db_path)
    db.set_parcours_simplifie(True)
    rec_orig = db.creer_reclamation(
        SAVReclamation(
            numero_dossier="",
            source_origine=SourceOrigine.EXTERNE,
            mode_intervention=ModeIntervention.VISITE_DOMICILE,
            client=SAVClient(nom_raison_sociale="Client Backup", est_externe=True),
            lignes=[
                SAVReclamationLigne(
                    type_ligne=TypeLigne.ARTICLE_EXTERNE,
                    designation="Canapé Test Backup",
                    type_garantie_calcule=TypeGarantie.EXTERNE_PAYANT,
                    type_garantie_retenu=TypeGarantie.EXTERNE_PAYANT,
                )
            ],
        ),
        utilisateur="admin",
    )

    bkp_zip = db.sauvegarder_complet_zip(data_dir / "backups", app_root=app_root)
    assert bkp_zip.is_file() and bkp_zip.suffix == ".zip"
    with zipfile.ZipFile(bkp_zip, "r") as zf:
        names = set(zf.namelist())
        assert "sav.db" in names
        assert "manifest.json" in names
        assert "config/erp_config.json" in names
        assert "config/data/jwt_secret.dpapi" in names

    # Modifier la base + la config externe après la sauvegarde
    db.set_parcours_simplifie(False)
    db.creer_reclamation(
        SAVReclamation(
            numero_dossier="",
            source_origine=SourceOrigine.EXTERNE,
            mode_intervention=ModeIntervention.VISITE_DOMICILE,
            client=SAVClient(nom_raison_sociale="Client Post-Backup", est_externe=True),
            lignes=[
                SAVReclamationLigne(
                    type_ligne=TypeLigne.ARTICLE_EXTERNE,
                    designation="Article Temporaire",
                    type_garantie_calcule=TypeGarantie.EXTERNE_PAYANT,
                    type_garantie_retenu=TypeGarantie.EXTERNE_PAYANT,
                )
            ],
        ),
        utilisateur="admin",
    )
    erp_cfg.write_text('{"server": "10.0.0.99", "database": "CORRUPTED"}', encoding="utf-8")
    jwt_sec.write_bytes(b"SECRET-MODIFIE")

    assert len(db.lister_reclamations()) == 2
    assert db.est_parcours_simplifie() is False

    # Restaurer depuis le .zip
    res = db.restaurer_sauvegarde(bkp_zip, app_root=app_root)
    assert res["db_restored"] is True
    assert "erp_config.json" in res["config_files"]
    assert "data/jwt_secret.dpapi" in res["config_files"]
    assert res["safety_backup"] and Path(res["safety_backup"]).is_file()

    # Vérifier la restauration exacte de la base et de la configuration
    recls = db.lister_reclamations()
    assert len(recls) == 1
    assert recls[0]["numero_dossier"] == rec_orig.numero_dossier
    assert db.est_parcours_simplifie() is True
    assert "POLYSOFT_PROD" in erp_cfg.read_text(encoding="utf-8")
    assert jwt_sec.read_bytes() == b"SECRET-JWT-ORIGINAL-123"

    # Vérifier la présence des boutons Sauvegarde & Restauration dans DialogConfigurationSAV
    dlg = DialogConfigurationSAV(db)
    assert hasattr(dlg, "btn_backup")
    assert hasattr(dlg, "btn_restore")
    dlg.close()


def test_turso_backend_dpapi_hrana_et_api_medias_distants(tmp_path: Path, monkeypatch) -> None:
    """Vérifie db_backend (config DPAPI + protocole Hrana v2) et les endpoints /api/media/* pour postes distants."""
    import io
    import json as _json
    import urllib.request
    from typing import Any
    from starlette.testclient import TestClient

    from db_backend import DBConfig, TursoConnection, load_db_config, normalize_turso_http_url, save_db_config
    from mobile_api import create_mobile_app
    from sav_security import create_access_token

    # 1. Config DB + chiffrement DPAPI du token Turso
    cfg_file = tmp_path / "db_config.json"
    cfg = DBConfig(
        backend="turso",
        sqlite_path=str(tmp_path / "sav.db"),
        turso_url="libsql://sav-mce-test.turso.io",
        media_server_url="https://pc-serveur.ts.net/",
        mode_poste="CLIENT_DISTANT",
    )
    save_db_config(cfg, plain_turso_token="eyJ-secret-turso-token", path=cfg_file)
    raw_txt = cfg_file.read_text(encoding="utf-8")
    assert "eyJ-secret-turso-token" not in raw_txt  # Jamais en clair sur disque !

    loaded = load_db_config(cfg_file)
    assert loaded.is_turso() is True
    assert loaded.get_turso_token() == "eyJ-secret-turso-token"
    assert loaded.media_server_url == "https://pc-serveur.ts.net"
    assert normalize_turso_http_url(loaded.get_turso_url()) == "https://sav-mce-test.turso.io/v2/pipeline"

    # 2. Protocole Hrana v2 HTTPS (mock HTTP)
    calls: list[dict[str, Any]] = []

    def _fake_urlopen(req, timeout=15):
        body = _json.loads(req.data.decode("utf-8"))
        calls.append(body)
        resp_results: list[dict[str, Any]] = []
        for r in body["requests"]:
            if r["type"] == "close":
                resp_results.append({"type": "ok", "response": {"type": "close"}})
            else:
                sql = r["stmt"]["sql"]
                if sql.upper().startswith("SELECT"):
                    resp_results.append(
                        {
                            "type": "ok",
                            "response": {
                                "type": "execute",
                                "result": {
                                    "cols": [{"name": "id"}, {"name": "nom"}],
                                    "rows": [[{"type": "integer", "value": "7"}, {"type": "text", "value": "MCE"}]],
                                    "affected_row_count": 0,
                                },
                            },
                        }
                    )
                else:
                    resp_results.append(
                        {
                            "type": "ok",
                            "response": {
                                "type": "execute",
                                "result": {
                                    "cols": [],
                                    "rows": [],
                                    "affected_row_count": 1,
                                    "last_insert_rowid": "42",
                                },
                            },
                        }
                    )
        return io.BytesIO(_json.dumps({"baton": "b1", "results": resp_results}).encode("utf-8"))

    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen)
    tconn = TursoConnection("libsql://sav-mce-test.turso.io", "tok-123")
    tconn.execute("PRAGMA journal_mode = WAL")  # no-op côté Turso
    tconn.execute("BEGIN IMMEDIATE")
    cur_ins = tconn.execute("INSERT INTO sav_sites (nom) VALUES (?)", ("Showroom",))
    assert cur_ins.lastrowid == 42
    row = tconn.execute("SELECT id, nom FROM sav_sites").fetchone()
    assert row is not None and row["id"] == 7 and row["nom"] == "MCE" and row[0] == 7
    tconn.commit()
    tconn.close()
    assert any(r["type"] == "close" for c in calls for r in c["requests"])

    # 3. API Médias distants (/api/media/upload + /api/media/{kind}/{filename})
    db = SAVDatabase(tmp_path / "sav_media.db")
    u = db.creer_utilisateur(
        SAVUtilisateur(login="dist_admin", nom_complet="Admin Distant", role=RoleUtilisateur.ADMIN),
        "AdminDist123!",
    )
    token = create_access_token(u)
    app = create_mobile_app(db=db, media_dir=tmp_path / "media")
    client = TestClient(app)
    headers = {"Authorization": f"Bearer {token}"}

    up = client.post(
        "/api/media/upload",
        headers=headers,
        data={"kind": "photos"},
        files={"file": ("defaut.jpg", b"\xff\xd8\xff\xe0FAKEJPEG", "image/jpeg")},
    )
    assert up.status_code == 201, up.text
    fname = up.json()["filename"]
    dl = client.get(f"/api/media/photos/{fname}", headers=headers)
    assert dl.status_code == 200
    assert dl.content == b"\xff\xd8\xff\xe0FAKEJPEG"
    # Anti-path-traversal
    bad = client.get("/api/media/photos/..%2Fsecret.txt", headers=headers)
    assert bad.status_code in (400, 403, 404)


def test_poste_distant_sav_database_sur_serveur_hrana_natif(tmp_path: Path, monkeypatch) -> None:
    """
    Test bout-en-bout : un Poste Client Distant (`SAVDatabase` en mode Hrana v2 HTTP)
    crée un dossier SAV complet via `POST /api/db/v2/pipeline` sur le PC Serveur local
    (100 % souverain, sans Docker ni partage de dossier).
    """
    import io
    import urllib.request
    from starlette.testclient import TestClient

    from db_backend import DBConfig, save_db_config, load_db_config
    from mobile_api import create_mobile_app

    server_db = SAVDatabase(tmp_path / "server_sav.db")
    sync_token = server_db.get_or_create_db_sync_token()
    assert sync_token.startswith("sav_db_")

    app = create_mobile_app(db=server_db, media_dir=tmp_path / "media")
    http_client = TestClient(app)

    # Requête sans clé -> 401
    unauth = http_client.post("/api/db/v2/pipeline", json={"requests": []})
    assert unauth.status_code == 401

    # Router urllib.request.urlopen du poste distant vers le TestClient ASGI du PC Serveur
    def _bridge_urlopen(req, timeout=15):
        hdrs = dict(req.header_items())
        resp = http_client.post("/api/db/v2/pipeline", content=req.data, headers=hdrs)
        assert resp.status_code == 200, resp.text
        return io.BytesIO(resp.content)

    monkeypatch.setattr(urllib.request, "urlopen", _bridge_urlopen)

    cfg_path = tmp_path / "remote_db_config.json"
    save_db_config(
        DBConfig(
            backend="turso",
            sqlite_path=str(tmp_path / "unused_local.db"),
            turso_url="https://pc-serveur.ts.net/api/db",
            media_server_url="https://pc-serveur.ts.net",
            mode_poste="CLIENT_DISTANT",
        ),
        plain_turso_token=sync_token,
        path=cfg_path,
    )

    remote_db = SAVDatabase.from_config(cfg_path)
    assert remote_db.is_turso is True

    rec_remote = remote_db.creer_reclamation(
        SAVReclamation(
            numero_dossier="",
            source_origine=SourceOrigine.EXTERNE,
            mode_intervention=ModeIntervention.VISITE_DOMICILE,
            client=SAVClient(nom_raison_sociale="Client Showroom Ennahli", est_externe=True, telephone="55123456"),
            lignes=[
                SAVReclamationLigne(
                    type_ligne=TypeLigne.ARTICLE_EXTERNE,
                    designation="Salon Cuir 5 Places",
                    type_garantie_calcule=TypeGarantie.EXTERNE_PAYANT,
                    type_garantie_retenu=TypeGarantie.EXTERNE_PAYANT,
                )
            ],
        ),
        utilisateur="showroom",
    )

    # Le dossier créé par le poste distant est immédiatement visible dans la base SQLite du PC Serveur !
    dossiers_serveur = server_db.lister_reclamations()
    assert len(dossiers_serveur) == 1
    assert dossiers_serveur[0]["numero_dossier"] == rec_remote.numero_dossier
    assert dossiers_serveur[0]["nom_raison_sociale"] == "Client Showroom Ennahli"


def test_camion_par_defaut_chauffeur_unicite_et_preremplissage(tmp_path: Path) -> None:
    """Vérifie le camion par défaut par chauffeur, l'unicité stricte et le pré-remplissage UI."""
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from ui.dialog_saisie_rapide import DialogSaisieRapide

    _app = QApplication.instance() or QApplication([])

    db = SAVDatabase(tmp_path / "sav_chf_cam.db")
    cam1 = db.ajouter_camion("0232 TU 187", "IVECO")
    cam2 = db.ajouter_camion("7162 TU 166", "IVECO")

    ch1 = db.ajouter_chauffeur("Kamel Ben Belguith", "55000111", id_camion_defaut=cam1)
    assert db.get_camion_defaut_chauffeur("Kamel Ben Belguith") == "0232 TU 187 (IVECO)"

    # Deux chauffeurs ne peuvent pas avoir le même camion par défaut (création)
    with pytest.raises(ValueError, match="déjà attribué"):
        db.ajouter_chauffeur("Sami Mejri", "55000222", id_camion_defaut=cam1)

    ch2 = db.ajouter_chauffeur("Sami Mejri", "55000222", id_camion_defaut=cam2)
    # Ni en modification
    with pytest.raises(ValueError, match="déjà attribué"):
        db.modifier_chauffeur(ch2, "Sami Mejri", "55000222", id_camion_defaut=cam1)

    # La suppression de ch1 libère cam1 pour ch2
    db.supprimer_chauffeur(ch1)
    db.modifier_chauffeur(ch2, "Sami Mejri", "55000222", id_camion_defaut=cam1)
    assert db.get_camion_defaut_chauffeur("Sami Mejri") == "0232 TU 187 (IVECO)"

    # Pré-remplissage automatique du champ Camion dans l'UI
    dlg = DialogSaisieRapide(db, erp=None, utilisateur="admin", role=RoleUtilisateur.ADMIN)
    dlg.txt_chauffeur.setCurrentText("Sami Mejri")
    assert dlg.txt_camion.currentText() == "0232 TU 187 (IVECO)"
    dlg.close()


def test_ajout_fournisseur_absent_polysoft_meme_apres_recu_usine(tmp_path: Path) -> None:
    """Vérifie qu'un fournisseur absent à l'import Polysoft peut être ajouté même après RECU_USINE."""
    db = SAVDatabase(tmp_path / "sav_fourn.db")
    rec = db.creer_reclamation(
        SAVReclamation(
            numero_dossier="",
            source_origine=SourceOrigine.BC_ERP,
            mode_intervention=ModeIntervention.RETOUR_USINE,
            client=SAVClient(code_client_erp="CLI-F1", nom_raison_sociale="Client Fournisseur"),
            lignes=[
                SAVReclamationLigne(
                    type_ligne=TypeLigne.ARTICLE_ERP,
                    code_article_erp="ART-NO-FOURN",
                    designation="Fauteuil Relax",
                    fournisseur="",  # Absent dans Polysoft
                    type_garantie_calcule=TypeGarantie.SOUS_GARANTIE,
                    type_garantie_retenu=TypeGarantie.SOUS_GARANTIE,
                )
            ],
        ),
        utilisateur="accueil",
    )
    assert rec.id_reclamation is not None and rec.lignes[0].id_ligne is not None
    rec_id = rec.id_reclamation
    rec = db.changer_statut(rec_id, StatutDossier.BON_RETOUR_EMIS, "accueil", RoleUtilisateur.ACCUEIL, rec.row_version)
    rec = db.changer_statut(rec_id, StatutDossier.RECU_USINE, "resp", RoleUtilisateur.RESPONSABLE_SAV, rec.row_version)
    assert rec.statut_global == StatutDossier.RECU_USINE

    # Compléter le fournisseur après RECU_USINE via regulariser_dossier
    rec_maj = db.regulariser_dossier(
        id_reclamation=rec_id,
        utilisateur="resp",
        role=RoleUtilisateur.RESPONSABLE_SAV,
        row_version=rec.row_version,
        lignes_maj=[{"id_ligne": rec.lignes[0].id_ligne, "fournisseur": "ITALIA RELAX SARL"}],
    )
    assert rec_maj.lignes[0].fournisseur == "ITALIA RELAX SARL"
    assert "ITALIA RELAX SARL" in db.lister_fournisseurs_connus()
    retours = db.calculer_retours_fournisseurs()
    assert any(r["fournisseur"] == "ITALIA RELAX SARL" for r in retours)


def test_agent_alertes_reseau_sans_ui_et_commande_velopack(sav_db_path: Path, tmp_path: Path) -> None:
    """Vérifie que l'agent d'alertes postes réseau notifie sans UI Qt et formate sa commande."""
    import threading
    from datetime import datetime as _datetime

    from windows_notifications import get_alert_agent_command, run_client_alert_agent

    db = SAVDatabase(sav_db_path)
    rec = db.creer_reclamation(
        SAVReclamation(
            numero_dossier="",
            source_origine=SourceOrigine.EXTERNE,
            mode_intervention=ModeIntervention.RETOUR_USINE,
            client=SAVClient(est_externe=True, nom_raison_sociale="Client Alerte Reseau", telephone="22554433"),
            lignes=[
                SAVReclamationLigne(
                    type_ligne=TypeLigne.ARTICLE_EXTERNE,
                    designation="Table Basse",
                    type_garantie_calcule=TypeGarantie.EXTERNE_PAYANT,
                    type_garantie_retenu=TypeGarantie.EXTERNE_PAYANT,
                )
            ],
        ),
        utilisateur="accueil",
    )
    assert rec.id_reclamation is not None
    rec_id = rec.id_reclamation
    db.changer_statut(
        rec_id, StatutDossier.BON_RETOUR_EMIS, "accueil", RoleUtilisateur.ACCUEIL, rec.row_version
    )
    db.creer_document(
        SAVDocument(
            id_reclamation=rec_id,
            type_document=TypeDocument.BON_RETOUR,
            numero_document="",
            date_retour_previsionnelle=date.today() - timedelta(days=5),
        ),
        utilisateur="accueil",
    )

    notifs: list[tuple[str, str, bool]] = []
    stop_ev = threading.Event()

    def _fake_notify(title: str, message: str, *, is_critical: bool = False, timeout_ms: int = 8000) -> bool:
        notifs.append((title, message, is_critical))
        stop_ev.set()
        return True

    rc = run_client_alert_agent(
        poll_interval_sec=0.05,
        stop_event=stop_ev,
        db_factory=lambda: db,
        notify_fn=_fake_notify,
        single_instance=False,
    )
    assert rc == 0
    assert len(notifs) == 1
    assert rec.numero_dossier in notifs[0][1]

    cmd = get_alert_agent_command(working_dir=tmp_path)
    assert "--agent-alertes" in cmd
    assert "--workdir" in cmd
    assert str(tmp_path.resolve()) in cmd


def test_tray_agent_actions_rapides_completes_et_impression_pdf(sav_db_path: Path, tmp_path: Path) -> None:
    """
    Vérifie toutes les actions rapides de l'agent System Tray (BON_RETOUR_EMIS -> RECU_USINE ->
    EN_REPARATION -> REPARE -> CLOTURE_LIVRE) avec génération PDF optionnelle et affichage popup.
    """
    from PySide6.QtWidgets import QApplication

    from ui.tray_alert_agent import (
        TrayAlertPopupDialog,
        execute_quick_alert_action,
        get_quick_action_spec,
    )

    app = QApplication.instance() or QApplication([])
    assert app is not None

    # 1. Couverture de tous les statuts d'alerte
    assert get_quick_action_spec("BON_RETOUR_EMIS").target_status == StatutDossier.RECU_USINE
    assert get_quick_action_spec("ENLEVEMENT_PLANIFIE").target_status == StatutDossier.RECU_USINE
    assert get_quick_action_spec("PRISE_EN_CHARGE").target_status == StatutDossier.BON_RETOUR_EMIS
    assert get_quick_action_spec("RECU_USINE").target_status == StatutDossier.EN_DIAGNOSTIC
    assert get_quick_action_spec("EN_DIAGNOSTIC").target_status == StatutDossier.EN_REPARATION
    assert get_quick_action_spec("EN_REPARATION").target_status == StatutDossier.REPARE
    assert get_quick_action_spec("REPARE").target_status == StatutDossier.CLOTURE_LIVRE
    assert get_quick_action_spec("RDV_VISITE_PLANIFIE").kind == "dialog_rdv"
    assert get_quick_action_spec("ATTENTE_ACCORD_DEVIS").kind == "dialog_devis"

    # 2. Exécution bout-en-bout avec RBAC + génération PDF
    db = SAVDatabase(sav_db_path)
    resp = db.creer_utilisateur(
        SAVUtilisateur(login="resp_tray", nom_complet="Resp Tray", role=RoleUtilisateur.RESPONSABLE_SAV),
        "secret123",
    )
    rec = db.creer_reclamation(
        SAVReclamation(
            numero_dossier="",
            source_origine=SourceOrigine.BC_ERP,
            mode_intervention=ModeIntervention.RETOUR_USINE,
            client=SAVClient(est_externe=False, code_client_erp="CLI-TRAY", nom_raison_sociale="Client Tray Action", telephone="22990011"),
            lignes=[
                SAVReclamationLigne(
                    type_ligne=TypeLigne.ARTICLE_ERP,
                    code_article_erp="ART-TRAY-1",
                    designation="Canapé 3 places",
                    type_garantie_calcule=TypeGarantie.SOUS_GARANTIE,
                    type_garantie_retenu=TypeGarantie.SOUS_GARANTIE,
                )
            ],
        ),
        utilisateur="accueil",
    )
    assert rec.id_reclamation is not None
    rec_id = rec.id_reclamation
    db.changer_statut(rec_id, StatutDossier.BON_RETOUR_EMIS, "accueil", RoleUtilisateur.ACCUEIL, rec.row_version)
    db.creer_document(
        SAVDocument(
            id_reclamation=rec_id,
            type_document=TypeDocument.BON_RETOUR,
            numero_document="",
            date_retour_previsionnelle=date.today() - timedelta(days=3),
        ),
        utilisateur="accueil",
    )

    # Popup affiche l'alerte active avec ses boutons d'actions rapides
    popup = TrayAlertPopupDialog(lambda: db, lambda: None)
    popup.refresh_alertes()
    assert popup.tbl.rowCount() == 1
    assert popup.chk_print_after.isChecked() is True
    popup.deleteLater()

    # Action rapide 1 : BON_RETOUR_EMIS -> RECU_USINE + PDF BR-
    pdf_dir = tmp_path / "pdfs"
    r1 = execute_quick_alert_action(db, rec_id, resp, generate_pdf=True, output_dir=pdf_dir)
    assert r1["executed"] is True
    assert r1["new_status"] == StatutDossier.RECU_USINE.value
    assert r1["pdf_path"] is not None and Path(r1["pdf_path"]).exists()

    # Action rapide 2 : RECU_USINE -> EN_DIAGNOSTIC -> EN_REPARATION
    r2 = execute_quick_alert_action(db, rec_id, resp, generate_pdf=False, output_dir=pdf_dir)
    assert r2["new_status"] == StatutDossier.EN_DIAGNOSTIC.value
    r2b = execute_quick_alert_action(db, rec_id, resp, generate_pdf=False, output_dir=pdf_dir)
    assert r2b["new_status"] == StatutDossier.EN_REPARATION.value

    # Action rapide 3 : EN_REPARATION -> REPARE
    r3 = execute_quick_alert_action(db, rec_id, resp, generate_pdf=False, output_dir=pdf_dir)
    assert r3["new_status"] == StatutDossier.REPARE.value

    # Action rapide 4 : REPARE -> CLOTURE_LIVRE + PDF BL-SAV-
    r4 = execute_quick_alert_action(db, rec_id, resp, generate_pdf=True, output_dir=pdf_dir)
    assert r4["new_status"] == StatutDossier.CLOTURE_LIVRE.value
    assert r4["pdf_path"] is not None and Path(r4["pdf_path"]).exists()
    assert "BL-SAV-" in Path(r4["pdf_path"]).name


def test_windows_service_wrapper_binpath_et_constants(tmp_path: Path) -> None:
    """Vérifie le wrapper Service Windows natif (ctypes SCM) et le binPath généré."""
    import ctypes

    from win_service import (
        SERVICE_NAME,
        SERVICE_RUNNING,
        SERVICE_STATUS,
        SERVICE_STOPPED,
        build_service_binpath,
    )

    assert SERVICE_NAME == "SAV_Serveur_Mobile_MCE"
    assert SERVICE_RUNNING == 4 and SERVICE_STOPPED == 1
    assert ctypes.sizeof(SERVICE_STATUS) == 28  # 7 x DWORD (4 octets)

    fake_exe = tmp_path / "mobile" / "SAV_Serveur_Mobile.exe"
    fake_exe.parent.mkdir(parents=True)
    fake_exe.write_bytes(b"")
    bp = build_service_binpath(fake_exe, tmp_path)
    assert "--service" in bp
    assert "--workdir" in bp
    assert str(fake_exe.resolve()) in bp
    assert str(tmp_path.resolve()) in bp


def test_tray_quick_action_enlevement_vers_recu_usine(sav_db_path: Path, tmp_path: Path) -> None:
    """Vérifie que l'action rapide ENLEVEMENT_PLANIFIE -> RECU_USINE fonctionne sans WorkflowError ni échec PDF BR."""
    from models import SAVClient, SAVDocument, SAVReclamation, SAVReclamationLigne, SAVUtilisateur, TypeDocument
    from ui.tray_alert_agent import execute_quick_alert_action

    db = SAVDatabase(sav_db_path)
    resp = db.creer_utilisateur(
        SAVUtilisateur(login="resp_be", nom_complet="Resp BE", role=RoleUtilisateur.RESPONSABLE_SAV),
        "RespPass!1",
    )
    rec = db.creer_reclamation(
        SAVReclamation(
            numero_dossier="",
            source_origine=SourceOrigine.CLIENT_ERP,
            mode_intervention=ModeIntervention.RETOUR_USINE,
            client=SAVClient(code_client_erp="CLI-TRAY-BE", nom_raison_sociale="Client BE Tray", telephone="22222222"),
            lignes=[
                SAVReclamationLigne(
                    type_ligne=TypeLigne.ARTICLE_ERP,
                    code_article_erp="ART-BE-1",
                    designation="Table BE",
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
        StatutDossier.ENLEVEMENT_PLANIFIE,
        "accueil",
        RoleUtilisateur.ACCUEIL,
        rec.row_version,
    )
    assert rec.id_reclamation is not None
    db.creer_document(
        SAVDocument(id_reclamation=rec.id_reclamation, type_document=TypeDocument.BON_ENLEVEMENT, numero_document=""),
        utilisateur="accueil",
    )
    pdf_dir = tmp_path / "pdfs_be"
    res = execute_quick_alert_action(db, rec.id_reclamation, resp, generate_pdf=True, output_dir=pdf_dir)
    assert res["executed"] is True
    assert res["new_status"] == StatutDossier.RECU_USINE.value
    assert res["pdf_path"] is not None and Path(res["pdf_path"]).exists()


def test_updater_mobile_server_sync_et_securite_zip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Vérifie l'URL d'archive mobile, la protection zip-slip et la synchro Desktop -> Serveur Mobile."""
    import zipfile
    from types import SimpleNamespace

    import app_updater

    assert (
        app_updater._resolve_mobile_archive_url("https://github.com/hentatikais/SAV", "v0.1.0-beta.4")
        == "https://github.com/hentatikais/SAV/releases/download/v0.1.0-beta.4/SAV_Serveur_Mobile-win.zip"
    )
    assert (
        app_updater._resolve_mobile_archive_url("http://192.168.1.140:9000/updates/", "0.1.0-beta.4")
        == "http://192.168.1.140:9000/updates/SAV_Serveur_Mobile-win.zip"
    )

    bad_zip = tmp_path / "bad.zip"
    with zipfile.ZipFile(bad_zip, "w") as zf:
        zf.writestr("../../outside.txt", "evil")
    with pytest.raises(ValueError, match="path traversal"):
        app_updater._extract_mobile_archive_safe(bad_zip, tmp_path / "out_bad")

    good_zip = tmp_path / "good.zip"
    with zipfile.ZipFile(good_zip, "w") as zf:
        zf.writestr("mobile/mobile_api.dist/SAV_Serveur_Mobile.exe", b"exe")
        zf.writestr("mobile_web/index.html", "<html></html>")
    out_good = tmp_path / "out_good"
    app_updater._extract_mobile_archive_safe(good_zip, out_good)
    assert (out_good / "mobile" / "mobile_api.dist" / "SAV_Serveur_Mobile.exe").is_file()
    assert (out_good / "mobile_web" / "index.html").is_file()

    calls: list = []

    class _FakeMgr:
        def download_updates(self, info: object, cb: object = None) -> None:
            calls.append("download_desktop")

        def apply_updates_and_restart(self, info: object) -> None:
            calls.append("restart_desktop")

    fake_info = SimpleNamespace(TargetFullRelease=SimpleNamespace(Version="0.1.0-beta.4"))

    # Cas 1 : Poste Serveur -> met à jour le serveur mobile AVANT redémarrage Desktop
    srv_wd = tmp_path / "srv_install"
    (srv_wd / "mobile" / "mobile_api.dist").mkdir(parents=True)
    (srv_wd / "mobile" / "mobile_api.dist" / "SAV_Serveur_Mobile.exe").write_bytes(b"old")
    monkeypatch.setattr(app_updater, "detect_local_mobile_workdir", lambda: srv_wd)
    monkeypatch.setattr(
        app_updater,
        "update_local_mobile_server",
        lambda ver, **kw: calls.append(("update_mobile", ver)) or {"updated": True},
    )
    app_updater.download_and_apply_update(_FakeMgr(), fake_info)
    assert calls == ["download_desktop", ("update_mobile", "0.1.0-beta.4"), "restart_desktop"]

    # Cas 2 : Poste Client Distant -> ne touche pas au serveur mobile
    calls.clear()
    monkeypatch.setattr(app_updater, "detect_local_mobile_workdir", lambda: None)
    app_updater.download_and_apply_update(_FakeMgr(), fake_info)
    assert calls == ["download_desktop", "restart_desktop"]


def test_tray_alerts_ar_translation_et_session_desktop(sav_db_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Vérifie la traduction AR complète des alertes, l'alignement RTL et le partage de session Desktop."""
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    import windows_notifications
    from i18n import get_langue, set_langue
    from models import SAVUtilisateur
    from ui.tray_alert_agent import TrayAlertPopupDialog

    app = QApplication.instance() or QApplication([])
    assert app is not None

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    db = SAVDatabase(sav_db_path)
    u = db.creer_utilisateur(
        SAVUtilisateur(login="chef.sav", nom_complet="Chef SAV", role=RoleUtilisateur.RESPONSABLE_SAV),
        "ChefPass!1",
    )
    db.set_langue_interface("ar")
    set_langue("ar")
    windows_notifications.write_active_desktop_session("chef.sav")
    assert windows_notifications.read_active_desktop_session() == "chef.sav"

    try:
        popup = TrayAlertPopupDialog(lambda: db, lambda: None)
        popup.set_alertes(
            [
                {
                    "id_reclamation": 1,
                    "numero_dossier": "SAV-2026-0003",
                    "client": "AMENI RACHED",
                    "telephone": "23829356",
                    "statut_global": "BON_RETOUR_EMIS",
                    "type_alerte": "BR_NON_EFFECTUE",
                    "gravite": "ATTENTION",
                    "jours_retard": 3,
                    "message": "BR émis mais matériel non réceptionné en usine (3 j)",
                },
                {
                    "id_reclamation": 2,
                    "numero_dossier": "SAV-2026-0001",
                    "client": "HAMZA BEN",
                    "telephone": "",
                    "statut_global": "RECU_USINE",
                    "type_alerte": "RETARD_REPARATION",
                    "gravite": "CRITIQUE",
                    "jours_retard": 7,
                    "message": "En atelier depuis 7 j sans fin de réparation (seuil 7 j)",
                },
            ]
        )
        assert popup.layoutDirection() == Qt.LayoutDirection.RightToLeft
        assert "تنبيهات" in popup.windowTitle()
        assert "متصل" in popup.lbl_user.text() and u.nom_complet in popup.lbl_user.text()
        it0 = popup.tbl.item(0, 4)
        it1 = popup.tbl.item(1, 4)
        hdr5 = popup.tbl.horizontalHeaderItem(5)
        assert it0 is not None and "وصل الإرجاع صادر" in it0.text()
        assert it1 is not None and "في الورشة منذ 7 يوم" in it1.text()
        assert hdr5 is not None and hdr5.text() == "إجراءات سريعة"
    finally:
        windows_notifications.clear_active_desktop_session()
        assert windows_notifications.read_active_desktop_session() is None
        set_langue("fr")
        assert get_langue() == "fr"


def test_polysoft_dialog_fallback_et_reparation_schema(tmp_path: Path) -> None:
    """Vérifie que _load_base_config utilise le vrai schéma Polysoft et répare l'ancien fallback tel/gsm/matfisc."""
    import json

    from ui.dialog_polysoft import _load_base_config, repair_erp_config_if_legacy

    cfg_missing = tmp_path / "absent.json"
    ex_missing = tmp_path / "absent_ex.json"
    loaded = _load_base_config(cfg_missing, ex_missing)
    assert loaded["tables"]["bc_lignes"] == "LIGBCDVCLI"
    assert loaded["columns"]["client"]["telephone"] == "tel1"
    assert loaded["columns"]["client"]["telephone_2"] == "tel2"
    assert loaded["columns"]["client"]["matricule_fiscal"] == "codtva"

    # Ancien erp_config.json cassé (tel/gsm/matfisc/BCDVCLIL) -> réparé en conservant connection
    broken_cfg = tmp_path / "erp_config.json"
    broken_cfg.write_text(
        json.dumps(
            {
                "connection": {"server": "192.168.1.140\\POL,1433", "database": "PsMCe", "uid": "sa", "password_dpapi": "ENC"},
                "tables": {"client": "CLIENT", "bc_entete": "BCDVCLI", "bc_lignes": "BCDVCLIL"},
                "columns": {"client": {"code": "codcli", "nom": "raisoc", "telephone": "tel", "telephone_2": "gsm", "matricule_fiscal": "matfisc"}},
            }
        ),
        encoding="utf-8",
    )
    repaired = _load_base_config(broken_cfg, ex_missing)
    assert repaired["connection"]["server"] == "192.168.1.140\\POL,1433"
    assert repaired["connection"]["password_dpapi"] == "ENC"
    assert repaired["tables"]["bc_lignes"] == "LIGBCDVCLI"
    assert repaired["columns"]["client"]["telephone"] == "tel1"
    assert repaired["columns"]["client"]["telephone_2"] == "tel2"
    assert repaired["columns"]["client"]["matricule_fiscal"] == "codtva"

    assert repair_erp_config_if_legacy(broken_cfg, ex_missing) is True
    persisted = json.loads(broken_cfg.read_text(encoding="utf-8"))
    assert persisted["connection"]["password_dpapi"] == "ENC"
    assert persisted["tables"]["bc_lignes"] == "LIGBCDVCLI"
    assert persisted["columns"]["client"]["telephone"] == "tel1"
    assert repair_erp_config_if_legacy(broken_cfg, ex_missing) is False


def test_regularisation_transport_bl_apres_livraison_cloture_livre(sav_db_path: Path) -> None:
    """Vérifie que Responsable/Admin peut corriger chauffeur/camion sur BL-SAV- après CLOTURE_LIVRE (avec motif, sans réouverture)."""
    from PySide6.QtWidgets import QApplication

    from models import SAVClient, SAVDocument, SAVReclamation, SAVReclamationLigne, SAVUtilisateur, TypeDocument
    from sav_database import WorkflowError
    from ui.wizard_transition import WizardTransitionStatut

    app = QApplication.instance() or QApplication([])
    assert app is not None

    db = SAVDatabase(sav_db_path)
    resp = db.creer_utilisateur(
        SAVUtilisateur(login="resp.bl", nom_complet="Resp BL", role=RoleUtilisateur.RESPONSABLE_SAV),
        "RespPass!1",
    )
    acc = db.creer_utilisateur(
        SAVUtilisateur(login="acc.bl", nom_complet="Accueil BL", role=RoleUtilisateur.ACCUEIL),
        "AccPass!1",
    )
    rec = db.creer_reclamation(
        SAVReclamation(
            numero_dossier="",
            source_origine=SourceOrigine.CLIENT_ERP,
            mode_intervention=ModeIntervention.RETOUR_USINE,
            client=SAVClient(code_client_erp="CLI-BL", nom_raison_sociale="Client BL", telephone="22000111"),
            lignes=[
                SAVReclamationLigne(
                    type_ligne=TypeLigne.ARTICLE_ERP,
                    code_article_erp="ART-BL",
                    designation="Canapé BL",
                    type_garantie_calcule=TypeGarantie.SOUS_GARANTIE,
                    type_garantie_retenu=TypeGarantie.SOUS_GARANTIE,
                )
            ],
        ),
        utilisateur="acc.bl",
    )
    assert rec.id_reclamation is not None
    for nxt in (StatutDossier.BON_RETOUR_EMIS, StatutDossier.RECU_USINE, StatutDossier.CLOTURE_LIVRE):
        assert rec.id_reclamation is not None
        rec = db.changer_statut(rec.id_reclamation, nxt, "resp.bl", RoleUtilisateur.RESPONSABLE_SAV, rec.row_version)
    assert rec.id_reclamation is not None
    doc_bl = db.creer_document(
        SAVDocument(
            id_reclamation=rec.id_reclamation,
            type_document=TypeDocument.BL_REPARATION,
            numero_document="",
            chauffeur="Ancien Chauffeur",
            camion="111 TU 1111",
        ),
        utilisateur="resp.bl",
    )
    assert doc_bl.id_document is not None

    # Accueil bloqué après CLOTURE_LIVRE
    with pytest.raises(WorkflowError, match="Responsable SAV"):
        db.regulariser_dossier(
            rec.id_reclamation,
            "acc.bl",
            RoleUtilisateur.ACCUEIL,
            rec.row_version,
            motif="Tentative accueil",
            doc_transport_maj={"id_document": doc_bl.id_document, "chauffeur": "Nouveau", "camion": "222 TU 2222"},
        )

    # Responsable SAV sans motif -> bloqué
    with pytest.raises(WorkflowError, match="motif écrit"):
        db.regulariser_dossier(
            rec.id_reclamation,
            "resp.bl",
            RoleUtilisateur.RESPONSABLE_SAV,
            rec.row_version,
            doc_transport_maj={"id_document": doc_bl.id_document, "chauffeur": "Nouveau", "camion": "222 TU 2222"},
        )

    # Responsable SAV avec motif -> corrigé sans incrémenter nb_reouvertures
    rec_maj = db.regulariser_dossier(
        rec.id_reclamation,
        "resp.bl",
        RoleUtilisateur.RESPONSABLE_SAV,
        rec.row_version,
        motif="Correction chauffeur/camion à la livraison",
        doc_transport_maj={"id_document": doc_bl.id_document, "chauffeur": "Sami Chauffeur", "camion": "222 TU 2222"},
    )
    assert rec_maj.nb_reouvertures == 0
    bl_maj = db.get_document_actif(rec.id_reclamation, TypeDocument.BL_REPARATION)
    assert bl_maj is not None and bl_maj.chauffeur == "Sami Chauffeur" and bl_maj.camion == "222 TU 2222"

    # Bouton UI actif pour Responsable SAV mais désactivé pour Accueil
    wiz_resp = WizardTransitionStatut(db, rec_maj, resp.login, resp.role, user=resp)
    wiz_acc = WizardTransitionStatut(db, rec_maj, acc.login, acc.role, user=acc)
    assert wiz_resp.btn_regulariser.isEnabled() is True
    assert wiz_acc.btn_regulariser.isEnabled() is False


def test_saisie_chauffeur_camion_planification_livraison_et_prefill_bl(sav_db_path: Path) -> None:
    """Vérifie la saisie chauffeur/camion à RDV_LIVRAISON_PLANIFIE, le Planning et le pré-remplissage BL-SAV-."""
    from datetime import datetime as _dt, timedelta as _td
    from PySide6.QtWidgets import QApplication

    from mobile_api import _serialize_reclamation_detail
    from models import SAVAgent, SAVClient, SAVReclamation, SAVReclamationLigne, SAVRendezVous, SAVUtilisateur, TypeRdv
    from ui.wizard_transition import WizardTransitionStatut

    app = QApplication.instance() or QApplication([])
    assert app is not None

    db = SAVDatabase(sav_db_path)
    resp = db.creer_utilisateur(
        SAVUtilisateur(login="resp.liv", nom_complet="Resp Liv", role=RoleUtilisateur.RESPONSABLE_SAV),
        "RespPass!1",
    )
    ag = db.creer_agent(SAVAgent(nom_complet="Kamel Dom", profil_technicien="DOMICILE"))
    assert ag.id_agent is not None
    rec = db.creer_reclamation(
        SAVReclamation(
            numero_dossier="",
            source_origine=SourceOrigine.CLIENT_ERP,
            mode_intervention=ModeIntervention.RETOUR_USINE,
            client=SAVClient(code_client_erp="CLI-LIV", nom_raison_sociale="Client Livraison", telephone="22334455"),
            lignes=[
                SAVReclamationLigne(
                    type_ligne=TypeLigne.ARTICLE_ERP,
                    code_article_erp="ART-LIV",
                    designation="Fauteuil Liv",
                    type_garantie_calcule=TypeGarantie.SOUS_GARANTIE,
                    type_garantie_retenu=TypeGarantie.SOUS_GARANTIE,
                )
            ],
        ),
        utilisateur="resp.liv",
    )
    assert rec.id_reclamation is not None
    for nxt in (StatutDossier.BON_RETOUR_EMIS, StatutDossier.RECU_USINE, StatutDossier.REPARE):
        assert rec.id_reclamation is not None
        rec = db.changer_statut(rec.id_reclamation, nxt, "resp.liv", RoleUtilisateur.RESPONSABLE_SAV, rec.row_version)

    assert rec.id_reclamation is not None
    db.planifier_rdv(
        SAVRendezVous(
            id_reclamation=rec.id_reclamation,
            type_rdv=TypeRdv.LIVRAISON,
            date_debut=_dt.now() + _td(hours=2),
            date_fin=_dt.now() + _td(hours=4),
            id_agent=ag.id_agent,
            chauffeur="Hedi Chauffeur",
            camion="200 TU 9090",
        ),
        auto_decaler_conflit=True,
    )
    rec = db.changer_statut(
        rec.id_reclamation, StatutDossier.RDV_LIVRAISON_PLANIFIE, "resp.liv", RoleUtilisateur.RESPONSABLE_SAV, rec.row_version
    )

    plan_rows = db.lister_planning_rdv(type_rdv=TypeRdv.LIVRAISON, camion="200 TU 9090")
    assert len(plan_rows) == 1
    assert plan_rows[0]["chauffeur"] == "Hedi Chauffeur"
    assert plan_rows[0]["camion"] == "200 TU 9090"

    detail = _serialize_reclamation_detail(rec)
    assert detail["chauffeur_prevu"] == "Hedi Chauffeur"
    assert detail["camion_prevu"] == "200 TU 9090"

    wiz = WizardTransitionStatut(db, rec, resp.login, resp.role, user=resp)
    idx_cl = wiz.cmb_cible.findData(StatutDossier.CLOTURE_LIVRE)
    assert idx_cl >= 0
    wiz.cmb_cible.setCurrentIndex(idx_cl)
    assert wiz.txt_bl_chauffeur.currentText() == "Hedi Chauffeur"
    assert wiz.txt_bl_camion.currentText() == "200 TU 9090"


def test_cloture_rapide_bouton_saisie_chauffeur_et_camion(sav_db_path: Path, monkeypatch) -> None:
    """Vérifie que le bouton 'Clôturer & BL-SAV-' permet de saisir/modifier chauffeur et camion avant émission du BL-SAV-."""
    from datetime import datetime as _dt, timedelta as _td
    from PySide6.QtWidgets import QApplication, QDialog

    from models import SAVClient, SAVReclamation, SAVReclamationLigne, SAVRendezVous, SAVUtilisateur, TypeDocument, TypeRdv
    from ui.wizard_transition import WizardTransitionStatut

    app = QApplication.instance() or QApplication([])
    assert app is not None

    db = SAVDatabase(sav_db_path)
    resp = db.creer_utilisateur(
        SAVUtilisateur(login="resp.fast", nom_complet="Resp Fast", role=RoleUtilisateur.RESPONSABLE_SAV),
        "RespPass!1",
    )
    rec = db.creer_reclamation(
        SAVReclamation(
            numero_dossier="",
            source_origine=SourceOrigine.CLIENT_ERP,
            mode_intervention=ModeIntervention.RETOUR_USINE,
            client=SAVClient(code_client_erp="CLI-FAST", nom_raison_sociale="Client Rapide", telephone="22334466"),
            lignes=[
                SAVReclamationLigne(
                    type_ligne=TypeLigne.ARTICLE_ERP,
                    code_article_erp="ART-FAST",
                    designation="Table Rapide",
                    type_garantie_calcule=TypeGarantie.SOUS_GARANTIE,
                    type_garantie_retenu=TypeGarantie.SOUS_GARANTIE,
                )
            ],
        ),
        utilisateur="resp.fast",
    )
    assert rec.id_reclamation is not None
    db.planifier_rdv(
        SAVRendezVous(
            id_reclamation=rec.id_reclamation,
            type_rdv=TypeRdv.LIVRAISON,
            date_debut=_dt.now() + _td(hours=2),
            date_fin=_dt.now() + _td(hours=4),
            chauffeur="Hedi Chauffeur",
            camion="200 TU 9090",
        ),
        auto_decaler_conflit=True,
    )
    rec = db.get_reclamation(rec.id_reclamation)
    assert rec is not None

    wiz = WizardTransitionStatut(db, rec, resp.login, resp.role, user=resp)

    orig_build = wiz._creer_dialogue_cloture_rapide

    def _patched_build(*, ok_rem: bool, msg_rem: str):
        dlg = orig_build(ok_rem=ok_rem, msg_rem=msg_rem)
        assert dlg.cmb_chauffeur.currentText() == "Hedi Chauffeur"
        assert dlg.cmb_camion.currentText() == "200 TU 9090"
        dlg.cmb_chauffeur.setCurrentText("Salah Chauffeur")
        dlg.cmb_camion.setCurrentText("210 TU 5555")
        monkeypatch.setattr(dlg, "exec", lambda: QDialog.DialogCode.Accepted)
        return dlg

    monkeypatch.setattr(wiz, "_creer_dialogue_cloture_rapide", _patched_build)
    monkeypatch.setattr(wiz, "accept", lambda: None)

    wiz._executer_cloture_rapide()

    rec_fin = wiz.reclamation_maj
    assert rec_fin is not None
    assert rec_fin.statut_global == StatutDossier.CLOTURE_LIVRE
    bl_docs = [d for d in rec_fin.documents if d.type_document == TypeDocument.BL_REPARATION]
    assert len(bl_docs) == 1
    assert bl_docs[0].chauffeur == "Salah Chauffeur"
    assert bl_docs[0].camion == "210 TU 5555"


def test_pdf_transport_long_matricule_sans_debordement(tmp_path: Path) -> None:
    """Vérifie que l'affichage d'un chauffeur et matricule camion longs (ex. '8572 TU 170 (IVECO)') génère un PDF valide sans débordement."""
    from datetime import datetime as _dt, timedelta as _td
    from reportlab.pdfbase.pdfmetrics import stringWidth
    from reportlab.lib.units import mm as _mm

    from docs_generator import _wrap_paragraphs, generer_bl_reparation_pdf, generer_bon_retour_pdf
    from models import SAVClient, SAVDocument, SAVReclamation, SAVReclamationLigne, TypeDocument

    rec = SAVReclamation(
        numero_dossier="SAV-2026-9999",
        source_origine=SourceOrigine.CLIENT_ERP,
        mode_intervention=ModeIntervention.RETOUR_USINE,
        numero_bc_erp="24001948",
        magasin_bc_erp="ZAHRA",
        client=SAVClient(code_client_erp="CLI-PDF", nom_raison_sociale="Client PDF Transport", telephone="22334477"),
        lignes=[
            SAVReclamationLigne(
                type_ligne=TypeLigne.ARTICLE_ERP,
                code_article_erp="ART-PDF",
                designation="Salon d'angle",
                type_garantie_calcule=TypeGarantie.SOUS_GARANTIE,
                type_garantie_retenu=TypeGarantie.SOUS_GARANTIE,
            )
        ],
    )
    chauffeur = "Kamel Ben Belguith"
    camion = "8572 TU 170 (IVECO DAILY GRAND VOLUME)"
    col_inner_w = ((180 - 4) / 2 - 8) * _mm
    for line in _wrap_paragraphs(f"Chauffeur : {chauffeur}", "Helvetica-Bold", 8.2, col_inner_w) + _wrap_paragraphs(
        f"Camion : {camion}", "Helvetica-Bold", 8.2, col_inner_w
    ):
        assert stringWidth(line, "Helvetica-Bold", 8.2) <= col_inner_w + 0.5

    doc_br = SAVDocument(
        id_reclamation=1,
        type_document=TypeDocument.BON_RETOUR,
        numero_document="BR-2026-9999",
        chauffeur=chauffeur,
        camion=camion,
        date_retour_previsionnelle=_dt.now() + _td(days=5),
    )
    out_br = tmp_path / "br_long.pdf"
    generer_bon_retour_pdf(rec, doc_br, out_br)
    assert out_br.is_file() and out_br.stat().st_size > 1000

    doc_bl = SAVDocument(
        id_reclamation=1,
        type_document=TypeDocument.BL_REPARATION,
        numero_document="BL-SAV-2026-9999",
        chauffeur=chauffeur,
        camion=camion,
    )
    out_bl = tmp_path / "bl_long.pdf"
    generer_bl_reparation_pdf(rec, doc_bl, out_bl)
    assert out_bl.is_file() and out_bl.stat().st_size > 1000


def test_optimisations_poste_distant_cache_batch_et_wizard_zero_rtt(sav_db_path: Path, monkeypatch) -> None:
    """Vérifie le cache des paramètres/camions, le batch KPI et la suppression des RTT redondants du Wizard."""
    from contextlib import contextmanager
    from PySide6.QtWidgets import QApplication

    from models import SAVAgent, SAVClient, SAVReclamation, SAVReclamationLigne, SAVUtilisateur
    from ui.wizard_transition import WizardTransitionStatut

    app = QApplication.instance() or QApplication([])
    assert app is not None

    db = SAVDatabase(sav_db_path)
    resp = db.creer_utilisateur(
        SAVUtilisateur(login="resp.perf", nom_complet="Resp Perf", role=RoleUtilisateur.RESPONSABLE_SAV),
        "RespPass!1",
    )
    ag = db.creer_agent(SAVAgent(nom_complet="Kamel Perf", profil_technicien="DOMICILE"))
    id_cam = db.ajouter_camion("999 TU 111", "IVECO PERF")
    db.ajouter_chauffeur("Kamel Perf", id_camion_defaut=id_cam)
    db.sauvegarder_info_dossier_polysoft({"nom_societe": "MCE PERF", "taux_fodec": "1.00"})
    db.sauvegarder_entetes_polysoft([{"cod_dep": "DC", "lignes": ["MCE PERF", "ARIANA"]}])
    db.set_parcours_simplifie(True)

    rec = db.creer_reclamation(
        SAVReclamation(
            numero_dossier="",
            source_origine=SourceOrigine.CLIENT_ERP,
            mode_intervention=ModeIntervention.RETOUR_USINE,
            id_agent_affecte=ag.id_agent,
            client=SAVClient(code_client_erp="CLI-PERF", nom_raison_sociale="Client Perf", telephone="22110099"),
            lignes=[
                SAVReclamationLigne(
                    type_ligne=TypeLigne.ARTICLE_ERP,
                    code_article_erp="ART-PERF",
                    designation="Canapé Perf",
                    type_garantie_calcule=TypeGarantie.SOUS_GARANTIE,
                    type_garantie_retenu=TypeGarantie.SOUS_GARANTIE,
                )
            ],
        ),
        utilisateur="resp.perf",
    )
    assert rec.id_reclamation is not None

    # Simule le mode poste distant (`is_turso = True`) pour activer le cache TTL et compter les connexions
    db.is_turso = True
    # Pré-chauffage des caches référentiels + paramètres
    assert db.get_nom_societe_polysoft() == "MCE PERF"
    assert db.get_taux_fodec_dossier() == Decimal("1.00")
    assert db.get_entete_polysoft() == ["MCE PERF", "ARIANA"]
    assert db.est_parcours_simplifie() is True
    assert db.get_camion_defaut_chauffeur("Kamel Perf") == "999 TU 111 (IVECO PERF)"
    _ = db.lister_agents(actifs_seulement=False)
    _ = db.lister_agents(profil="DOMICILE")
    _ = db.lister_agents(profil="USINE")
    _ = db.lister_camions()

    nb_conns = 0
    orig_conn = db._connection

    @contextmanager
    def _counting_conn():
        nonlocal nb_conns
        nb_conns += 1
        with orig_conn() as c:
            yield c

    monkeypatch.setattr(db, "_connection", _counting_conn)

    # 1. Lectures cachées + verrou en mémoire + ouverture complète du Wizard = 0 RTT !
    assert db.get_nom_societe_polysoft() == "MCE PERF"
    assert db.get_taux_fodec_dossier() == Decimal("1.00")
    assert db.get_entete_polysoft() == ["MCE PERF", "ARIANA"]
    assert db.est_parcours_simplifie() is True
    assert db.get_camion_defaut_chauffeur("Kamel Perf") == "999 TU 111 (IVECO PERF)"
    locks = db.statut_verrou_techniciens(rec.id_reclamation, reclamation=rec)
    assert locks["domicile_verrouille"] is False
    wiz = WizardTransitionStatut(db, rec, resp.login, resp.role, user=resp)
    assert wiz.txt_bl_chauffeur.currentText() == "Kamel Perf"
    assert wiz.txt_bl_camion.currentText() == "999 TU 111 (IVECO PERF)"
    assert nb_conns == 0

    # 2. Invalidation du cache lors d'une mise à jour de paramètre
    db.set_parcours_simplifie(False)
    assert db.est_parcours_simplifie() is False

    # 3. calculer_kpis regroupe les 13 requêtes dans 1 seul execute_batch quand disponible
    batch_calls: list[int] = []

    @contextmanager
    def _batch_conn():
        with orig_conn() as raw_c:
            class _BatchProxy:
                def execute(self, sql, params=()):
                    return raw_c.execute(sql, params)

                def execute_batch(self, stmts):
                    batch_calls.append(len(stmts))
                    return [raw_c.execute(s, p) for s, p in stmts]

            yield _BatchProxy()

    monkeypatch.setattr(db, "_connection", _batch_conn)
    kpis = db.calculer_kpis()
    assert kpis["total_dossiers"] == 1
    assert 13 in batch_calls







