# -*- coding: utf-8 -*-
"""
docs_generator.py — Génération des documents PDF SAV (BR-, BL-SAV-, BE-, DEV-SAV-, QR).

Fonctionnalités :
  - Mise en page A4 professionnelle ReportLab avec retour à la ligne automatique (zéro troncature).
  - Entête société téléchargée depuis Polysoft (`PSDOSSIER` + `ParamMagasin`).
  - Grand encadré dédié « Constat & Description de la Panne » (hauteur dynamique, multi-lignes,
    incluant les pannes par ligne, le diagnostic technique, les constats rapides et le CR terrain).
  - Incrustation automatique de la signature tactile client PNG (`signature_client_chemin`).
  - Formatage monétaire strict en TND (3 décimales, zéro float) et support Unicode FR/AR.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Dict, List, Optional

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib.utils import simpleSplit
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from i18n import get_langue, tr

from models import (
    SAVDocument,
    SAVReclamation,
    StatutRdv,
    TypeDocument,
    TypeGarantie,
    TypeRdv,
    ZERO_TND,
    format_tnd,
    to_tnd,
)

try:
    import arabic_reshaper  # type: ignore
    from bidi.algorithm import get_display  # type: ignore
except ImportError:  # pragma: no cover
    arabic_reshaper = None
    get_display = None


DOC_TITLES = {
    TypeDocument.FICHE_PRISE_EN_CHARGE: "ACCUSÉ DE PRISE EN CHARGE SAV",
    TypeDocument.BON_ENLEVEMENT: "BON D'ENLÈVEMENT SAV",
    TypeDocument.BON_RETOUR: "BON DE RETOUR POUR RÉPARATION",
    TypeDocument.DEVIS_SAV: "DEVIS DE RÉPARATION SAV",
    TypeDocument.BL_REPARATION: "BON DE LIVRAISON DE RÉPARATION",
}

_UNICODE_FONT_CACHE: Optional[tuple[str, str]] = None


def _get_pdf_fonts() -> tuple[str, str]:
    """Enregistre une police TrueType Unicode (FR + Arabe) si disponible, sinon Helvetica."""
    global _UNICODE_FONT_CACHE
    if _UNICODE_FONT_CACHE is not None:
        return _UNICODE_FONT_CACHE
    candidates = [
        (Path(r"C:\Windows\Fonts\arial.ttf"), Path(r"C:\Windows\Fonts\arialbd.ttf")),
        (Path(r"C:\Windows\Fonts\tahoma.ttf"), Path(r"C:\Windows\Fonts\tahomabd.ttf")),
        (Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"), Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")),
    ]
    for reg_p, bold_p in candidates:
        if reg_p.exists():
            try:
                pdfmetrics.registerFont(TTFont("SAVUnicode", str(reg_p)))
                bold_name = "SAVUnicode"
                if bold_p.exists():
                    pdfmetrics.registerFont(TTFont("SAVUnicode-Bold", str(bold_p)))
                    bold_name = "SAVUnicode-Bold"
                _UNICODE_FONT_CACHE = ("SAVUnicode", bold_name)
                return _UNICODE_FONT_CACHE
            except Exception:
                continue
    _UNICODE_FONT_CACHE = ("Helvetica", "Helvetica-Bold")
    return _UNICODE_FONT_CACHE


def _doc_title_for_lang(type_doc: TypeDocument, lang: Optional[str] = None) -> str:
    lg = (lang or get_langue()).strip().lower()
    if lg == "ar":
        return _shape_text(tr(f"doc.{type_doc.value}", "ar"))
    return DOC_TITLES.get(type_doc, "DOCUMENT SAV")

GARANTIE_COLORS = {
    TypeGarantie.SOUS_GARANTIE: colors.HexColor("#15803D"),
    TypeGarantie.HORS_GARANTIE: colors.HexColor("#B45309"),
    TypeGarantie.EXTERNE_PAYANT: colors.HexColor("#B91C1C"),
}


def _shape_text(text: str) -> str:
    """Façonne les chaînes contenant de l'arabe pour un rendu lisible dans ReportLab."""
    if not text:
        return ""
    if arabic_reshaper and get_display and any("\u0600" <= ch <= "\u06FF" for ch in text):
        return get_display(arabic_reshaper.reshape(text))
    return text


def _wrap_paragraphs(text: str, font_name: str, font_size: float, max_width: float) -> List[str]:
    """Découpe un texte potentiellement multi-paragraphes en lignes adaptées à `max_width`."""
    out: List[str] = []
    for raw_para in (text or "").splitlines():
        para = raw_para.strip()
        if not para:
            out.append("")
            continue
        out.extend(simpleSplit(_shape_text(para), font_name, font_size, max_width))
    return out or ["-"]


_UNITES = (
    "zéro", "un", "deux", "trois", "quatre", "cinq", "six", "sept", "huit", "neuf",
    "dix", "onze", "douze", "treize", "quatorze", "quinze", "seize", "dix-sept", "dix-huit", "dix-neuf",
)
_DIZAINES = ("", "dix", "vingt", "trente", "quarante", "cinquante", "soixante", "soixante", "quatre-vingt", "quatre-vingt")


def _int_to_fr(n: int) -> str:
    """Convertit un entier >= 0 en français littéral (sans dépendance externe)."""
    if n < 20:
        return _UNITES[n]
    if n < 100:
        d, u = divmod(n, 10)
        if d in (7, 9):
            u += 10
        base = _DIZAINES[d]
        if u == 0:
            return base + ("s" if d == 8 else "")
        if u in (1, 11) and d in (2, 3, 4, 5, 6, 7):
            return f"{base} et {_UNITES[u]}"
        return f"{base}-{_UNITES[u]}"
    if n < 1000:
        c, r = divmod(n, 100)
        prefix = "cent" if c == 1 else f"{_UNITES[c]} cent"
        if r == 0:
            return prefix + ("s" if c > 1 else "")
        return f"{prefix} {_int_to_fr(r)}"
    if n < 1_000_000:
        m, r = divmod(n, 1000)
        prefix = "mille" if m == 1 else f"{_int_to_fr(m)} mille"
        return prefix if r == 0 else f"{prefix} {_int_to_fr(r)}"
    mi, r = divmod(n, 1_000_000)
    prefix = f"{_int_to_fr(mi)} million" + ("s" if mi > 1 else "")
    return prefix if r == 0 else f"{prefix} {_int_to_fr(r)}"


def montant_tnd_en_lettres(amount: Decimal) -> str:
    """
    Formate un montant `Decimal` en toutes lettres en Dinars Tunisiens et Millimes
    (usage fiscal tunisien — Art. 18 Code de la TVA).
    """
    val = to_tnd(amount)
    total_millimes = int((val * Decimal("1000")).to_integral_value())
    dinars, millimes = divmod(abs(total_millimes), 1000)
    d_lbl = "Dinar" if dinars <= 1 else "Dinars"
    m_lbl = "Millime" if millimes <= 1 else "Millimes"
    txt = f"{_int_to_fr(dinars)} {d_lbl} et {_int_to_fr(millimes)} {m_lbl}"
    return txt[0].upper() + txt[1:]


def _mentions_legales_tunisiennes(type_doc: TypeDocument) -> List[str]:
    """Retourne les mentions obligatoires conformes au droit tunisien (Loi 92-117, Code TVA, Loi 2004-63)."""
    if type_doc == TypeDocument.DEVIS_SAV:
        doc_note = (
            "Devis préalable (Loi n° 92-117 du 07/12/1992) : aucune réparation payante n'est engagée sans "
            "accord écrit du client. Ce devis ne vaut pas facture fiscale (Art. 18 Code de la TVA)."
        )
    elif type_doc == TypeDocument.BL_REPARATION:
        doc_note = (
            "Bon de Livraison de Réparation : la facture fiscale légale est émise par l'ERP Polysoft "
            "(Art. 18 Code de la TVA). La signature client vaut décharge de réception du bien réparé."
        )
    else:
        doc_note = (
            "Prise en charge SAV (Loi n° 92-117 du 07/12/1992 relative à la protection du consommateur) : "
            "document de suivi atelier ne valant pas facture fiscale. Toute intervention hors garantie fait "
            "l'objet d'un devis écrit préalable."
        )
    return [
        doc_note,
        "Protection des données personnelles (Loi organique n° 2004-63 du 27/07/2004 — INPDP) : les coordonnées "
        "recueillies sont utilisées exclusivement pour le traitement et le suivi de votre dossier SAV.",
    ]


