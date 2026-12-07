# -*- coding: utf-8 -*-
"""
tests/test_sav_database.py — Tests Phase 1 de la base SAV indépendante & de la sécurité.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from models import (
    ModeIntervention,
    ModeReglement,
    RoleUtilisateur,
    SAVAgent,
    SAVClient,
    SAVDocument,
    SAVLigneChiffrage,
    SAVPieceJointe,
    SAVReclamation,
    SAVReclamationLigne,
    SAVReglement,
    SAVRendezVous,
    SAVUtilisateur,
    SourceOrigine,
    StatutDossier,
    StatutReglement,
    TypeDocument,
    TypeGarantie,
    TypeLigne,
    TypePieceJointe,
    TypePrestation,
    TypeRdv,
)
from sav_database import OptimisticLockError, SAVDatabase, ScheduleConflictError, WorkflowError
from sav_security import (
    create_access_token,
    decode_access_token,
    dpapi_decrypt,
    dpapi_encrypt,
    verifier_permission,
)


def test_seed_constats_rapides_et_sequences_atomiques_rg33(sav_db_path: Path) -> None:
    db = SAVDatabase(sav_db_path)
    constats = db.lister_constats_rapides()
    assert len(constats) >= 5
    assert any("Mécanisme" in c.libelle for c in constats)

    n1 = db.prochain_numero("BR", id_site=1, annee=2026)
    n2 = db.prochain_numero("BR", id_site=1, annee=2026)
    assert n1 == "BR-2026-0001"
    assert n2 == "BR-2026-0002"


def test_creation_cas_a_b_c_multilignes_ligne_libre_et_doublon_rg17(sav_db_path: Path) -> None:
    db = SAVDatabase(sav_db_path)

    # Cas A : Client ERP + multi-lignes + ligne libre (RG-13, RG-14)
    client_erp = SAVClient(
        code_client_erp="CLI001",
        est_externe=False,
        nom_raison_sociale="Ben Ali Mohamed",
        telephone="71234567",
        adresse="12 Rue de la Liberté, Tunis",
    )
    l1 = SAVReclamationLigne(
        type_ligne=TypeLigne.ARTICLE_ERP,
        code_article_erp="ART-CAN-01",
        designation="Canapé Milano",
        est_partie_libre=True,
        libelle_partie="Mécanisme relax droit",
        type_garantie_calcule=TypeGarantie.SOUS_GARANTIE,
        type_garantie_retenu=TypeGarantie.SOUS_GARANTIE,
    )
    l2 = SAVReclamationLigne(
        type_ligne=TypeLigne.ARTICLE_EXTERNE,
        designation="Pouf autre fournisseur",
        type_garantie_calcule=TypeGarantie.EXTERNE_PAYANT,
        type_garantie_retenu=TypeGarantie.EXTERNE_PAYANT,
    )
    rec = db.creer_reclamation(
        SAVReclamation(
            numero_dossier="",
            source_origine=SourceOrigine.CLIENT_ERP,
            mode_intervention=ModeIntervention.VISITE_DOMICILE,
            client=client_erp,
            lignes=[l1, l2],
        ),
        utilisateur="accueil1",
    )
    assert rec.id_reclamation is not None
    assert rec.numero_dossier.startswith("SAV-")
    assert len(rec.lignes) == 2
    assert rec.lignes[0].est_partie_libre is True
    assert rec.lignes[0].libelle_partie == "Mécanisme relax droit"
    assert len(rec.historique) == 1

    # Détection de doublon non clôturé RG-17
    doublons = db.verifier_doublon_ouvert(code_client_erp="CLI001", code_article_erp="ART-CAN-01")
    assert rec.numero_dossier in doublons


def test_workflow_row_version_rg22_rg24_rg30(sav_db_path: Path) -> None:
    db = SAVDatabase(sav_db_path)
    client = SAVClient(nom_raison_sociale="Client Externe", est_externe=True, telephone="99001122")
    ligne = SAVReclamationLigne(
        type_ligne=TypeLigne.ARTICLE_EXTERNE,
        designation="Fauteuil externe",
        type_garantie_calcule=TypeGarantie.EXTERNE_PAYANT,
        type_garantie_retenu=TypeGarantie.EXTERNE_PAYANT,
    )
    rec = db.creer_reclamation(
        SAVReclamation(
            numero_dossier="",
            source_origine=SourceOrigine.EXTERNE,
            mode_intervention=ModeIntervention.RETOUR_USINE,
            client=client,
            lignes=[ligne],
        ),
        utilisateur="accueil1",
    )
    assert rec.id_reclamation is not None

    # Circuit retour usine : OUVERT -> BON_RETOUR_EMIS -> RECU_USINE -> EN_DIAGNOSTIC -> EN_REPARATION -> REPARE -> RDV_LIVRAISON_PLANIFIE
    for nxt in (
        StatutDossier.BON_RETOUR_EMIS,
        StatutDossier.RECU_USINE,
        StatutDossier.EN_DIAGNOSTIC,
        StatutDossier.EN_REPARATION,
        StatutDossier.REPARE,
        StatutDossier.RDV_LIVRAISON_PLANIFIE,
    ):
        rec = db.changer_statut(
            rec.id_reclamation,
            nxt,
            utilisateur="resp1",
            role=RoleUtilisateur.RESPONSABLE_SAV,
            row_version=rec.row_version,
        )

    # Conflit optimiste `row_version` obsolète
    with pytest.raises(OptimisticLockError):
        db.changer_statut(
            rec.id_reclamation,
            StatutDossier.CLOTURE_LIVRE,
            utilisateur="resp1",
            role=RoleUtilisateur.RESPONSABLE_SAV,
            row_version=rec.row_version - 1,
        )

    # Verrou RG-30 : clôture bloquée tant que payant non soldé
    with pytest.raises(WorkflowError, match="RG-30"):
        db.changer_statut(
            rec.id_reclamation,
            StatutDossier.CLOTURE_LIVRE,
            utilisateur="resp1",
            role=RoleUtilisateur.RESPONSABLE_SAV,
            row_version=rec.row_version,
        )

    # Création devis + règlement soldé (Decimal 3 décimales RG-28, RG-29)
    doc = db.creer_document(
        SAVDocument(
            id_reclamation=rec.id_reclamation,
            type_document=TypeDocument.DEVIS_SAV,
            numero_document="",
            droit_timbre=Decimal("1.000"),
            lignes=[
                SAVLigneChiffrage(
                    type_prestation=TypePrestation.MAIN_OEUVRE,
                    designation_prestation="Réparation complète",
                    quantite=Decimal("1.000"),
                    prix_unitaire_ht=Decimal("100.000"),
                    taux_tva=Decimal("19.00"),
                )
            ],
        ),
        utilisateur="caisse1",
    )
    assert doc.montant_ttc == Decimal("120.000")
    assert doc.id_document is not None

    st_reg = db.enregistrer_reglement(
        SAVReglement(
            id_document=doc.id_document,
            montant=Decimal("120.000"),
            mode_reglement=ModeReglement.ESPECES,
            encaisse_par="caisse1",
        )
    )
    assert st_reg == StatutReglement.SOLDE

    # Clôture désormais autorisée
    rec = db.changer_statut(
        rec.id_reclamation,
        StatutDossier.CLOTURE_LIVRE,
        utilisateur="resp1",
        role=RoleUtilisateur.RESPONSABLE_SAV,
        row_version=rec.row_version,
    )
    assert rec.statut_global == StatutDossier.CLOTURE_LIVRE

    # Réouverture RG-24 : incrémente nb_reouvertures
    rec = db.changer_statut(
        rec.id_reclamation,
        StatutDossier.OUVERT,
        utilisateur="resp1",
        role=RoleUtilisateur.RESPONSABLE_SAV,
        row_version=rec.row_version,
        motif="Client signale un bruit persistant",
    )
    assert rec.statut_global == StatutDossier.OUVERT
    assert rec.nb_reouvertures == 1


def test_rdv_conflit_agenda_rg26_et_pieces_jointes_audio(sav_db_path: Path) -> None:
    db = SAVDatabase(sav_db_path)
    agent = db.creer_agent(SAVAgent(nom_complet="Karim Technicien", specialite="Salon"))
    assert agent.id_agent is not None

    rec = db.creer_reclamation(
        SAVReclamation(
            numero_dossier="",
            source_origine=SourceOrigine.EXTERNE,
            mode_intervention=ModeIntervention.VISITE_DOMICILE,
            client=SAVClient(nom_raison_sociale="Client RDV", est_externe=True),
            lignes=[
                SAVReclamationLigne(
                    type_ligne=TypeLigne.ARTICLE_EXTERNE,
                    designation="Table",
                    type_garantie_calcule=TypeGarantie.EXTERNE_PAYANT,
                    type_garantie_retenu=TypeGarantie.EXTERNE_PAYANT,
                )
            ],
        ),
        utilisateur="accueil1",
    )
    assert rec.id_reclamation is not None

    t0 = datetime(2026, 12, 1, 9, 0, 0)
    db.planifier_rdv(
        SAVRendezVous(
            id_reclamation=rec.id_reclamation,
            type_rdv=TypeRdv.VISITE,
            date_debut=t0,
            date_fin=t0 + timedelta(hours=2),
            id_agent=agent.id_agent,
            constats_rapides=["Mécanisme bloqué / défectueux"],
        )
    )

    # Chevauchement interdit (RG-26)
    with pytest.raises(ScheduleConflictError):
        db.planifier_rdv(
            SAVRendezVous(
                id_reclamation=rec.id_reclamation,
                type_rdv=TypeRdv.VISITE,
                date_debut=t0 + timedelta(hours=1),
                date_fin=t0 + timedelta(hours=3),
                id_agent=agent.id_agent,
            )
        )

    # Archivage pièce jointe AUDIO_CR (chemin disque uniquement)
    pj = db.ajouter_piece_jointe(
        SAVPieceJointe(
            id_reclamation=rec.id_reclamation,
            type_piece=TypePieceJointe.AUDIO_CR,
            chemin_fichier="media/audio/cr_001.webm",
            nom_original="cr_001.webm",
            ajoute_par="tech1",
        )
    )
    assert pj.id_piece_jointe is not None


def test_securite_bcrypt_jwt_rbac_et_dpapi(sav_db_path: Path) -> None:
    db = SAVDatabase(sav_db_path)
    agent = db.creer_agent(SAVAgent(nom_complet="Sami Tech"))
    user = db.creer_utilisateur(
        SAVUtilisateur(
            login="sami",
            nom_complet="Sami Tech",
            role=RoleUtilisateur.TECHNICIEN,
            id_agent=agent.id_agent,
        ),
        "Secret#2026",
    )
    assert db.authentifier_utilisateur("sami", "mauvais") is None
    auth = db.authentifier_utilisateur("sami", "Secret#2026")
    assert auth is not None
    assert auth.id_agent == agent.id_agent

    token = create_access_token(auth, secret_key="test-secret-key-32-bytes-minimum!")
    payload = decode_access_token(token, secret_key="test-secret-key-32-bytes-minimum!")
    assert payload["sub"] == "sami"
    assert payload["role"] == "TECHNICIEN"
    assert payload["id_agent"] == agent.id_agent

    assert verifier_permission(RoleUtilisateur.TECHNICIEN, "rdv:mobile_access") is True
    assert verifier_permission(RoleUtilisateur.TECHNICIEN, "reclamation:annuler") is False
    assert verifier_permission(RoleUtilisateur.ADMIN, "n_importe_quoi") is True

    # Test DPAPI sous Windows
    enc = dpapi_encrypt("mot_de_passe_polysoft_ro")
    assert enc != "mot_de_passe_polysoft_ro"
    assert dpapi_decrypt(enc) == "mot_de_passe_polysoft_ro"
