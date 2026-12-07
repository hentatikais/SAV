# -*- coding: utf-8 -*-
"""
tests/test_models.py — Tests unitaires de Phase 0 sur le contrat partagé `models.py`.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

import pytest

from models import (
    CanalSaisie,
    ModeIntervention,
    ModeReglement,
    RoleUtilisateur,
    SAVClient,
    SAVConstatRapide,
    SAVDocument,
    SAVLigneChiffrage,
    SAVReclamation,
    SAVReclamationLigne,
    SAVReglement,
    SAVRendezVous,
    SourceOrigine,
    StatutDossier,
    StatutReglement,
    STTTranscriptionResult,
    TypeDocument,
    TypeGarantie,
    TypeLigne,
    TypePrestation,
    TypeRdv,
    format_tnd,
    to_tnd,
    verifier_transition,
)


def test_to_tnd_precision_and_float_rejection() -> None:
    assert to_tnd("125.5") == Decimal("125.500")
    assert to_tnd("125,5555") == Decimal("125.556")
    assert to_tnd(Decimal("10")) == Decimal("10.000")
    assert to_tnd(None) == Decimal("0.000")
    assert format_tnd(Decimal("1250.5")) == "1 250,500 TND"

    with pytest.raises(TypeError, match="float"):
        to_tnd(12.5)  # type: ignore[arg-type]


def test_transitions_workflow_rg22_rg24_rg25() -> None:
    ok, _ = verifier_transition(
        StatutDossier.OUVERT,
        StatutDossier.RDV_VISITE_PLANIFIE,
        RoleUtilisateur.ACCUEIL,
    )
    assert ok is True

    # Passage direct RECU_USINE -> RDV_LIVRAISON_PLANIFIE autorisé
    ok, _ = verifier_transition(
        StatutDossier.RECU_USINE,
        StatutDossier.RDV_LIVRAISON_PLANIFIE,
        RoleUtilisateur.RESPONSABLE_SAV,
    )
    assert ok is True

    # Passage direct RDV_VISITE_PLANIFIE -> BON_RETOUR_EMIS autorisé
    ok, _ = verifier_transition(
        StatutDossier.RDV_VISITE_PLANIFIE,
        StatutDossier.BON_RETOUR_EMIS,
        RoleUtilisateur.TECHNICIEN,
    )
    assert ok is True

    # Transition interdite RG-22
    ok, msg = verifier_transition(
        StatutDossier.OUVERT,
        StatutDossier.CLOTURE_LIVRE,
        RoleUtilisateur.ADMIN,
    )
    assert ok is False
    assert "RG-22" in msg

    # Réouverture RG-24 : rôle et motif obligatoires
    ok, _ = verifier_transition(
        StatutDossier.CLOTURE_LIVRE,
        StatutDossier.OUVERT,
        RoleUtilisateur.TECHNICIEN,
        motif="Reprise",
    )
    assert ok is False

    ok, _ = verifier_transition(
        StatutDossier.CLOTURE_LIVRE,
        StatutDossier.OUVERT,
        RoleUtilisateur.RESPONSABLE_SAV,
        motif="",
    )
    assert ok is False

    ok, _ = verifier_transition(
        StatutDossier.CLOTURE_LIVRE,
        StatutDossier.OUVERT,
        RoleUtilisateur.RESPONSABLE_SAV,
        motif="Défaut réapparu après 48h",
    )
    assert ok is True

    # Annulation RG-25 : rôle et motif obligatoires
    ok, _ = verifier_transition(
        StatutDossier.OUVERT,
        StatutDossier.ANNULE,
        RoleUtilisateur.RESPONSABLE_SAV,
        motif="Erreur de saisie",
    )
    assert ok is True


def test_ligne_reclamation_checks() -> None:
    # Article externe obligatoirement EXTERNE_PAYANT
    with pytest.raises(ValueError, match="EXTERNE_PAYANT"):
        SAVReclamationLigne(
            type_ligne=TypeLigne.ARTICLE_EXTERNE,
            designation="Fauteuil autre enseigne",
            type_garantie_calcule=TypeGarantie.EXTERNE_PAYANT,
            type_garantie_retenu=TypeGarantie.SOUS_GARANTIE,
        )

    # Ligne libre exige libelle_partie (RG-14)
    with pytest.raises(ValueError, match="RG-14"):
        SAVReclamationLigne(
            type_ligne=TypeLigne.ARTICLE_ERP,
            code_article_erp="ART-CAN-01",
            designation="Canapé",
            type_garantie_calcule=TypeGarantie.SOUS_GARANTIE,
            type_garantie_retenu=TypeGarantie.SOUS_GARANTIE,
            est_partie_libre=True,
            libelle_partie="   ",
        )

    # Dérogation exige motif et valideur (RG-20)
    with pytest.raises(ValueError, match="RG-20"):
        SAVReclamationLigne(
            type_ligne=TypeLigne.ARTICLE_ERP,
            code_article_erp="ART-CAN-01",
            designation="Canapé",
            type_garantie_calcule=TypeGarantie.HORS_GARANTIE,
            type_garantie_retenu=TypeGarantie.SOUS_GARANTIE,
            derogation=True,
            motif_derogation="Geste commercial",
            derogation_validee_par=None,
        )


def test_document_totaux_reglements_et_verrou_rg30() -> None:
    ligne_mo = SAVLigneChiffrage(
        type_prestation=TypePrestation.MAIN_OEUVRE,
        designation_prestation="Remplacement mécanisme",
        quantite=Decimal("2.000"),
        prix_unitaire_ht=Decimal("50.000"),
        remise_pct=Decimal("10.00"),
        taux_tva=Decimal("19.00"),
    )
    assert ligne_mo.montant_ht_brut == Decimal("100.000")
    assert ligne_mo.montant_ht_net == Decimal("90.000")
    assert ligne_mo.montant_tva == Decimal("17.100")
    assert ligne_mo.montant_ttc == Decimal("107.100")

    doc = SAVDocument(
        id_reclamation=1,
        type_document=TypeDocument.DEVIS_SAV,
        numero_document="DEV-SAV-2026-0001",
        droit_timbre=Decimal("1.000"),
        lignes=[ligne_mo],
    )
    assert doc.montant_ht == Decimal("90.000")
    assert doc.montant_tva == Decimal("17.100")
    assert doc.montant_ttc == Decimal("108.100")
    assert doc.recalculer_statut_reglement() == StatutReglement.NON_PAYE
    assert doc.row_version == 1

    client = SAVClient(nom_raison_sociale="Client Test", est_externe=True)
    ligne = SAVReclamationLigne(
        type_ligne=TypeLigne.ARTICLE_EXTERNE,
        designation="Canapé externe",
        type_garantie_calcule=TypeGarantie.EXTERNE_PAYANT,
        type_garantie_retenu=TypeGarantie.EXTERNE_PAYANT,
    )
    rec = SAVReclamation(
        numero_dossier="SAV-2026-0001",
        source_origine=SourceOrigine.EXTERNE,
        mode_intervention=ModeIntervention.RETOUR_USINE,
        client=client,
        lignes=[ligne],
        documents=[doc],
    )

    # Bloqué par RG-30 tant que non soldé
    ok, msg = rec.peut_remettre_article()
    assert ok is False
    assert "RG-30" in msg

    # Autorisé par dérogation responsable
    ok, _ = rec.peut_remettre_article(derogation_responsable=True)
    assert ok is True

    # Acompte insuffisant
    doc.reglements.append(
        SAVReglement(
            id_document=1,
            montant=Decimal("50.000"),
            mode_reglement=ModeReglement.ESPECES,
            encaisse_par="CAISSE1",
        )
    )
    assert doc.recalculer_statut_reglement() == StatutReglement.ACOMPTE
    assert doc.reste_a_payer == Decimal("58.100")
    assert rec.peut_remettre_article()[0] is False

    # Solde complet
    doc.reglements.append(
        SAVReglement(
            id_document=1,
            montant=Decimal("58.100"),
            mode_reglement=ModeReglement.CARTE,
            encaisse_par="CAISSE1",
        )
    )
    assert doc.recalculer_statut_reglement() == StatutReglement.SOLDE
    assert doc.reste_a_payer == Decimal("0.000")
    assert rec.peut_remettre_article()[0] is True


def test_rdv_constats_rapides_et_transcription_stt() -> None:
    constat = SAVConstatRapide(libelle="  Mécanisme bloqué  ", ordre=1)
    assert constat.libelle == "Mécanisme bloqué"

    rdv = SAVRendezVous(
        id_reclamation=1,
        type_rdv=TypeRdv.VISITE,
        date_debut=datetime.now(),
        constats_rapides=[constat.libelle, "Pièce à commander"],
    )
    stt = STTTranscriptionResult(
        texte_brut="el mecanisme mbloki lezem retour usine",
        texte_propre="Le mécanisme est bloqué, retour en usine nécessaire.",
        chemin_audio="media/audio/cr_1.webm",
        langue_detectee="ar",
        duree_secondes=Decimal("18.4"),
    )
    rdv.appliquer_transcription(stt)
    assert rdv.canal_saisie == CanalSaisie.MOBILE_PWA
    assert rdv.compte_rendu_transcription_brute == stt.texte_brut
    assert "Mécanisme bloqué" in rdv.synthetiser_compte_rendu()
    assert "retour en usine" in rdv.synthetiser_compte_rendu()


def test_fodec_tunisien_assiette_tva() -> None:
    ligne = SAVLigneChiffrage(
        type_prestation=TypePrestation.MAIN_OEUVRE,
        designation_prestation="Réparation atelier",
        quantite=Decimal("1.000"),
        prix_unitaire_ht=Decimal("100.000"),
        taux_fodec=Decimal("1.00"),
        taux_tva=Decimal("19.00"),
    )
    assert ligne.montant_ht_net == Decimal("100.000")
    assert ligne.montant_fodec == Decimal("1.000")
    # En Tunisie, TVA = (HT + FODEC) * 19% = 101.000 * 0.19 = 19.190
    assert ligne.montant_tva == Decimal("19.190")
    assert ligne.montant_ttc == Decimal("120.190")

    doc = SAVDocument(
        id_reclamation=1,
        type_document=TypeDocument.DEVIS_SAV,
        numero_document="DEV-SAV-2026-0099",
        droit_timbre=Decimal("1.000"),
        lignes=[ligne],
    )
    assert doc.montant_fodec == Decimal("1.000")
    assert doc.montant_tva == Decimal("19.190")
    assert doc.montant_ttc == Decimal("121.190")