def _draw_header(
    c: canvas.Canvas,
    width: float,
    height: float,
    margin_x: float,
    reclamation: SAVReclamation,
    document: SAVDocument,
    nom_societe: str,
    entete_lignes: Optional[List[str]],
) -> float:
    """Dessine le bandeau d'entête et retourne la coordonnée `y` disponible dessous."""
    y = height - 14 * mm
    titre = DOC_TITLES.get(document.type_document, "DOCUMENT SAV")
    content_w = width - 2 * margin_x

    if entete_lignes:
        lines_to_draw = entete_lignes[:5]
        box_h = max(28, 15.8 + len(lines_to_draw) * 3.7 + 1.5) * mm
        c.setFillColor(colors.HexColor("#1E3A5F"))
        c.roundRect(margin_x, y - box_h, content_w, box_h, 3 * mm, fill=1, stroke=0)

        c.setFillColor(colors.white)
        c.setFont("Helvetica-Bold", 13)
        c.drawString(margin_x + 5 * mm, y - 5.8 * mm, _shape_text(nom_societe))
        c.setFont("Helvetica-Bold", 9.5)
        c.setFillColor(colors.HexColor("#BFDBFE"))
        c.drawString(margin_x + 5 * mm, y - 10.4 * mm, titre)

        # Badge numéro document à droite
        c.setFillColor(colors.white)
        c.setFont("Helvetica-Bold", 11)
        c.drawRightString(width - margin_x - 5 * mm, y - 5.8 * mm, f"N° {document.numero_document}  (v{document.version})")
        c.setFont("Helvetica", 8)
        c.drawRightString(
            width - margin_x - 5 * mm,
            y - 10.4 * mm,
            f"Dossier : {reclamation.numero_dossier}  |  Émis le {document.date_emission.strftime('%d/%m/%Y %H:%M')}",
        )

        # Séparateur fin
        c.setStrokeColor(colors.HexColor("#3B82F6"))
        c.setLineWidth(0.5)
        c.line(margin_x + 5 * mm, y - 12.2 * mm, width - margin_x - 5 * mm, y - 12.2 * mm)

        ey = y - 15.8 * mm
        c.setFillColor(colors.HexColor("#F1F5F9"))
        c.setFont("Helvetica", 7.4)
        for line in lines_to_draw:
            c.drawString(margin_x + 5 * mm, ey, _shape_text(line)[:102])
            ey -= 3.7 * mm
        return y - box_h - 6 * mm

    box_h = 20 * mm
    c.setFillColor(colors.HexColor("#1E3A5F"))
    font_reg, font_bold = _get_pdf_fonts()
    titre_eff = _doc_title_for_lang(document.type_document) if get_langue() == "ar" else titre
    c.roundRect(margin_x, y - box_h, content_w, box_h, 3 * mm, fill=1, stroke=0)
    c.setFillColor(colors.white)
    c.setFont(font_bold, 13.5)
    c.drawString(margin_x + 6 * mm, y - 7 * mm, _shape_text(nom_societe))
    c.setFont(font_bold, 9.5)
    c.setFillColor(colors.HexColor("#BFDBFE"))
    c.drawString(margin_x + 6 * mm, y - 13.5 * mm, titre_eff)

    c.setFillColor(colors.white)
    c.setFont(font_bold, 11)
    c.drawRightString(width - margin_x - 6 * mm, y - 7 * mm, f"N° {document.numero_document}  (v{document.version})")
    c.setFont(font_reg, 8.5)
    c.drawRightString(
        width - margin_x - 6 * mm,
        y - 13.5 * mm,
        f"Dossier : {reclamation.numero_dossier}  |  Émis le {document.date_emission.strftime('%d/%m/%Y %H:%M')}",
    )
    return y - box_h - 6 * mm


def _date_enlevement_planifiee_str(reclamation: SAVReclamation) -> str:
    """Extrait le créneau d'enlèvement planifié (privilégie le RDV ENLEVEMENT au statut PLANIFIE)."""
    rdv_enlev = next(
        (
            r
            for r in reversed(reclamation.rendez_vous)
            if r.type_rdv == TypeRdv.ENLEVEMENT and r.statut_rdv == StatutRdv.PLANIFIE
        ),
        next(
            (r for r in reversed(reclamation.rendez_vous) if r.type_rdv == TypeRdv.ENLEVEMENT),
            None,
        ),
    )
    if not rdv_enlev or not rdv_enlev.date_debut:
        return "Non planifié"
    if rdv_enlev.date_fin:
        if rdv_enlev.date_fin.date() == rdv_enlev.date_debut.date():
            return f"{rdv_enlev.date_debut.strftime('%d/%m/%Y %H:%M')} - {rdv_enlev.date_fin.strftime('%H:%M')}"
        return f"{rdv_enlev.date_debut.strftime('%d/%m/%Y %H:%M')} au {rdv_enlev.date_fin.strftime('%d/%m/%Y %H:%M')}"
    return rdv_enlev.date_debut.strftime("%d/%m/%Y à %H:%M")


