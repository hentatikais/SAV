# -*- coding: utf-8 -*-
"""
tests/test_phase1_qa.py — Tests QA Phase 1 : génération PDF (BR- avec signature PNG, BL-SAV-)
et audit statique anti-écriture Polysoft (RG-01 à RG-03).
"""

from __future__ import annotations

import re
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from PIL import Image

from docs_generator import generer_bl_reparation_pdf, generer_bon_retour_pdf, montant_tnd_en_lettres
from models import (
    CanalSaisie,
    ModeIntervention,
    SAVClient,
    SAVDocument,
    SAVLigneChiffrage,
    SAVReclamation,
    SAVReclamationLigne,
    SourceOrigine,
    TypeDocument,
    TypeGarantie,
    TypeLigne,
    TypePrestation,
)


def test_generer_bon_retour_pdf_avec_signature_png(tmp_media_dir: Path) -> None:
    sig_path = tmp_media_dir / "signature_client.png"
    img = Image.new("RGBA", (300, 100), (255, 255, 255, 0))
    img.save(sig_path, format="PNG")

    rec = SAVReclamation(
        id_reclamation=1,
        numero_dossier="SAV-2026-0001",
        source_origine=SourceOrigine.CLIENT_ERP,
        mode_intervention=ModeIntervention.VISITE_DOMICILE,
        client=SAVClient(
            code_client_erp="CLI001",
            nom_raison_sociale="Ben Ali Mohamed",
            telephone="71234567",
            adresse="12 Rue de la Liberté, Tunis",
        ),
        numero_bc_erp="BC2026-0001",
        lignes=[
            SAVReclamationLigne(
                type_ligne=TypeLigne.ARTICLE_ERP,
                code_article_erp="ART-CAN-01",
                designation="Canapé Milano 3 places",
                est_partie_libre=True,
                libelle_partie="Mécanisme relax droit",
                description_panne="Bloqué en position ouverte",
                type_garantie_calcule=TypeGarantie.SOUS_GARANTIE,
                type_garantie_retenu=TypeGarantie.SOUS_GARANTIE,
            )
        ],
    )
    doc_br = SAVDocument(
        id_reclamation=1,
        type_document=TypeDocument.BON_RETOUR,
        numero_document="BR-2026-0001",
        date_retour_previsionnelle=date.today() + timedelta(days=7),
        signature_client_chemin=str(sig_path),
        canal_emission=CanalSaisie.MOBILE_PWA,
    )

    out_br = tmp_media_dir / "BR-2026-0001.pdf"
    generer_bon_retour_pdf(rec, doc_br, out_br)
    assert out_br.exists()
    data = out_br.read_bytes()
    assert data.startswith(b"%PDF-")
    assert len(data) > 1500

    # Test BL de réparation valorisé en TND
    doc_bl = SAVDocument(
        id_reclamation=1,
        type_document=TypeDocument.BL_REPARATION,
        numero_document="BL-SAV-2026-0001",
        droit_timbre=Decimal("1.000"),
        lignes=[
            SAVLigneChiffrage(
                type_prestation=TypePrestation.PIECE,
                designation_prestation="Mécanisme relax 24V",
                quantite=Decimal("1.000"),
                prix_unitaire_ht=Decimal("145.500"),
                taux_tva=Decimal("19.00"),
            )
        ],
    )
    out_bl = tmp_media_dir / "BL-SAV-2026-0001.pdf"
    generer_bl_reparation_pdf(rec, doc_bl, out_bl)
    assert out_bl.exists()
    assert out_bl.read_bytes().startswith(b"%PDF-")


def test_audit_statique_zero_ecriture_polysoft() -> None:
    """Vérifie statiquement que `erp_gateway.py` ne contient aucune requête d'écriture SQL."""
    src = Path("erp_gateway.py").read_text(encoding="utf-8")
    # Retire la définition de la regex de garde-fou elle-même avant inspection
    cleaned = re.sub(r"FORBIDDEN_SQL_RE\s*=.*?\)", "", src, flags=re.DOTALL)
    for forbidden in ("INSERT INTO", "UPDATE ", "DELETE FROM", "CREATE TABLE", "CREATE VIEW", "DROP TABLE", "ALTER TABLE"):
        assert forbidden not in cleaned.upper(), f"Mot-clé SQL interdit trouvé dans erp_gateway.py : {forbidden}"


def test_audit_imports_ui_modules() -> None:
    """Smoke-test d'importation des modules UI PySide6 (sans ouvrir de fenêtre)."""
    import ui.themes
    import ui.windows_native
    import ui.workers
    import ui.wizard_reclamation
    import ui.dialog_saisie_rapide
    import ui.dialog_pdf_preview
    import sav_main

    assert "Segoe UI" in ui.themes.get_stylesheet(dark_mode=False)
    assert "Segoe UI" in ui.themes.get_stylesheet(dark_mode=True)
    assert hasattr(ui.workers, "AsyncWorker")
    assert hasattr(ui.dialog_saisie_rapide, "DialogSaisieRapide")
    assert hasattr(ui.dialog_pdf_preview, "DialogApercuImpressionPDF")
    assert hasattr(sav_main, "SAVMainWindow")


def test_conformite_loi_tunisienne_montant_en_lettres() -> None:
    assert montant_tnd_en_lettres(Decimal("120.000")) == "Cent vingt Dinars et zéro Millime"
    assert montant_tnd_en_lettres(Decimal("1.001")) == "Un Dinar et un Millime"
    assert montant_tnd_en_lettres(Decimal("179.500")) == "Cent soixante-dix-neuf Dinars et cinq cents Millimes"
    assert montant_tnd_en_lettres(Decimal("1250.080")) == "Mille deux cent cinquante Dinars et quatre-vingts Millimes"