def generer_document_pdf(
    reclamation: SAVReclamation,
    document: SAVDocument,
    output_path: str | Path,
    nom_societe: str = "SERVICE APRÈS-VENTE (SAV)",
    entete_lignes: Optional[List[str]] = None,
) -> Path:
    """
    Génère un PDF professionnel A4 pour un document SAV (`BR-`, `BL-SAV-`, `BE-`, `DEV-SAV-`).
    Inclut un grand encadré lisible « Constat & Description de la Panne » sans aucune troncature.
    """
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    c = canvas.Canvas(str(out), pagesize=A4)
    width, height = A4
    margin_x = 16 * mm
    content_w = width - 2 * margin_x
    min_y_for_signatures = 74 * mm

    def _new_page() -> float:
        c.showPage()
        return _draw_header(c, width, height, margin_x, reclamation, document, nom_societe, entete_lignes)

    y = _draw_header(c, width, height, margin_x, reclamation, document, nom_societe, entete_lignes)
    c.setFillColor(colors.black)

    # -------------------------------------------------------------------------
    # 1. CARTES INFORMATIONS CLIENT & DOSSIER (2 COLONNES)
    # -------------------------------------------------------------------------
    gap = 4 * mm
    col_w = (content_w - gap) / 2
    card_inner_w = col_w - 8 * mm
    adr_txt = reclamation.adresse_intervention or reclamation.client.adresse or "-"
    adr_lines = _wrap_paragraphs(f"Adresse : {adr_txt}", "Helvetica", 8.5, card_inner_w)

    # Carte gauche : Client (Code TVA si présent, sinon N° CIN — conformité loi tunisienne)
    mf_val = (reclamation.client.matricule_fiscal or "").strip()
    cin_val = (reclamation.client.cin or "").strip()
    if mf_val:
        ident_fisc_str = f"Matricule Fiscal : {mf_val}"
    elif cin_val:
        ident_fisc_str = f"N° CIN : {cin_val}"
    else:
        ident_fisc_str = "N° CIN / MF : Non renseigné"

    # Pré-calcul du wrapping carte droite (évite tout débordement de chauffeur / matricule camion)
    bc_lines = _wrap_paragraphs(
        f"N° BC Polysoft : {reclamation.numero_bc_erp or 'Hors ERP'}  |  Dépôt : {reclamation.magasin_bc_erp or 'Principal'}",
        "Helvetica",
        8.2,
        card_inner_w,
    )
    circ_lines = _wrap_paragraphs(
        f"Circuit : {reclamation.mode_intervention.value.replace('_', ' ')}  |  Priorité : {reclamation.priorite.value}",
        "Helvetica",
        8.2,
        card_inner_w,
    )
    chauf_lines: List[str] = []
    cam_lines: List[str] = []
    if document.type_document in (TypeDocument.BON_RETOUR, TypeDocument.BL_REPARATION, TypeDocument.BON_ENLEVEMENT):
        chauf_lines = _wrap_paragraphs(
            f"Chauffeur : {document.chauffeur or '................'}",
            "Helvetica-Bold",
            8.2,
            card_inner_w,
        )
        cam_lines = _wrap_paragraphs(
            f"Camion : {document.camion or '................'}",
            "Helvetica-Bold",
            8.2,
            card_inner_w,
        )
    has_banner = (document.type_document == TypeDocument.BON_ENLEVEMENT) or bool(document.date_retour_previsionnelle)
    footer_h = 10.5 * mm if has_banner else (7.0 * mm if document.date_validite else 3.0 * mm)
    n_right_lines = len(bc_lines) + len(circ_lines) + len(chauf_lines) + len(cam_lines)
    right_line_h = 4.0 * mm
    left_h = (22 + len(adr_lines[:3]) * 4.2) * mm
    right_h = 10.6 * mm + max(0, n_right_lines - 1) * right_line_h + 2.2 * mm + footer_h
    card_h = max(34 * mm, left_h, right_h)

    c.setFillColor(colors.HexColor("#F8FAFC"))
    c.setStrokeColor(colors.HexColor("#CBD5E1"))
    c.setLineWidth(0.7)
    c.roundRect(margin_x, y - card_h, col_w, card_h, 2 * mm, fill=1, stroke=1)
    c.setFillColor(colors.HexColor("#1E3A5F"))
    c.setFont("Helvetica-Bold", 9.5)
    c.drawString(margin_x + 4 * mm, y - 5.5 * mm, "CLIENT & COORDONNÉES")
    c.setFillColor(colors.black)
    c.setFont("Helvetica-Bold", 9)
    c.drawString(margin_x + 4 * mm, y - 10.8 * mm, _shape_text(reclamation.client.nom_raison_sociale)[:42])
    c.setFont("Helvetica", 8.3)
    c.drawString(margin_x + 4 * mm, y - 15.2 * mm, ident_fisc_str)
    tel_str = reclamation.client.telephone or "-"
    if reclamation.client.telephone_2:
        tel_str += f" / {reclamation.client.telephone_2}"
    c.drawString(margin_x + 4 * mm, y - 19.6 * mm, f"Téléphone : {tel_str}")
    ay = y - 24.0 * mm
    for al in adr_lines[:3]:
        c.drawString(margin_x + 4 * mm, ay, al)
        ay -= 4.2 * mm

    # Carte droite : Dossier, Transport (Chauffeur / Camion) & Délai prévisionnel
    rx = margin_x + col_w + gap
    c.setFillColor(colors.HexColor("#F8FAFC"))
    c.roundRect(rx, y - card_h, col_w, card_h, 2 * mm, fill=1, stroke=1)
    c.setFillColor(colors.HexColor("#1E3A5F"))
    c.setFont("Helvetica-Bold", 9.5)
    c.drawString(rx + 4 * mm, y - 5.5 * mm, "RÉFÉRENCES DOSSIER & TRANSPORT")
    c.setFillColor(colors.black)
    ry = y - 10.6 * mm
    c.setFont("Helvetica", 8.2)
    for ln in bc_lines:
        c.drawString(rx + 4 * mm, ry, ln)
        ry -= right_line_h
    for ln in circ_lines:
        c.drawString(rx + 4 * mm, ry, ln)
        ry -= right_line_h
    if chauf_lines or cam_lines:
        c.setFont("Helvetica-Bold", 8.2)
        for ln in chauf_lines:
            c.drawString(rx + 4 * mm, ry, ln)
            ry -= right_line_h
        for ln in cam_lines:
            c.drawString(rx + 4 * mm, ry, ln)
            ry -= right_line_h

    if document.type_document == TypeDocument.BON_ENLEVEMENT:
        date_enlev_str = _date_enlevement_planifiee_str(reclamation)
        c.setFillColor(colors.HexColor("#DBEAFE"))
        c.setStrokeColor(colors.HexColor("#2563EB"))
        c.roundRect(rx + 3.5 * mm, y - card_h + 2.5 * mm, col_w - 7 * mm, 6.2 * mm, 1.5 * mm, fill=1, stroke=1)
        c.setFillColor(colors.HexColor("#1E40AF"))
        c.setFont("Helvetica-Bold", 8.4)
        c.drawString(
            rx + 5.5 * mm,
            y - card_h + 4.3 * mm,
            f"Enlèvement prévu : {date_enlev_str}",
        )
    elif document.date_retour_previsionnelle:
        c.setFillColor(colors.HexColor("#FEF3C7"))
        c.setStrokeColor(colors.HexColor("#F59E0B"))
        c.roundRect(rx + 3.5 * mm, y - card_h + 2.5 * mm, col_w - 7 * mm, 6.2 * mm, 1.5 * mm, fill=1, stroke=1)
        c.setFillColor(colors.HexColor("#92400E"))
        c.setFont("Helvetica-Bold", 8.8)
        c.drawString(
            rx + 6 * mm,
            y - card_h + 4.3 * mm,
            f"Retour prévisionnel : {document.date_retour_previsionnelle.strftime('%d/%m/%Y')}",
        )
    elif document.date_validite:
        c.setFont("Helvetica-Bold", 8.5)
        c.drawString(rx + 4 * mm, y - 26 * mm, f"Validité devis : {document.date_validite.strftime('%d/%m/%Y')}")

    y -= card_h + 6 * mm

    # -------------------------------------------------------------------------
    # 2. TABLEAU ARTICLES / PARTIES CONCERNÉS (MULTI-LIGNES)
    # -------------------------------------------------------------------------
    c.setFillColor(colors.HexColor("#1E3A5F"))
    c.setFont("Helvetica-Bold", 10)
    c.drawString(margin_x, y, "ARTICLES / PARTIES CONCERNÉS")
    y -= 4.5 * mm

    col_des_w = content_w - 58 * mm
    col_qte_x = margin_x + col_des_w
    col_gar_x = col_qte_x + 18 * mm

    c.setFillColor(colors.HexColor("#E2E8F0"))
    c.setStrokeColor(colors.HexColor("#CBD5E1"))
    c.rect(margin_x, y - 7 * mm, content_w, 7 * mm, fill=1, stroke=1)
    c.setFillColor(colors.HexColor("#0F172A"))
    c.setFont("Helvetica-Bold", 8.5)
    c.drawString(margin_x + 3 * mm, y - 4.8 * mm, "Désignation article / Partie défectueuse")
    c.drawString(col_qte_x + 2 * mm, y - 4.8 * mm, "Qté")
    c.drawString(col_gar_x + 2 * mm, y - 4.8 * mm, "Statut Garantie")
    y -= 7 * mm

    for idx, ligne in enumerate(reclamation.lignes, start=1):
        label = f"{idx}. {ligne.designation}"
        if ligne.code_article_erp:
            label += f" ({ligne.code_article_erp})"
        if ligne.est_partie_libre and ligne.libelle_partie:
            label += f"\nPartie concernée : {ligne.libelle_partie}"
        wrapped_des = _wrap_paragraphs(label, "Helvetica", 8.8, col_des_w - 6 * mm)
        row_h = max(8.5 * mm, (3.8 + len(wrapped_des) * 4.3) * mm)

        if y - row_h < min_y_for_signatures:
            y = _new_page()

        c.setFillColor(colors.white if idx % 2 == 1 else colors.HexColor("#F8FAFC"))
        c.setStrokeColor(colors.HexColor("#CBD5E1"))
        c.rect(margin_x, y - row_h, content_w, row_h, fill=1, stroke=1)

        c.setFillColor(colors.black)
        c.setFont("Helvetica", 8.8)
        ty = y - 4.8 * mm
        for dl in wrapped_des:
            c.drawString(margin_x + 3 * mm, ty, dl)
            ty -= 4.3 * mm

        c.drawString(col_qte_x + 2 * mm, y - 4.8 * mm, f"{ligne.quantite}")
        gar_color = GARANTIE_COLORS.get(ligne.type_garantie_retenu, colors.black)
        c.setFillColor(gar_color)
        c.setFont("Helvetica-Bold", 8.3)
        c.drawString(col_gar_x + 2 * mm, y - 4.8 * mm, ligne.type_garantie_retenu.value.replace("_", " "))
        y -= row_h

    # -------------------------------------------------------------------------
    # 3. GRAND ENCADRÉ LISIBLE : CONSTAT & DESCRIPTION DÉTAILLÉE DE LA PANNE
    # -------------------------------------------------------------------------
    y -= 7 * mm
    constat_blocks: List[str] = []
    for idx, ligne in enumerate(reclamation.lignes, start=1):
        titre_art = ligne.designation + (f" [{ligne.libelle_partie}]" if ligne.est_partie_libre and ligne.libelle_partie else "")
        if ligne.description_panne and ligne.description_panne.strip():
            constat_blocks.append(f"Article {idx} ({titre_art}) — Panne signalée :\n{ligne.description_panne.strip()}")
        if ligne.diagnostic_technique and ligne.diagnostic_technique.strip():
            constat_blocks.append(f"Diagnostic technique :\n{ligne.diagnostic_technique.strip()}")

    if reclamation.rendez_vous:
        last_rdv = reclamation.rendez_vous[-1]
        if last_rdv.constats_rapides:
            constat_blocks.append("Constats rapides terrain : " + " • ".join(last_rdv.constats_rapides))
        if last_rdv.compte_rendu and last_rdv.compte_rendu.strip():
            constat_blocks.append(f"Compte-rendu d'intervention :\n{last_rdv.compte_rendu.strip()}")

    full_constat_text = "\n\n".join(constat_blocks) if constat_blocks else "Aucun constat ou panne détaillé saisi."
    constat_lines = _wrap_paragraphs(full_constat_text, "Helvetica", 9.5, content_w - 10 * mm)

    line_step = 4.8 * mm
    header_bar_h = 7.5 * mm
    min_body_h = 38 * mm  # Grand espace garanti même si le texte est court (ou pour annotation manuscrite)
    needed_body_h = max(min_body_h, (len(constat_lines) * line_step) + 8 * mm)

    if y - (header_bar_h + min_body_h) < min_y_for_signatures:
        y = _new_page()

    # Barre titre de l'encadré Constat & Panne
    c.setFillColor(colors.HexColor("#1E3A5F"))
    c.rect(margin_x, y - header_bar_h, content_w, header_bar_h, fill=1, stroke=0)
    c.setFillColor(colors.white)
    c.setFont("Helvetica-Bold", 9.5)
    c.drawString(margin_x + 4 * mm, y - 5.2 * mm, "CONSTAT & DESCRIPTION DÉTAILLÉE DE LA PANNE")
    y -= header_bar_h

    # Rendu paginé si le texte est très long
    idx_line = 0
    while idx_line < len(constat_lines) or idx_line == 0:
        avail_h = y - min_y_for_signatures
        max_lines_here = max(1, int((avail_h - 6 * mm) / line_step))
        chunk = constat_lines[idx_line : idx_line + max_lines_here]
        is_first_and_only = idx_line == 0 and (idx_line + len(chunk) >= len(constat_lines))
        box_body_h = needed_body_h if is_first_and_only and needed_body_h <= avail_h else max(18 * mm, len(chunk) * line_step + 7 * mm)

        c.setFillColor(colors.HexColor("#FFFFFF"))
        c.setStrokeColor(colors.HexColor("#94A3B8"))
        c.setLineWidth(0.9)
        c.rect(margin_x, y - box_body_h, content_w, box_body_h, fill=1, stroke=1)

        c.setFillColor(colors.HexColor("#0F172A"))
        c.setFont("Helvetica", 9.5)
        cy = y - 5.5 * mm
        for cl in chunk:
            if cl:
                c.drawString(margin_x + 5 * mm, cy, cl)
            cy -= line_step

        y -= box_body_h
        idx_line += len(chunk)
        if idx_line < len(constat_lines):
            y = _new_page()
            c.setFillColor(colors.HexColor("#1E3A5F"))
            c.rect(margin_x, y - header_bar_h, content_w, header_bar_h, fill=1, stroke=0)
            c.setFillColor(colors.white)
            c.setFont("Helvetica-Bold", 9.5)
            c.drawString(margin_x + 4 * mm, y - 5.2 * mm, "CONSTAT & DESCRIPTION DE LA PANNE (SUITE)")
            y -= header_bar_h
        else:
            break

    # -------------------------------------------------------------------------
    # 4. TABLEAU FINANCIER (DEVIS / BL VALORISÉ EN TND)
    # -------------------------------------------------------------------------
    if document.lignes or document.montant_ttc > ZERO_TND:
        y -= 7 * mm
        if y - 35 * mm < min_y_for_signatures:
            y = _new_page()

        c.setFillColor(colors.HexColor("#1E3A5F"))
        c.setFont("Helvetica-Bold", 10)
        c.drawString(margin_x, y, "DÉTAIL FINANCIER (TND)")
        y -= 4.5 * mm

        c.setFillColor(colors.HexColor("#E2E8F0"))
        c.setStrokeColor(colors.HexColor("#CBD5E1"))
        c.rect(margin_x, y - 7 * mm, content_w, 7 * mm, fill=1, stroke=1)
        c.setFillColor(colors.black)
        c.setFont("Helvetica-Bold", 8.5)
        c.drawString(margin_x + 3 * mm, y - 4.8 * mm, "Prestation / Pièce")
        c.drawString(margin_x + 94 * mm, y - 4.8 * mm, "Qté")
        c.drawString(margin_x + 110 * mm, y - 4.8 * mm, "PU HT")
        c.drawString(margin_x + 134 * mm, y - 4.8 * mm, "TVA %")
        c.drawRightString(width - margin_x - 3 * mm, y - 4.8 * mm, "TTC")
        y -= 7 * mm

        c.setFont("Helvetica", 8.5)
        for ch in document.lignes:
            c.setFillColor(colors.white)
            c.rect(margin_x, y - 7 * mm, content_w, 7 * mm, fill=1, stroke=1)
            c.setFillColor(colors.black)
            c.drawString(margin_x + 3 * mm, y - 4.8 * mm, _shape_text(ch.designation_prestation)[:52])
            c.drawString(margin_x + 94 * mm, y - 4.8 * mm, f"{ch.quantite}")
            c.drawString(margin_x + 110 * mm, y - 4.8 * mm, format_tnd(ch.prix_unitaire_ht, with_currency=False))
            c.drawString(margin_x + 134 * mm, y - 4.8 * mm, f"{ch.taux_tva}%")
            c.drawRightString(width - margin_x - 3 * mm, y - 4.8 * mm, format_tnd(ch.montant_ttc))
            y -= 7 * mm

        y -= 5 * mm
        # Ventilation TVA par taux (Art. 18 Code de la TVA tunisien)
        tva_par_taux: Dict[Decimal, Decimal] = {}
        for ch in document.lignes:
            tva_par_taux[ch.taux_tva] = to_tnd(tva_par_taux.get(ch.taux_tva, ZERO_TND) + ch.montant_tva)

        c.setFont("Helvetica", 8.8)
        c.drawRightString(width - margin_x, y, f"Total HT : {format_tnd(document.montant_ht)}")
        y -= 4.5 * mm
        if document.montant_fodec > ZERO_TND:
            c.drawRightString(width - margin_x, y, f"FODEC : {format_tnd(document.montant_fodec)}")
            y -= 4.5 * mm
        if len(tva_par_taux) > 1:
            for taux, mnt_tva in sorted(tva_par_taux.items()):
                c.drawRightString(width - margin_x, y, f"TVA ({taux}%) : {format_tnd(mnt_tva)}")
                y -= 4.3 * mm
        else:
            c.drawRightString(width - margin_x, y, f"Total TVA : {format_tnd(document.montant_tva)}")
            y -= 4.5 * mm
        if document.droit_timbre > ZERO_TND:
            c.drawRightString(width - margin_x, y, f"Droit de timbre fiscal : {format_tnd(document.droit_timbre)}")
            y -= 4.8 * mm
        c.setFont("Helvetica-Bold", 10.8)
        c.drawRightString(width - margin_x, y, f"NET À PAYER TTC : {format_tnd(document.montant_ttc)}")
        y -= 5.5 * mm
        c.setFont("Helvetica-Oblique", 8.3)
        arrete = f"Arrêté le présent document à la somme de : {montant_tnd_en_lettres(document.montant_ttc)}."
        for al in _wrap_paragraphs(arrete, "Helvetica-Oblique", 8.3, content_w):
            c.drawString(margin_x, y, al)
            y -= 4.0 * mm
        if document.type_document == TypeDocument.BL_REPARATION:
            total_paye_dossier = to_tnd(
                sum((d.total_regle for d in reclamation.documents if d.type_document in (TypeDocument.DEVIS_SAV, TypeDocument.BL_REPARATION)), ZERO_TND)
            )
            statut_paie = "SOLDÉ" if total_paye_dossier >= document.montant_ttc else f"Encaissé : {format_tnd(total_paye_dossier)}"
            c.setFont("Helvetica-Bold", 8.5)
            c.drawString(margin_x, y, f"Situation règlement : {statut_paie}")
            y -= 4.2 * mm

    # -------------------------------------------------------------------------
    # 5. MENTIONS LÉGALES TUNISIENNES & ZONE SIGNATURES (BAS DE PAGE)
    # -------------------------------------------------------------------------
    sig_y = 22 * mm
    box_h = 30 * mm
    mentions_y = sig_y + box_h + 4 * mm
    c.setFillColor(colors.HexColor("#475569"))
    c.setFont("Helvetica", 6.8)
    mention_lines: List[str] = []
    for m in _mentions_legales_tunisiennes(document.type_document):
        mention_lines.extend(_wrap_paragraphs(m, "Helvetica", 6.8, content_w))
    my = mentions_y + len(mention_lines) * 3.1 * mm
    for ml in mention_lines:
        c.drawString(margin_x, my, ml)
        my -= 3.1 * mm

    box_w = (content_w - 8 * mm) / 2

    c.setFillColor(colors.HexColor("#F8FAFC"))
    c.setStrokeColor(colors.HexColor("#94A3B8"))
    c.setLineWidth(0.8)
    c.roundRect(margin_x, sig_y, box_w, box_h, 2 * mm, fill=1, stroke=1)
    c.roundRect(margin_x + box_w + 8 * mm, sig_y, box_w, box_h, 2 * mm, fill=1, stroke=1)

    c.setFillColor(colors.HexColor("#1E3A5F"))
    c.setFont("Helvetica-Bold", 8.5)
    c.drawString(margin_x + 4 * mm, sig_y + box_h - 5.5 * mm, "Visa Service SAV / Technicien")
    c.drawString(
        margin_x + box_w + 12 * mm,
        sig_y + box_h - 5.5 * mm,
        "Signature Client (Bon pour accord / décharge)",
    )

    if document.signature_client_chemin:
        sig_path = Path(document.signature_client_chemin)
        if sig_path.exists() and sig_path.is_file():
            c.drawImage(
                str(sig_path),
                margin_x + box_w + 12 * mm,
                sig_y + 2 * mm,
                width=box_w - 8 * mm,
                height=box_h - 9.5 * mm,
                preserveAspectRatio=True,
                mask="auto",
            )

    c.setFont("Helvetica", 7.5)
    c.setFillColor(colors.HexColor("#64748B"))
    c.drawString(
        margin_x,
        12 * mm,
        f"{_shape_text(nom_societe)} — Document {document.numero_document} ({document.canal_emission.value}) — Module SAV.",
    )
    c.save()
    return out


def generer_bon_enlevement_pdf(
    reclamation: SAVReclamation,
    document: SAVDocument,
    output_path: str | Path,
    nom_societe: str = "SERVICE APRÈS-VENTE (SAV)",
    entete_lignes: Optional[List[str]] = None,
) -> Path:
    """Raccourci dédié à l'édition du Bon d'Enlèvement (`BE-`) remis au chauffeur."""
    return generer_document_pdf(
        reclamation, document, output_path, nom_societe=nom_societe, entete_lignes=entete_lignes
    )


def generer_bon_retour_pdf(
    reclamation: SAVReclamation,
    document: SAVDocument,
    output_path: str | Path,
    nom_societe: str = "SERVICE APRÈS-VENTE (SAV)",
    entete_lignes: Optional[List[str]] = None,
) -> Path:
    """Raccourci dédié à l'édition du Bon de Retour pour Réparation (`BR-`)."""
    return generer_document_pdf(
        reclamation, document, output_path, nom_societe=nom_societe, entete_lignes=entete_lignes
    )


def generer_bl_reparation_pdf(
    reclamation: SAVReclamation,
    document: SAVDocument,
    output_path: str | Path,
    nom_societe: str = "SERVICE APRÈS-VENTE (SAV)",
    entete_lignes: Optional[List[str]] = None,
) -> Path:
    """Raccourci dédié à l'édition du Bon de Livraison de Réparation (`BL-SAV-`)."""
    return generer_document_pdf(
        reclamation, document, output_path, nom_societe=nom_societe, entete_lignes=entete_lignes
    )


def generer_etiquette_qr_pdf(
    reclamation: SAVReclamation,
    output_path: str | Path,
) -> Path:
    """
    Génère une étiquette atelier PDF (100x60 mm) contenant le QR Code du `numero_dossier`
    et les informations essentielles pour suivi physique en usine (§8 / Phase 3).
    """
    import tempfile
    import qrcode  # type: ignore

    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    qr = qrcode.QRCode(box_size=6, border=1)
    qr.add_data(reclamation.numero_dossier)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")

    page_w, page_h = 100 * mm, 60 * mm
    c = canvas.Canvas(str(out), pagesize=(page_w, page_h))
    c.setStrokeColor(colors.HexColor("#1E3A5F"))
    c.rect(2 * mm, 2 * mm, page_w - 4 * mm, page_h - 4 * mm, fill=0, stroke=1)

    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
        tmp_path = Path(tmp.name)
    try:
        with tmp_path.open("wb") as f:
            img.save(f)
        c.drawImage(str(tmp_path), 4 * mm, 12 * mm, width=36 * mm, height=36 * mm, preserveAspectRatio=True)
    finally:
        tmp_path.unlink(missing_ok=True)

    x_text = 43 * mm
    c.setFont("Helvetica-Bold", 11)
    c.drawString(x_text, 44 * mm, reclamation.numero_dossier)
    c.setFont("Helvetica", 8)
    c.drawString(x_text, 37 * mm, _shape_text(reclamation.client.nom_raison_sociale)[:26])
    c.drawString(x_text, 31 * mm, f"Tél : {reclamation.client.telephone}")
    if reclamation.lignes:
        l0 = reclamation.lignes[0]
        c.drawString(x_text, 25 * mm, _shape_text(l0.designation)[:26])
        c.setFont("Helvetica-Bold", 8)
        c.drawString(x_text, 19 * mm, l0.type_garantie_retenu.value)
    c.setFont("Helvetica", 7)
    c.drawString(x_text, 8 * mm, f"Priorité : {reclamation.priorite.value} | Statut : {reclamation.statut_global.value}")
    c.save()
    return out


def generer_fiche_visite_pdf(
    reclamation: SAVReclamation,
    output_path: str | Path,
    nom_societe: str = "SERVICE APRÈS-VENTE (SAV)",
    entete_lignes: Optional[List[str]] = None,
    nom_technicien: Optional[str] = None,
    constats_reference: Optional[List[str]] = None,
) -> Path:
    """
    Génère une Fiche d'Intervention / Visite à Domicile SAV (A4) prête à imprimer
    avant le départ du technicien : coordonnées client, articles/pannes déclarées,
    cases à cocher des constats rapides, zone observations terrain, décision et signatures.
    """
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    page_w, page_h = A4
    margin_x = 14 * mm
    usable_w = page_w - 2 * margin_x
    c = canvas.Canvas(str(out), pagesize=A4)
    font_reg, font_bold = _get_pdf_fonts()
    active_lang = get_langue()

    # 1. En-tête société + bandeau titre
    y = page_h - 16 * mm
    c.setFillColor(colors.HexColor("#1E3A5F"))
    c.setFont(font_bold, 14)
    c.drawString(margin_x, y, _shape_text(nom_societe))

    c.setFont(font_reg, 8.5)
    c.setFillColor(colors.HexColor("#334155"))
    y_ent = y - 4.8 * mm
    for line in (entete_lignes or [])[:4]:
        c.drawString(margin_x, y_ent, _shape_text(line)[:75])
        y_ent -= 3.8 * mm

    # Cartouche titre à droite
    box_w = 78 * mm
    box_h = 20 * mm
    box_x = page_w - margin_x - box_w
    box_y = page_h - 32 * mm
    c.setFillColor(colors.HexColor("#EFF6FF"))
    c.setStrokeColor(colors.HexColor("#1E3A5F"))
    c.setLineWidth(1.0)
    c.roundRect(box_x, box_y, box_w, box_h, 2 * mm, fill=1, stroke=1)
    c.setFillColor(colors.HexColor("#1E3A5F"))
    c.setFont(font_bold, 10.5)
    c.drawCentredString(box_x + box_w / 2, box_y + 13.5 * mm, _shape_text(tr("doc.FICHE_VISITE", active_lang)))
    c.setFont("Helvetica-Bold", 9.5)
    c.drawCentredString(box_x + box_w / 2, box_y + 7.5 * mm, f"Dossier : {reclamation.numero_dossier}")
    c.setFont("Helvetica", 8)
    bc_txt = f"N° BC : {reclamation.numero_bc_erp}" if reclamation.numero_bc_erp else "Hors BC ERP"
    c.drawCentredString(box_x + box_w / 2, box_y + 2.8 * mm, f"{bc_txt}  |  Priorité : {reclamation.priorite.value}")

    # 2. Bloc RDV & Technicien + Coordonnées Client
    y = min(y_ent, box_y) - 5 * mm
    rdv_visite = next(
        (r for r in reversed(reclamation.rendez_vous) if r.type_rdv.value == "VISITE"),
        reclamation.rendez_vous[-1] if reclamation.rendez_vous else None,
    )
    date_rdv_txt = (
        rdv_visite.date_debut.strftime("%d/%m/%Y à %H:%M")
        if rdv_visite and rdv_visite.date_debut
        else "À convenir"
    )
    tech_txt = nom_technicien or (f"Agent #{reclamation.id_agent_affecte}" if reclamation.id_agent_affecte else "Non affecté")

    c.setFillColor(colors.HexColor("#F8FAFC"))
    c.setStrokeColor(colors.HexColor("#CBD5E1"))
    c.setLineWidth(0.7)
    info_h = 32 * mm
    c.roundRect(margin_x, y - info_h, usable_w, info_h, 2 * mm, fill=1, stroke=1)

    cli = reclamation.client
    tel_str = cli.telephone + (f" / {cli.telephone_2}" if cli.telephone_2 else "")
    id_fisc = f"MF : {cli.matricule_fiscal}" if cli.matricule_fiscal else (f"CIN : {cli.cin}" if cli.cin else "")
    adresse = reclamation.adresse_intervention or cli.adresse or ""
    if cli.ville and cli.ville.lower() not in adresse.lower():
        adresse = f"{adresse}, {cli.ville}" if adresse else cli.ville

    c.setFillColor(colors.HexColor("#0F172A"))
    c.setFont("Helvetica-Bold", 9)
    c.drawString(margin_x + 3 * mm, y - 5.5 * mm, f"Client : {_shape_text(cli.nom_raison_sociale)}")
    c.setFont("Helvetica", 8.5)
    c.drawString(margin_x + 3 * mm, y - 10.5 * mm, f"Téléphone : {tel_str}" + (f"   |   {id_fisc}" if id_fisc else ""))
    adr_lines = simpleSplit(f"Adresse d'intervention : {_shape_text(adresse)}", "Helvetica", 8.5, usable_w * 0.62)
    y_adr = y - 15.5 * mm
    for al in adr_lines[:2]:
        c.drawString(margin_x + 3 * mm, y_adr, al)
        y_adr -= 4.2 * mm
    bc_detail = reclamation.numero_bc_erp or "Hors BC ERP"
    if reclamation.numero_bc_erp and reclamation.date_bc_erp:
        bc_detail += f" (du {reclamation.date_bc_erp.strftime('%d/%m/%Y')})"
    if reclamation.magasin_bc_erp:
        bc_detail += f"  |  Dépôt : {reclamation.magasin_bc_erp}"
    c.setFont("Helvetica-Bold", 8.5)
    c.setFillColor(colors.HexColor("#1E3A5F"))
    c.drawString(margin_x + 3 * mm, y - 28.5 * mm, f"N° Bon de Commande : {_shape_text(bc_detail)}")
    c.setFillColor(colors.HexColor("#0F172A"))

    # Colonne droite : RDV & Technicien
    x_right = margin_x + usable_w * 0.65
    c.setStrokeColor(colors.HexColor("#CBD5E1"))
    c.line(x_right - 2 * mm, y - 2 * mm, x_right - 2 * mm, y - info_h + 2 * mm)
    c.setFont("Helvetica-Bold", 8.5)
    c.drawString(x_right, y - 6 * mm, "Rendez-vous prévu :")
    c.setFont("Helvetica", 8.5)
    c.drawString(x_right, y - 11 * mm, date_rdv_txt)
    c.setFont("Helvetica-Bold", 8.5)
    c.drawString(x_right, y - 17 * mm, "Technicien :")
    c.setFont("Helvetica", 8.5)
    c.drawString(x_right, y - 22 * mm, _shape_text(tech_txt)[:30])

    # 3. Tableau Articles & Pannes signalées
    y = y - info_h - 6 * mm
    c.setFillColor(colors.HexColor("#1E3A5F"))
    c.setFont("Helvetica-Bold", 9.5)
    c.drawString(margin_x, y, "1. ARTICLES CONCERNÉS & DÉFAUTS SIGNALÉS")
    y -= 4 * mm

    # Entête tableau
    c.setFillColor(colors.HexColor("#1E3A5F"))
    c.rect(margin_x, y - 6 * mm, usable_w, 6 * mm, fill=1, stroke=0)
    c.setFillColor(colors.white)
    c.setFont("Helvetica-Bold", 8)
    c.drawString(margin_x + 2 * mm, y - 4.3 * mm, "Article / Partie")
    c.drawString(margin_x + 76 * mm, y - 4.3 * mm, "Qté")
    c.drawString(margin_x + 88 * mm, y - 4.3 * mm, "Garantie")
    c.drawString(margin_x + 116 * mm, y - 4.3 * mm, "Panne / Défaut déclaré")
    y -= 6 * mm

    c.setFont("Helvetica", 8)
    for idx, lig in enumerate(reclamation.lignes):
        desig = lig.designation + (f" [{lig.libelle_partie}]" if lig.est_partie_libre and lig.libelle_partie else "")
        panne = lig.description_panne or "—"
        desig_lines = simpleSplit(_shape_text(desig), "Helvetica", 8, 70 * mm)
        panne_lines = simpleSplit(_shape_text(panne), "Helvetica", 8, usable_w - 118 * mm)
        nb_lines = max(len(desig_lines), len(panne_lines), 1)
        row_h = max(6.5 * mm, nb_lines * 3.8 * mm + 2.5 * mm)

        if idx % 2 == 1:
            c.setFillColor(colors.HexColor("#F8FAFC"))
            c.rect(margin_x, y - row_h, usable_w, row_h, fill=1, stroke=0)
        c.setStrokeColor(colors.HexColor("#CBD5E1"))
        c.rect(margin_x, y - row_h, usable_w, row_h, fill=0, stroke=1)

        c.setFillColor(colors.HexColor("#0F172A"))
        yy = y - 4.2 * mm
        for dl in desig_lines:
            c.drawString(margin_x + 2 * mm, yy, dl)
            yy -= 3.8 * mm
        c.drawString(margin_x + 76 * mm, y - 4.2 * mm, f"{lig.quantite:.0f}")
        gar_label = "Sous garantie" if lig.type_garantie_retenu == TypeGarantie.SOUS_GARANTIE else "Hors garantie"
        c.drawString(margin_x + 88 * mm, y - 4.2 * mm, gar_label)
        yy = y - 4.2 * mm
        for pl in panne_lines:
            c.drawString(margin_x + 116 * mm, yy, pl)
            yy -= 3.8 * mm
        y -= row_h

    # 3bis. Réclamations et remarques du client (prise en charge initiale sans réception article)
    rem_client = (reclamation.remarques_client or "").strip()
    if rem_client:
        y -= 5 * mm
        c.setFillColor(colors.HexColor("#1E3A5F"))
        c.setFont("Helvetica-Bold", 9.5)
        c.drawString(margin_x, y, "RÉCLAMATIONS & REMARQUES DU CLIENT")
        y -= 3 * mm
        rem_lines = simpleSplit(_shape_text(rem_client), "Helvetica", 8.5, usable_w - 6 * mm)[:5]
        box_rem_h = max(12 * mm, len(rem_lines) * 4.2 * mm + 5 * mm)
        c.setFillColor(colors.HexColor("#FFFBEB"))
        c.setStrokeColor(colors.HexColor("#D97706"))
        c.setLineWidth(0.7)
        c.roundRect(margin_x, y - box_rem_h, usable_w, box_rem_h, 2 * mm, fill=1, stroke=1)
        c.setFillColor(colors.HexColor("#0F172A"))
        c.setFont("Helvetica", 8.5)
        y_rem = y - 5 * mm
        for rl in rem_lines:
            c.drawString(margin_x + 3 * mm, y_rem, rl)
            y_rem -= 4.2 * mm
        y = y - box_rem_h

    # 4. Constats rapides à cocher sur place
    y -= 7 * mm
    c.setFillColor(colors.HexColor("#1E3A5F"))
    c.setFont("Helvetica-Bold", 9.5)
    c.drawString(margin_x, y, "2. CONSTATS SUR PLACE (À COCHER PAR LE TECHNICIEN)")
    y -= 5 * mm

    constats_liste = constats_reference or [
        "Réglage effectué sur place",
        "Retour atelier indispensable",
        "Pièce défectueuse identifiée",
        "Défaut de fabrication confirmé",
        "Défaut d'usage / hors garantie",
        "Client absent / inaccessible",
    ]
    constats_coches = set(rdv_visite.constats_rapides if rdv_visite else [])
    col_w = usable_w / 2
    c.setFont("Helvetica", 8.5)
    for i, lib in enumerate(constats_liste[:10]):
        col = i % 2
        row = i // 2
        cx = margin_x + col * col_w
        cy = y - row * 5.8 * mm
        c.setStrokeColor(colors.HexColor("#334155"))
        c.rect(cx, cy - 1 * mm, 3.6 * mm, 3.6 * mm, fill=0, stroke=1)
        if lib in constats_coches:
            c.setFont("Helvetica-Bold", 9)
            c.drawString(cx + 0.7 * mm, cy - 0.3 * mm, "X")
            c.setFont("Helvetica", 8.5)
        c.setFillColor(colors.HexColor("#0F172A"))
        c.drawString(cx + 5.5 * mm, cy, _shape_text(lib)[:44])

    rows_constats = (min(len(constats_liste), 10) + 1) // 2
    y = y - rows_constats * 5.8 * mm - 5 * mm

    # 5. Observations / Compte-rendu technique terrain
    c.setFillColor(colors.HexColor("#1E3A5F"))
    c.setFont("Helvetica-Bold", 9.5)
    c.drawString(margin_x, y, "3. OBSERVATIONS & COMPTE-RENDU TECHNIQUE")
    y -= 3 * mm

    obs_h = 34 * mm
    c.setStrokeColor(colors.HexColor("#94A3B8"))
    c.setFillColor(colors.white)
    c.roundRect(margin_x, y - obs_h, usable_w, obs_h, 1.5 * mm, fill=1, stroke=1)

    cr_text = (rdv_visite.compte_rendu or "").strip() if rdv_visite else ""
    if cr_text:
        c.setFillColor(colors.HexColor("#0F172A"))
        c.setFont("Helvetica", 8.5)
        yy = y - 5.5 * mm
        for line in simpleSplit(_shape_text(cr_text), "Helvetica", 8.5, usable_w - 6 * mm)[:7]:
            c.drawString(margin_x + 3 * mm, yy, line)
            yy -= 4.3 * mm
    else:
        c.setStrokeColor(colors.HexColor("#E2E8F0"))
        for k in range(1, 5):
            ly = y - k * 6.8 * mm
            c.line(margin_x + 3 * mm, ly, margin_x + usable_w - 3 * mm, ly)

    y = y - obs_h - 6 * mm

    # 6. Décision / Suite à donner
    c.setFillColor(colors.HexColor("#1E3A5F"))
    c.setFont("Helvetica-Bold", 9.5)
    c.drawString(margin_x, y, "4. DÉCISION / SUITE À DONNER")
    y -= 5.5 * mm
    decisions = [
        "Résolu / Réparé sur place (Clôture du dossier)",
        "Retour atelier nécessaire (Bon de Retour BR-)",
        "Devis préalable requis (Hors garantie)",
        "Pièce à commander / Nouvelle visite",
    ]
    c.setFont("Helvetica", 8.5)
    for i, dec in enumerate(decisions):
        col = i % 2
        row = i // 2
        cx = margin_x + col * col_w
        cy = y - row * 5.8 * mm
        c.setStrokeColor(colors.HexColor("#334155"))
        c.rect(cx, cy - 1 * mm, 3.6 * mm, 3.6 * mm, fill=0, stroke=1)
        c.setFillColor(colors.HexColor("#0F172A"))
        c.drawString(cx + 5.5 * mm, cy, dec)

    # 7. Double bloc signatures (bas de page)
    sig_y = 20 * mm
    sig_h = 26 * mm
    sig_w = (usable_w - 6 * mm) / 2

    c.setStrokeColor(colors.HexColor("#94A3B8"))
    c.setFillColor(colors.HexColor("#F8FAFC"))
    c.roundRect(margin_x, sig_y, sig_w, sig_h, 2 * mm, fill=1, stroke=1)
    c.roundRect(margin_x + sig_w + 6 * mm, sig_y, sig_w, sig_h, 2 * mm, fill=1, stroke=1)

    c.setFillColor(colors.HexColor("#1E3A5F"))
    c.setFont("Helvetica-Bold", 8.5)
    c.drawString(margin_x + 3 * mm, sig_y + sig_h - 5 * mm, "Signature & Cachet Technicien")
    c.drawString(margin_x + sig_w + 9 * mm, sig_y + sig_h - 5 * mm, "Signature Client (Bon pour accord)")
    c.setFont("Helvetica", 7.5)
    c.setFillColor(colors.HexColor("#64748B"))
    c.drawString(margin_x + 3 * mm, sig_y + 2.5 * mm, "Date / Heure d'intervention : ____ / ____ / 20____  à ____h____")

    sig_path = rdv_visite.signature_client_chemin if rdv_visite else None
    if sig_path and Path(sig_path).exists():
        c.drawImage(
            sig_path,
            margin_x + sig_w + 10 * mm,
            sig_y + 3 * mm,
            width=sig_w - 8 * mm,
            height=sig_h - 10 * mm,
            preserveAspectRatio=True,
            mask="auto",
        )

    c.setFont("Helvetica", 7.5)
    c.setFillColor(colors.HexColor("#64748B"))
    c.drawString(
        margin_x,
        11 * mm,
        f"{_shape_text(nom_societe)} — Fiche Visite Domicile {reclamation.numero_dossier} — Protection des données (Loi n° 2004-63).",
    )
    c.save()
    return out


def generer_fiche_prise_en_charge_pdf(
    reclamation: SAVReclamation,
    document: SAVDocument,
    output_path: str | Path,
    nom_societe: str = "SERVICE APRÈS-VENTE (SAV)",
    entete_lignes: Optional[List[str]] = None,
) -> Path:
    """
    Génère le document intermédiaire « Accusé / Fiche de Prise en Charge Initiale SAV » (PC-SAV-, A4),
    émis avant la Fiche de Visite lorsque le dossier est créé sans planification immédiate
    (sans technicien domicile ni camion, avec date prédictive uniquement).
    """
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    page_w, page_h = A4
    margin_x = 14 * mm
    usable_w = page_w - 2 * margin_x
    c = canvas.Canvas(str(out), pagesize=A4)
    font_reg, font_bold = _get_pdf_fonts()
    active_lang = get_langue()

    # 1. En-tête société + cartouche titre
    y = page_h - 16 * mm
    c.setFillColor(colors.HexColor("#1E3A5F"))
    c.setFont(font_bold, 14)
    c.drawString(margin_x, y, _shape_text(nom_societe))

    c.setFont(font_reg, 8.5)
    c.setFillColor(colors.HexColor("#334155"))
    y_ent = y - 4.8 * mm
    for line in (entete_lignes or [])[:4]:
        c.drawString(margin_x, y_ent, _shape_text(line)[:75])
        y_ent -= 3.8 * mm

    box_w = 82 * mm
    box_h = 22 * mm
    box_x = page_w - margin_x - box_w
    box_y = page_h - 34 * mm
    c.setFillColor(colors.HexColor("#F0FDF4"))
    c.setStrokeColor(colors.HexColor("#15803D"))
    c.setLineWidth(1.0)
    c.roundRect(box_x, box_y, box_w, box_h, 2 * mm, fill=1, stroke=1)
    c.setFillColor(colors.HexColor("#15803D"))
    c.setFont(font_bold, 10)
    c.drawCentredString(box_x + box_w / 2, box_y + 15.5 * mm, _doc_title_for_lang(TypeDocument.FICHE_PRISE_EN_CHARGE, active_lang))
    c.setFont("Helvetica-Bold", 9)
    c.drawCentredString(box_x + box_w / 2, box_y + 9.5 * mm, f"{document.numero_document}  |  {reclamation.numero_dossier}")
    c.setFont("Helvetica", 8)
    bc_txt = f"N° BC : {reclamation.numero_bc_erp}" if reclamation.numero_bc_erp else "Hors BC ERP"
    c.drawCentredString(box_x + box_w / 2, box_y + 3.5 * mm, f"{bc_txt}  |  Priorité : {reclamation.priorite.value}")

    # 2. Bloc Client & Date prédictive
    y = min(y_ent, box_y) - 6 * mm
    info_h = 32 * mm
    c.setFillColor(colors.HexColor("#F8FAFC"))
    c.setStrokeColor(colors.HexColor("#CBD5E1"))
    c.setLineWidth(0.7)
    c.roundRect(margin_x, y - info_h, usable_w, info_h, 2 * mm, fill=1, stroke=1)

    cli = reclamation.client
    tel_str = cli.telephone + (f" / {cli.telephone_2}" if cli.telephone_2 else "")
    adresse = reclamation.adresse_intervention or cli.adresse or ""
    if cli.ville and cli.ville.lower() not in adresse.lower():
        adresse = f"{adresse}, {cli.ville}" if adresse else cli.ville

    c.setFillColor(colors.HexColor("#0F172A"))
    c.setFont("Helvetica-Bold", 9)
    c.drawString(margin_x + 3 * mm, y - 5.5 * mm, f"Client : {_shape_text(cli.nom_raison_sociale)}")
    c.setFont("Helvetica", 8.5)
    c.drawString(margin_x + 3 * mm, y - 10.5 * mm, f"Téléphone : {tel_str}  |  Canal : {reclamation.canal_reception.value}")
    adr_lines = simpleSplit(f"Adresse : {_shape_text(adresse)}", "Helvetica", 8.5, usable_w * 0.60)
    y_adr = y - 15.5 * mm
    for al in adr_lines[:2]:
        c.drawString(margin_x + 3 * mm, y_adr, al)
        y_adr -= 4.2 * mm
    bc_detail_pc = reclamation.numero_bc_erp or "Hors BC ERP"
    if reclamation.numero_bc_erp and reclamation.date_bc_erp:
        bc_detail_pc += f" (du {reclamation.date_bc_erp.strftime('%d/%m/%Y')})"
    if reclamation.magasin_bc_erp:
        bc_detail_pc += f"  |  Dépôt : {reclamation.magasin_bc_erp}"
    c.setFont("Helvetica-Bold", 8.5)
    c.setFillColor(colors.HexColor("#15803D"))
    c.drawString(margin_x + 3 * mm, y - 28.5 * mm, f"N° Bon de Commande : {_shape_text(bc_detail_pc)}")
    c.setFillColor(colors.HexColor("#0F172A"))

    x_right = margin_x + usable_w * 0.63
    c.setStrokeColor(colors.HexColor("#CBD5E1"))
    c.line(x_right - 2 * mm, y - 2 * mm, x_right - 2 * mm, y - info_h + 2 * mm)
    dt_pred = reclamation.date_visite_predictive or document.date_retour_previsionnelle
    dt_pred_txt = dt_pred.strftime("%d/%m/%Y") if dt_pred else "À convenir"
    c.setFont("Helvetica-Bold", 8.5)
    c.drawString(x_right, y - 6 * mm, "Date prédictive de passage :")
    c.setFont("Helvetica-Bold", 10)
    c.setFillColor(colors.HexColor("#1E3A5F"))
    c.drawString(x_right, y - 11.5 * mm, dt_pred_txt)
    c.setFillColor(colors.HexColor("#475569"))
    c.setFont("Helvetica", 7.8)
    c.drawString(x_right, y - 18 * mm, "Statut : En attente de planification")
    c.drawString(x_right, y - 22.5 * mm, "Technicien / Camion : À affecter")

    # 3. Articles concernés
    y = y - info_h - 6 * mm
    c.setFillColor(colors.HexColor("#1E3A5F"))
    c.setFont("Helvetica-Bold", 9.5)
    c.drawString(margin_x, y, "1. ARTICLES CONCERNÉS")
    y -= 4 * mm
    c.setFillColor(colors.HexColor("#1E3A5F"))
    c.rect(margin_x, y - 6 * mm, usable_w, 6 * mm, fill=1, stroke=0)
    c.setFillColor(colors.white)
    c.setFont("Helvetica-Bold", 8)
    c.drawString(margin_x + 2 * mm, y - 4.3 * mm, "Article")
    c.drawString(margin_x + 110 * mm, y - 4.3 * mm, "Qté")
    c.drawString(margin_x + 128 * mm, y - 4.3 * mm, "Garantie")
    y -= 6 * mm

    c.setFont("Helvetica", 8.5)
    for idx, lig in enumerate(reclamation.lignes):
        desig_lines = simpleSplit(_shape_text(lig.designation), "Helvetica", 8.5, 104 * mm)
        row_h = max(6.5 * mm, len(desig_lines) * 4 * mm + 2.5 * mm)
        if idx % 2 == 1:
            c.setFillColor(colors.HexColor("#F8FAFC"))
            c.rect(margin_x, y - row_h, usable_w, row_h, fill=1, stroke=0)
        c.setStrokeColor(colors.HexColor("#CBD5E1"))
        c.rect(margin_x, y - row_h, usable_w, row_h, fill=0, stroke=1)
        c.setFillColor(colors.HexColor("#0F172A"))
        yy = y - 4.3 * mm
        for dl in desig_lines:
            c.drawString(margin_x + 2 * mm, yy, dl)
            yy -= 4 * mm
        c.drawString(margin_x + 110 * mm, y - 4.3 * mm, f"{lig.quantite:.0f}")
        gar_label = "Sous garantie" if lig.type_garantie_retenu == TypeGarantie.SOUS_GARANTIE else "Hors garantie"
        c.drawString(margin_x + 128 * mm, y - 4.3 * mm, gar_label)
        y -= row_h

    # 4. Réclamations & remarques du client
    y -= 7 * mm
    c.setFillColor(colors.HexColor("#1E3A5F"))
    c.setFont("Helvetica-Bold", 9.5)
    c.drawString(margin_x, y, "2. RÉCLAMATIONS & REMARQUES DU CLIENT")
    y -= 3 * mm
    rem_txt = (reclamation.remarques_client or "").strip() or "Aucune remarque particulière."
    rem_lines = simpleSplit(_shape_text(rem_txt), "Helvetica", 8.5, usable_w - 6 * mm)[:8]
    rem_h = max(22 * mm, len(rem_lines) * 4.5 * mm + 6 * mm)
    c.setFillColor(colors.HexColor("#FFFBEB"))
    c.setStrokeColor(colors.HexColor("#D97706"))
    c.roundRect(margin_x, y - rem_h, usable_w, rem_h, 2 * mm, fill=1, stroke=1)
    c.setFillColor(colors.HexColor("#0F172A"))
    c.setFont("Helvetica", 8.5)
    yy = y - 5.5 * mm
    for rl in rem_lines:
        c.drawString(margin_x + 3 * mm, yy, rl)
        yy -= 4.5 * mm

    # 5. Mention intermédiaire & signatures
    sig_h = 26 * mm
    sig_y = 20 * mm
    sig_w = (usable_w - 6 * mm) / 2
    c.setFont("Helvetica-Oblique", 8)
    c.setFillColor(colors.HexColor("#475569"))
    c.drawString(
        margin_x,
        sig_y + sig_h + 6 * mm,
        "Document intermédiaire de prise en charge — La date définitive et le technicien seront confirmés sur la Fiche de Visite.",
    )
    c.setStrokeColor(colors.HexColor("#94A3B8"))
    c.setFillColor(colors.HexColor("#F8FAFC"))
    c.roundRect(margin_x, sig_y, sig_w, sig_h, 2 * mm, fill=1, stroke=1)
    c.roundRect(margin_x + sig_w + 6 * mm, sig_y, sig_w, sig_h, 2 * mm, fill=1, stroke=1)
    c.setFillColor(colors.HexColor("#1E3A5F"))
    c.setFont("Helvetica-Bold", 8.5)
    c.drawString(margin_x + 3 * mm, sig_y + sig_h - 5 * mm, "Accueil / Service Après-Vente")
    c.drawString(margin_x + sig_w + 9 * mm, sig_y + sig_h - 5 * mm, "Signature Client")

    c.setFont("Helvetica", 7.5)
    c.setFillColor(colors.HexColor("#64748B"))
    c.drawString(
        margin_x,
        11 * mm,
        f"{_shape_text(nom_societe)} — Accusé de Prise en Charge {document.numero_document} — Loi n° 2004-63.",
    )
    c.save()
    return out
