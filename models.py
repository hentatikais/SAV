# -*- coding: utf-8 -*-
"""
models.py (v2.2) — Contrats de données partagés, Énumérations, Règles métier,
Calculs TND & Contrats Mobile/STT (Phase 0).

Ce module est la source unique de vérité (Single Source of Truth) partagée entre tous les
sous-agents du Swarm Antigravity :
  - Agent ERP Gateway (lecture seule Polysoft) -> renvoie les ERP*DTO
  - Agent Base SAV (SQLite / SQL Server / PostgreSQL) -> persiste les entités SAV*
  - Agent UI PySide6 -> consomme et affiche les entités SAV* et ERP*DTO
  - Agent Documents / PDF -> édite les bons et devis à partir de SAVReclamation & SAVDocument
  - Agent Mobile API & PWA (Tailscale + STT faster-whisper local) -> consomme SAVRendezVous,
    SAVConstatRapide, STTTranscriptionResult et SAVDocument

Conventions impératives (Cahier des Charges v2.2) :
  - Tous les montants financiers sont en `Decimal` arrondis au millime (DECIMAL(15, 3), TND).
  - Aucun `float` n'est autorisé pour les prix, remises, TVA ou règlements (RG-28).
  - Les transitions de statuts sont strictement contrôlées par `TRANSITIONS_AUTORISEES` (RG-22).
  - Encodage Unicode intégral (français / arabe) pour tous les champs texte.
  - Fichiers médias (photos, mémos vocaux AUDIO_CR, signatures PNG) stockés sur disque uniquement.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP, InvalidOperation
from enum import Enum
from typing import Dict, List, Optional, Set, Tuple, Union


# =============================================================================
# 1. UTILITAIRES FINANCIERS — DINAR TUNISIEN (3 DÉCIMALES / MILLIMES - RG-28)
# =============================================================================

MILLIME = Decimal("0.001")
ZERO_TND = Decimal("0.000")
CENT = Decimal("100")

MoneyLike = Union[Decimal, int, str]


def to_tnd(value: Optional[MoneyLike]) -> Decimal:
    """
    Convertit une valeur en Decimal arrondi au millime (0.001 TND, ROUND_HALF_UP).
    Rejette les float pour prévenir toute dérive binaire (RG-28).
    """
    if value is None:
        return ZERO_TND
    if isinstance(value, float):
        raise TypeError(
            "Les valeurs de type float sont interdites pour les montants TND (RG-28). "
            "Utilisez Decimal ou str (ex: Decimal('125.500') ou '125.500')."
        )
    try:
        if isinstance(value, Decimal):
            dec = value
        elif isinstance(value, int):
            dec = Decimal(value)
        else:
            dec = Decimal(value.strip().replace(",", "."))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"Montant TND invalide : {value!r}") from exc
    return dec.quantize(MILLIME, rounding=ROUND_HALF_UP)


def to_decimal(value: Optional[MoneyLike], precision: str = "0.001") -> Decimal:
    """Convertit une quantité, durée ou pourcentage en Decimal sécurisé."""
    if value is None:
        return Decimal("0").quantize(Decimal(precision))
    if isinstance(value, float):
        value = str(value)
    try:
        if isinstance(value, Decimal):
            dec = value
        elif isinstance(value, int):
            dec = Decimal(value)
        else:
            dec = Decimal(value.strip().replace(",", "."))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"Valeur décimale invalide : {value!r}") from exc
    return dec.quantize(Decimal(precision), rounding=ROUND_HALF_UP)


def format_tnd(amount: Decimal, with_currency: bool = True) -> str:
    """Formate un montant Decimal au format tunisien lisible (ex: '1 250,500 TND')."""
    val = to_tnd(amount)
    formatted = f"{val:,.3f}".replace(",", " ").replace(".", ",")
    return f"{formatted} TND" if with_currency else formatted


# =============================================================================
# 2. ÉNUMÉRATIONS MÉTIER (RÉFÉRENTIEL COMMUN)
# =============================================================================

class SourceOrigine(str, Enum):
    CLIENT_ERP = "CLIENT_ERP"   # Cas A : recherche par fiche client Polysoft
    BC_ERP = "BC_ERP"           # Cas B : recherche directe par Bon de Commande Polysoft
    EXTERNE = "EXTERNE"         # Cas C : client et/ou article hors-ERP


class TypeLigne(str, Enum):
    ARTICLE_ERP = "ARTICLE_ERP"
    ARTICLE_EXTERNE = "ARTICLE_EXTERNE"


class TypeGarantie(str, Enum):
    SOUS_GARANTIE = "SOUS_GARANTIE"     # Gratuit (article ERP dans délai + cause couverte)
    HORS_GARANTIE = "HORS_GARANTIE"     # Payant (article ERP hors délai ou cause exclue)
    EXTERNE_PAYANT = "EXTERNE_PAYANT"   # Obligatoirement payant (autre fournisseur)


class ModeIntervention(str, Enum):
    VISITE_DOMICILE = "VISITE_DOMICILE"
    RETOUR_USINE = "RETOUR_USINE"


class CanalReception(str, Enum):
    MAGASIN = "MAGASIN"
    TELEPHONE = "TELEPHONE"
    WHATSAPP = "WHATSAPP"
    EMAIL = "EMAIL"
    AUTRE = "AUTRE"


class CanalSaisie(str, Enum):
    """Identifie si un compte-rendu ou un document a été saisi au bureau ou sur smartphone terrain."""
    DESKTOP = "DESKTOP"
    MOBILE_PWA = "MOBILE_PWA"


class Priorite(str, Enum):
    NORMALE = "NORMALE"
    URGENTE = "URGENTE"


class StatutDossier(str, Enum):
    OUVERT = "OUVERT"
    PRISE_EN_CHARGE = "PRISE_EN_CHARGE"
    RDV_VISITE_PLANIFIE = "RDV_VISITE_PLANIFIE"
    VISITE_EFFECTUEE = "VISITE_EFFECTUEE"
    ENLEVEMENT_PLANIFIE = "ENLEVEMENT_PLANIFIE"
    BON_RETOUR_EMIS = "BON_RETOUR_EMIS"
    RECU_USINE = "RECU_USINE"
    EN_DIAGNOSTIC = "EN_DIAGNOSTIC"
    ATTENTE_ACCORD_DEVIS = "ATTENTE_ACCORD_DEVIS"
    EN_REPARATION = "EN_REPARATION"
    ATTENTE_PIECES = "ATTENTE_PIECES"
    REPARE = "REPARE"
    RDV_LIVRAISON_PLANIFIE = "RDV_LIVRAISON_PLANIFIE"
    RESTITUTION_SANS_REPARATION = "RESTITUTION_SANS_REPARATION"
    IRREPARABLE = "IRREPARABLE"
    CLOTURE_LIVRE = "CLOTURE_LIVRE"
    ANNULE = "ANNULE"


class TypeRdv(str, Enum):
    VISITE = "VISITE"
    ENLEVEMENT = "ENLEVEMENT"
    LIVRAISON = "LIVRAISON"


class StatutRdv(str, Enum):
    PLANIFIE = "PLANIFIE"
    REALISE = "REALISE"
    REPORTE = "REPORTE"
    CLIENT_ABSENT = "CLIENT_ABSENT"
    ANNULE = "ANNULE"


class TypeDocument(str, Enum):
    FICHE_PRISE_EN_CHARGE = "FICHE_PRISE_EN_CHARGE"  # Préfixe PC-SAV- (document intermédiaire avant Fiche Visite)
    BON_ENLEVEMENT = "BON_ENLEVEMENT"   # Préfixe BE-
    BON_RETOUR = "BON_RETOUR"           # Préfixe BR-
    DEVIS_SAV = "DEVIS_SAV"             # Préfixe DEV-SAV-
    BL_REPARATION = "BL_REPARATION"     # Préfixe BL-SAV-


DOCUMENT_PREFIXES: Dict[TypeDocument, str] = {
    TypeDocument.FICHE_PRISE_EN_CHARGE: "PC-SAV",
    TypeDocument.BON_ENLEVEMENT: "BE",
    TypeDocument.BON_RETOUR: "BR",
    TypeDocument.DEVIS_SAV: "DEV-SAV",
    TypeDocument.BL_REPARATION: "BL-SAV",
}


class StatutDocument(str, Enum):
    EMIS = "EMIS"
    ACCEPTE = "ACCEPTE"
    REFUSE = "REFUSE"
    EXPIRE = "EXPIRE"
    ANNULE = "ANNULE"


class StatutReglement(str, Enum):
    NON_PAYE = "NON_PAYE"
    ACOMPTE = "ACOMPTE"
    SOLDE = "SOLDE"
    SANS_OBJET = "SANS_OBJET"


class TypePrestation(str, Enum):
    PIECE = "PIECE"
    MAIN_OEUVRE = "MAIN_OEUVRE"
    DEPLACEMENT = "DEPLACEMENT"
    TRANSPORT = "TRANSPORT"
    AUTRE = "AUTRE"


class ModeReglement(str, Enum):
    ESPECES = "ESPECES"
    CHEQUE = "CHEQUE"
    CARTE = "CARTE"
    VIREMENT = "VIREMENT"
    AUTRE = "AUTRE"


class TypeAgent(str, Enum):
    INTERNE = "INTERNE"
    PRESTATAIRE = "PRESTATAIRE"


class RoleUtilisateur(str, Enum):
    ACCUEIL = "ACCUEIL"
    TECHNICIEN = "TECHNICIEN"
    RESPONSABLE_SAV = "RESPONSABLE_SAV"
    CAISSE = "CAISSE"
    ADMIN = "ADMIN"


class TypePieceJointe(str, Enum):
    PHOTO_DEFAUT = "PHOTO_DEFAUT"
    PHOTO_RECEPTION = "PHOTO_RECEPTION"
    PHOTO_APRES = "PHOTO_APRES"
    AUDIO_CR = "AUDIO_CR"                 # Mémo vocal terrain archivé (Option B faster-whisper)
    SIGNATURE_CLIENT = "SIGNATURE_CLIENT" # Signature tactile PNG (visite / bon de retour)
    PREUVE_ACHAT = "PREUVE_ACHAT"
    AUTRE = "AUTRE"


# =============================================================================
# 3. MACHINE À ÉTATS & MATRICE DE TRANSITIONS (RG-22, RG-24, RG-25)
# =============================================================================

STATUTS_FINAUX: Set[StatutDossier] = {
    StatutDossier.CLOTURE_LIVRE,
    StatutDossier.ANNULE,
}

# Étapes intermédiaires masquées dans le wizard lorsque le mode « Parcours simplifié » est activé
STATUTS_MASQUES_PARCOURS_SIMPLIFIE: Set[StatutDossier] = {
    StatutDossier.ENLEVEMENT_PLANIFIE,
    StatutDossier.VISITE_EFFECTUEE,
    StatutDossier.EN_DIAGNOSTIC,
    StatutDossier.EN_REPARATION,
    StatutDossier.ATTENTE_PIECES,
    StatutDossier.REPARE,
}

TRANSITIONS_AUTORISEES: Dict[StatutDossier, List[StatutDossier]] = {
    StatutDossier.OUVERT: [
        StatutDossier.RDV_VISITE_PLANIFIE,
        StatutDossier.ENLEVEMENT_PLANIFIE,
        StatutDossier.BON_RETOUR_EMIS,
        StatutDossier.ANNULE,
    ],
    StatutDossier.PRISE_EN_CHARGE: [
        StatutDossier.RDV_VISITE_PLANIFIE,
        StatutDossier.ENLEVEMENT_PLANIFIE,
        StatutDossier.BON_RETOUR_EMIS,
        StatutDossier.ANNULE,
    ],
    StatutDossier.RDV_VISITE_PLANIFIE: [
        StatutDossier.VISITE_EFFECTUEE,
        StatutDossier.BON_RETOUR_EMIS,
        StatutDossier.ATTENTE_ACCORD_DEVIS,
        StatutDossier.CLOTURE_LIVRE,
        StatutDossier.RDV_VISITE_PLANIFIE,  # Report de RDV
        StatutDossier.ANNULE,
    ],
    StatutDossier.VISITE_EFFECTUEE: [
        StatutDossier.CLOTURE_LIVRE,
        StatutDossier.ENLEVEMENT_PLANIFIE,
        StatutDossier.BON_RETOUR_EMIS,
        StatutDossier.ATTENTE_ACCORD_DEVIS,
    ],
    StatutDossier.ENLEVEMENT_PLANIFIE: [
        StatutDossier.BON_RETOUR_EMIS,
        StatutDossier.RECU_USINE,
        StatutDossier.ANNULE,
    ],
    StatutDossier.BON_RETOUR_EMIS: [
        StatutDossier.RECU_USINE,
        StatutDossier.ANNULE,
    ],
    StatutDossier.RECU_USINE: [
        StatutDossier.EN_DIAGNOSTIC,
        StatutDossier.ATTENTE_ACCORD_DEVIS,
        StatutDossier.REPARE,
        StatutDossier.RDV_LIVRAISON_PLANIFIE,
        StatutDossier.CLOTURE_LIVRE,
    ],
    StatutDossier.EN_DIAGNOSTIC: [
        StatutDossier.ATTENTE_ACCORD_DEVIS,
        StatutDossier.EN_REPARATION,
        StatutDossier.IRREPARABLE,
    ],
    StatutDossier.ATTENTE_ACCORD_DEVIS: [
        StatutDossier.EN_REPARATION,                # Devis accepté (réparation sur place ou déjà en atelier)
        StatutDossier.ENLEVEMENT_PLANIFIE,          # Devis accepté -> enlèvement camion vers usine (BE-)
        StatutDossier.BON_RETOUR_EMIS,              # Devis accepté -> retour usine immédiat (BR-)
        StatutDossier.RDV_LIVRAISON_PLANIFIE,       # Devis accepté -> livraison directe (mode simplifié)
        StatutDossier.CLOTURE_LIVRE,                # Devis accepté + soldé RG-30 -> clôture directe (mode simplifié)
        StatutDossier.RESTITUTION_SANS_REPARATION,  # Devis refusé / expiré
    ],
    StatutDossier.EN_REPARATION: [
        StatutDossier.ATTENTE_PIECES,
        StatutDossier.REPARE,
        StatutDossier.ENLEVEMENT_PLANIFIE,          # Non-conformité sur place -> enlèvement camion vers usine (BE-)
        StatutDossier.BON_RETOUR_EMIS,              # Non-conformité sur place -> retour usine immédiat (BR-)
    ],
    StatutDossier.ATTENTE_PIECES: [
        StatutDossier.EN_REPARATION,
    ],
    StatutDossier.REPARE: [
        StatutDossier.RDV_LIVRAISON_PLANIFIE,
        StatutDossier.CLOTURE_LIVRE,
    ],
    StatutDossier.RDV_LIVRAISON_PLANIFIE: [
        StatutDossier.CLOTURE_LIVRE,
        StatutDossier.RDV_LIVRAISON_PLANIFIE,  # Report de livraison (ex: client absent)
        StatutDossier.PRISE_EN_CHARGE,         # Livraison non conforme -> redémarrage du circuit SAV
        StatutDossier.OUVERT,                  # Alias rétrocompatible
    ],
    StatutDossier.RESTITUTION_SANS_REPARATION: [
        StatutDossier.CLOTURE_LIVRE,
    ],
    StatutDossier.IRREPARABLE: [
        StatutDossier.CLOTURE_LIVRE,
    ],
    StatutDossier.CLOTURE_LIVRE: [],
    StatutDossier.ANNULE: [],
}

ROLES_REOUVERTURE: Set[RoleUtilisateur] = {
    RoleUtilisateur.RESPONSABLE_SAV,
    RoleUtilisateur.ADMIN,
}

ROLES_DEROGATION: Set[RoleUtilisateur] = {
    RoleUtilisateur.RESPONSABLE_SAV,
    RoleUtilisateur.ADMIN,
}


def verifier_transition(
    statut_actuel: StatutDossier,
    nouveau_statut: StatutDossier,
    role: RoleUtilisateur,
    motif: Optional[str] = None,
    *,
    autorise_reouverture: Optional[bool] = None,
    autorise_annulation: Optional[bool] = None,
) -> Tuple[bool, str]:
    """
    Valide une transition de statut selon RG-22, RG-24 (réouverture) et RG-25 (annulation).
    Retourne `(autorise: bool, message: str)`.
    """
    # Cas spécial RG-24 : réouverture d'un dossier clôturé
    if statut_actuel == StatutDossier.CLOTURE_LIVRE and nouveau_statut in (
        StatutDossier.PRISE_EN_CHARGE,
        StatutDossier.OUVERT,
    ):
        peut_reouvrir = (role in ROLES_REOUVERTURE) if autorise_reouverture is None else autorise_reouverture
        if not peut_reouvrir:
            return False, "Seul un Responsable SAV ou Administrateur peut rouvrir un dossier clôturé (RG-24)."
        if not motif or not motif.strip():
            return False, "Un motif écrit est obligatoire pour rouvrir un dossier clôturé (RG-24)."
        return True, "Réouverture autorisée."

    # Cas spécial RG-25 : annulation avec motif obligatoire
    if nouveau_statut == StatutDossier.ANNULE:
        peut_annuler = (role in ROLES_REOUVERTURE) if autorise_annulation is None else autorise_annulation
        if not peut_annuler:
            return False, "Seul un Responsable SAV ou Administrateur peut annuler un dossier (RG-25)."
        if not motif or not motif.strip():
            return False, "Un motif écrit est obligatoire pour annuler un dossier (RG-25)."

    # Cas spécial non-conformité en cours de réparation sur place -> retour usine obligatoire
    if (
        statut_actuel == StatutDossier.EN_REPARATION
        and nouveau_statut in (StatutDossier.ENLEVEMENT_PLANIFIE, StatutDossier.BON_RETOUR_EMIS)
    ):
        if not motif or not motif.strip():
            return (
                False,
                "Un motif écrit (ex : non-conformité réparation sur place) est obligatoire "
                "pour renvoyer l'article à l'usine depuis EN_REPARATION.",
            )

    suivants = TRANSITIONS_AUTORISEES.get(statut_actuel, [])
    if nouveau_statut not in suivants:
        return False, f"Transition interdite : {statut_actuel.value} -> {nouveau_statut.value} (RG-22)."

    return True, "Transition valide."


# -----------------------------------------------------------------------------
# Règle d'émission documentaire : un document SAV n'est créé que lorsque le dossier a atteint
# l'étape du workflow à laquelle il correspond (jamais « avant le temps »).
# -----------------------------------------------------------------------------

LIBELLES_DOCUMENT: Dict[TypeDocument, str] = {
    TypeDocument.FICHE_PRISE_EN_CHARGE: "Accusé de prise en charge (PC-SAV-)",
    TypeDocument.BON_ENLEVEMENT: "Bon d'enlèvement (BE-)",
    TypeDocument.BON_RETOUR: "Bon de retour (BR-)",
    TypeDocument.DEVIS_SAV: "Devis SAV (DEV-SAV-)",
    TypeDocument.BL_REPARATION: "Bon de livraison de réparation (BL-SAV-)",
}

# Statuts du dossier dans lesquels chaque type de document peut être CRÉÉ.
STATUTS_EMISSION_DOCUMENT: Dict[TypeDocument, Tuple[StatutDossier, ...]] = {
    # Document de prise en charge initiale (disponible dès PRISE_EN_CHARGE ; OUVERT conservé en alias legacy).
    TypeDocument.FICHE_PRISE_EN_CHARGE: (StatutDossier.PRISE_EN_CHARGE, StatutDossier.OUVERT),
    # Enlèvement chez le client : émis à la planification de l'enlèvement.
    TypeDocument.BON_ENLEVEMENT: (StatutDossier.ENLEVEMENT_PLANIFIE,),
    # BR : uniquement au statut BON_RETOUR_EMIS (en ENLEVEMENT_PLANIFIE seul le BE- est émis).
    TypeDocument.BON_RETOUR: (StatutDossier.BON_RETOUR_EMIS,),
    # Devis : jamais avant la visite / la réception usine ; plus après la clôture, l'irréparable ou l'annulation.
    TypeDocument.DEVIS_SAV: (
        StatutDossier.VISITE_EFFECTUEE,
        StatutDossier.RECU_USINE,
        StatutDossier.EN_DIAGNOSTIC,
        StatutDossier.ATTENTE_ACCORD_DEVIS,
        StatutDossier.EN_REPARATION,
        StatutDossier.ATTENTE_PIECES,
        StatutDossier.REPARE,
        StatutDossier.RDV_LIVRAISON_PLANIFIE,
    ),
    # BL de réparation : uniquement au passage à CLOTURE_LIVRE.
    TypeDocument.BL_REPARATION: (StatutDossier.CLOTURE_LIVRE,),
}

# Un document dans l'un de ces statuts n'est plus « actif » (il ne bloque plus une nouvelle émission).
STATUTS_DOCUMENT_INACTIFS: Set[StatutDocument] = {
    StatutDocument.ANNULE,
    StatutDocument.REFUSE,
    StatutDocument.EXPIRE,
}


def verifier_creation_document(
    type_document: TypeDocument,
    statut_dossier: StatutDossier,
    *,
    nb_documents_actifs: int = 0,
    numero_actif: Optional[str] = None,
    pour_revision: bool = False,
    dossier_payant: bool = True,
) -> Tuple[bool, str]:
    """
    Valide qu'un document peut être créé au statut courant du dossier.
    Retourne `(autorise: bool, message: str)` — fonction pure, sans accès base.
    """
    libelle = LIBELLES_DOCUMENT[type_document]
    if statut_dossier == StatutDossier.ANNULE:
        return False, f"Dossier annulé : le {libelle} ne peut plus être émis."

    autorises = STATUTS_EMISSION_DOCUMENT[type_document]
    if statut_dossier not in autorises:
        etapes = ", ".join(s.value for s in autorises)
        return False, (
            f"{libelle} non émissible au statut {statut_dossier.value} : il ne peut être créé "
            f"qu'à l'étape {etapes}. Faites d'abord avancer le dossier."
        )

    if type_document == TypeDocument.DEVIS_SAV and not dossier_payant:
        return False, "Aucune ligne payante dans ce dossier (sous garantie) : un devis SAV n'est pas applicable."

    if nb_documents_actifs > 0 and not pour_revision:
        ref = f" ({numero_actif})" if numero_actif else ""
        if type_document == TypeDocument.DEVIS_SAV:
            return False, f"Un devis actif existe déjà{ref} : émettez une nouvelle version (RG-27)."
        return False, (
            f"Un {libelle} actif existe déjà pour ce dossier{ref} : "
            "réimprimez-le au lieu d'en créer un nouveau."
        )

    return True, "Émission autorisée."


# =============================================================================
# 4. CONTRATS DTO — ERP GATEWAY (LECTURE SEULE POLYSOFT) & STT LOCAL
# =============================================================================

@dataclass(frozen=True)
class ERPClientDTO:
    """Représentation en lecture seule d'un client issu de Polysoft."""
    code_client: str
    nom_raison_sociale: str
    telephone: str = ""
    telephone_2: str = ""
    adresse: str = ""
    ville: str = ""
    matricule_fiscal: Optional[str] = None
    cin: Optional[str] = None


@dataclass(frozen=True)
class ERPBonCommandeDTO:
    """Représentation en lecture seule d'un Bon de Commande (BCDVCLI)."""
    numero_bc: str
    date_bc: Optional[date]
    code_client: str
    nom_client: str
    depot: str = ""
    statut_erp: Optional[str] = None


@dataclass(frozen=True)
class ERPLigneBCDTO:
    """Ligne d'article d'un Bon de Commande enrichie de sa date de livraison BLBR."""
    numero_bc: str
    code_article: str
    designation: str
    quantite: Decimal = Decimal("1.000")
    prix_ttc: Decimal = ZERO_TND
    famille: str = ""
    fournisseur: str = ""
    duree_garantie_mois: Optional[int] = None
    numero_bl: Optional[str] = None
    date_livraison_bl: Optional[date] = None
    date_fin_garantie: Optional[date] = None
    statut_garantie_calcule: TypeGarantie = TypeGarantie.HORS_GARANTIE


@dataclass(frozen=True)
class ERPArticleDTO:
    """Article ou pièce de rechange issu du catalogue Polysoft (lecture seule)."""
    code_article: str
    designation: str
    famille: str = ""
    fournisseur: str = ""
    prix_vente_ht: Decimal = ZERO_TND
    taux_tva: Decimal = Decimal("19.00")
    duree_garantie_mois: Optional[int] = None


@dataclass(frozen=True)
class STTTranscriptionResult:
    """
    Contrat de sortie du service STT local `stt_service.py` (Option B : faster-whisper).
    Garantit la traçabilité entre l'audio archivé, la transcription brute et le texte nettoyé.
    """
    texte_brut: str
    texte_propre: str
    chemin_audio: str
    langue_detectee: str = "fr"
    duree_secondes: Decimal = Decimal("0.00")
    modele_stt: str = "faster-whisper"
    reformule_llm: bool = False

    def __post_init__(self) -> None:
        if not self.chemin_audio or not self.chemin_audio.strip():
            raise ValueError("Le chemin du fichier audio archivé (AUDIO_CR) est obligatoire.")
        object.__setattr__(self, "duree_secondes", to_decimal(self.duree_secondes, "0.01"))


# =============================================================================
# 5. ENTITÉS DU DOMAINE — BASE DE DONNÉES SAV INDÉPENDANTE
# =============================================================================

@dataclass
class SAVConstatRapide:
    """Puce tactile pré-paramétrée pour la saisie zéro-clavier en visite (sav_ref_constats_rapides)."""
    libelle: str
    id_constat: Optional[int] = None
    ordre: int = 0
    actif: bool = True

    def __post_init__(self) -> None:
        self.libelle = self.libelle.strip()
        if not self.libelle:
            raise ValueError("Le libellé d'un constat rapide ne peut pas être vide.")


@dataclass
class SAVClient:
    """Client SAV : snapshot ERP (RG-10) ou client externe hors-ERP."""
    nom_raison_sociale: str
    id_client_sav: Optional[int] = None
    code_client_erp: Optional[str] = None
    est_externe: bool = False
    telephone: str = ""
    telephone_2: str = ""
    email: Optional[str] = None
    adresse: str = ""
    ville: str = ""
    gouvernorat: str = ""
    matricule_fiscal: Optional[str] = None
    cin: Optional[str] = None
    date_snapshot_erp: Optional[datetime] = None
    a_rapprocher_erp: bool = False

    def __post_init__(self) -> None:
        self.nom_raison_sociale = self.nom_raison_sociale.strip()
        if not self.nom_raison_sociale:
            raise ValueError("Le nom ou la raison sociale du client est obligatoire.")
        if not self.est_externe and not self.code_client_erp and not self.a_rapprocher_erp:
            raise ValueError(
                "Un client ERP doit avoir un code_client_erp (ou être marqué a_rapprocher_erp=True en mode dégradé)."
            )

    @classmethod
    def from_erp_dto(cls, dto: ERPClientDTO) -> "SAVClient":
        """Crée un snapshot local figé à partir d'un client Polysoft (RG-10)."""
        return cls(
            code_client_erp=dto.code_client,
            est_externe=False,
            nom_raison_sociale=dto.nom_raison_sociale,
            telephone=dto.telephone,
            telephone_2=dto.telephone_2,
            adresse=dto.adresse,
            ville=dto.ville,
            matricule_fiscal=dto.matricule_fiscal,
            cin=dto.cin,
            date_snapshot_erp=datetime.now(),
            a_rapprocher_erp=False,
        )


@dataclass
class SAVArticleExterne:
    """Article créé localement pour un produit acheté chez un autre fournisseur (Cas C)."""
    designation: str
    id_article_ext: Optional[int] = None
    marque_fournisseur: str = ""
    numero_serie: Optional[str] = None
    date_achat_declaree: Optional[date] = None
    date_creation: Optional[datetime] = None

    def __post_init__(self) -> None:
        self.designation = self.designation.strip()
        if not self.designation:
            raise ValueError("La désignation de l'article externe est obligatoire.")


@dataclass
class SAVReclamationLigne:
    """
    Ligne d'article ou de composant défectueux rattachée à un dossier SAV (RG-13, RG-14, RG-21).
    Applique les contraintes métier CHECK définies en §8.6.
    """
    type_ligne: TypeLigne
    designation: str
    type_garantie_calcule: TypeGarantie
    type_garantie_retenu: TypeGarantie
    id_ligne: Optional[int] = None
    id_reclamation: Optional[int] = None
    code_article_erp: Optional[str] = None
    id_article_ext: Optional[int] = None
    famille: str = ""
    fournisseur: str = ""
    numero_serie: Optional[str] = None
    quantite: Decimal = Decimal("1.000")
    date_livraison_origine: Optional[date] = None
    date_fin_garantie: Optional[date] = None
    est_partie_libre: bool = False
    libelle_partie: Optional[str] = None
    description_partie: Optional[str] = None
    id_cause_panne: Optional[int] = None
    description_panne: str = ""
    diagnostic_technique: Optional[str] = None
    derogation: bool = False
    motif_derogation: Optional[str] = None
    derogation_validee_par: Optional[str] = None
    date_derogation: Optional[datetime] = None

    def __post_init__(self) -> None:
        self.designation = self.designation.strip()
        self.quantite = to_decimal(self.quantite, "0.001")
        if self.quantite <= Decimal("0"):
            raise ValueError("La quantité de la ligne doit être strictement positive.")

        # CHECK 1 : Article externe => obligatoirement EXTERNE_PAYANT (RG-12 / §3.2)
        if self.type_ligne == TypeLigne.ARTICLE_EXTERNE:
            if self.type_garantie_retenu != TypeGarantie.EXTERNE_PAYANT:
                raise ValueError(
                    "Un article externe (autre fournisseur) doit obligatoirement avoir "
                    "le statut EXTERNE_PAYANT (§3.2 / RG-20)."
                )

        # CHECK 2 : Article ERP => code_article_erp requis
        if self.type_ligne == TypeLigne.ARTICLE_ERP and not (self.code_article_erp or "").strip():
            raise ValueError("Une ligne ARTICLE_ERP exige un code_article_erp non vide.")

        # CHECK 3 : Ligne libre => libelle_partie obligatoire (RG-14)
        if self.est_partie_libre and not (self.libelle_partie or "").strip():
            raise ValueError("Le libellé de la partie défectueuse est obligatoire si est_partie_libre=True (RG-14).")

        # CHECK 4 : Dérogation commerciale => motif et valideur obligatoires (RG-20)
        if self.derogation:
            if not (self.motif_derogation or "").strip() or not (self.derogation_validee_par or "").strip():
                raise ValueError(
                    "Une dérogation de garantie exige un motif écrit et l'identifiant du valideur (RG-20)."
                )

    @property
    def est_payante(self) -> bool:
        return self.type_garantie_retenu in (TypeGarantie.HORS_GARANTIE, TypeGarantie.EXTERNE_PAYANT)


@dataclass
class SAVRendezVous:
    """
    Rendez-vous planifié (Visite domicile, Enlèvement ou Livraison) — RG-26.
    Intègre les champs terrain zéro-clavier (v2.2) : constats rapides, transcription brute
    issue de faster-whisper, chemin audio archivé, signature tactile et canal de saisie.
    """
    id_reclamation: int
    type_rdv: TypeRdv
    date_debut: datetime
    id_rdv: Optional[int] = None
    date_fin: Optional[datetime] = None
    id_agent: Optional[int] = None
    adresse: str = ""
    statut_rdv: StatutRdv = StatutRdv.PLANIFIE
    constats_rapides: List[str] = field(default_factory=list)
    compte_rendu: Optional[str] = None
    compte_rendu_transcription_brute: Optional[str] = None
    chemin_audio_cr: Optional[str] = None
    signature_client_chemin: Optional[str] = None
    canal_saisie: CanalSaisie = CanalSaisie.DESKTOP
    chauffeur: Optional[str] = None
    camion: Optional[str] = None

    def __post_init__(self) -> None:
        if isinstance(self.canal_saisie, str) and not isinstance(self.canal_saisie, CanalSaisie):
            self.canal_saisie = CanalSaisie(self.canal_saisie)
        self.constats_rapides = [c.strip() for c in self.constats_rapides if c and c.strip()]

    def appliquer_transcription(self, stt: STTTranscriptionResult, ecraser_compte_rendu: bool = True) -> None:
        """Applique le résultat du worker local faster-whisper au rendez-vous."""
        self.compte_rendu_transcription_brute = stt.texte_brut
        self.chemin_audio_cr = stt.chemin_audio
        if ecraser_compte_rendu or not (self.compte_rendu or "").strip():
            self.compte_rendu = stt.texte_propre
        self.canal_saisie = CanalSaisie.MOBILE_PWA

    def synthetiser_compte_rendu(self) -> str:
        """Assemble les puces de constats rapides et le compte-rendu dicté/saisi."""
        parties: List[str] = []
        if self.constats_rapides:
            parties.append("Constats : " + " | ".join(self.constats_rapides))
        if self.compte_rendu and self.compte_rendu.strip():
            parties.append(self.compte_rendu.strip())
        return "\n".join(parties)


@dataclass
class SAVLigneChiffrage:
    """Ligne détaillée d'un devis ou BL valorisé (pièce, main-d'œuvre, transport) — RG-28."""
    type_prestation: TypePrestation
    designation_prestation: str
    quantite: Decimal = Decimal("1.000")
    prix_unitaire_ht: Decimal = ZERO_TND
    remise_pct: Decimal = Decimal("0.00")
    taux_fodec: Decimal = Decimal("0.00")
    taux_tva: Decimal = Decimal("19.00")
    id_ligne_chiffrage: Optional[int] = None
    id_document: Optional[int] = None
    code_piece_erp: Optional[str] = None
    cout_revient: Optional[Decimal] = None

    def __post_init__(self) -> None:
        self.designation_prestation = self.designation_prestation.strip()
        if not self.designation_prestation:
            raise ValueError("La désignation de la prestation est obligatoire.")
        self.quantite = to_decimal(self.quantite, "0.001")
        self.prix_unitaire_ht = to_tnd(self.prix_unitaire_ht)
        self.remise_pct = to_decimal(self.remise_pct, "0.01")
        self.taux_fodec = to_decimal(self.taux_fodec, "0.01")
        self.taux_tva = to_decimal(self.taux_tva, "0.01")
        if self.cout_revient is not None:
            self.cout_revient = to_tnd(self.cout_revient)

    @property
    def montant_ht_brut(self) -> Decimal:
        return to_tnd(self.quantite * self.prix_unitaire_ht)

    @property
    def montant_ht_net(self) -> Decimal:
        facteur = Decimal("1") - (self.remise_pct / CENT)
        return to_tnd(self.montant_ht_brut * facteur)

    @property
    def montant_fodec(self) -> Decimal:
        """FODEC tunisien (ex: 1 %) calculé sur le HT net (entre dans l'assiette TVA)."""
        return to_tnd(self.montant_ht_net * (self.taux_fodec / CENT))

    @property
    def montant_tva(self) -> Decimal:
        """TVA tunisienne calculée sur (HT net + FODEC)."""
        return to_tnd((self.montant_ht_net + self.montant_fodec) * (self.taux_tva / CENT))

    @property
    def montant_ttc(self) -> Decimal:
        return to_tnd(self.montant_ht_net + self.montant_fodec + self.montant_tva)


@dataclass
class SAVReglement:
    """Encaissement individuel lié à un document SAV valorisé (RG-29)."""
    id_document: int
    montant: Decimal
    mode_reglement: ModeReglement
    encaisse_par: str
    id_reglement: Optional[int] = None
    date_reglement: datetime = field(default_factory=datetime.now)
    reference: Optional[str] = None

    def __post_init__(self) -> None:
        self.montant = to_tnd(self.montant)
        if self.montant <= ZERO_TND:
            raise ValueError("Le montant d'un règlement doit être strictement positif.")


@dataclass
class SAVDocument:
    """
    Document émis par le module SAV (BE, BR, Devis, BL Réparation).
    Gère le versionnement (RG-27), les totaux calculés en TND (RG-28), la séparation
    statut_document / statut_reglement (RG-29) et l'émission mobile avec signature client (v2.2).
    """
    id_reclamation: int
    type_document: TypeDocument
    numero_document: str
    id_document: Optional[int] = None
    id_site: int = 1
    version: int = 1
    id_document_remplace: Optional[int] = None
    date_emission: datetime = field(default_factory=datetime.now)
    date_validite: Optional[date] = None
    date_retour_previsionnelle: Optional[date] = None
    droit_timbre: Decimal = ZERO_TND
    montant_ht: Decimal = ZERO_TND
    montant_fodec: Decimal = ZERO_TND
    montant_tva: Decimal = ZERO_TND
    montant_ttc: Decimal = ZERO_TND
    statut_document: StatutDocument = StatutDocument.EMIS
    statut_reglement: StatutReglement = StatutReglement.SANS_OBJET
    motif_annulation: Optional[str] = None
    chemin_pdf: Optional[str] = None
    signature_client_chemin: Optional[str] = None
    chauffeur: Optional[str] = None
    camion: Optional[str] = None
    canal_emission: CanalSaisie = CanalSaisie.DESKTOP
    cycle_reouverture: int = 0
    row_version: int = 1
    lignes: List[SAVLigneChiffrage] = field(default_factory=list)
    reglements: List[SAVReglement] = field(default_factory=list)

    def __post_init__(self) -> None:
        if isinstance(self.canal_emission, str) and not isinstance(self.canal_emission, CanalSaisie):
            self.canal_emission = CanalSaisie(self.canal_emission)
        self.droit_timbre = to_tnd(self.droit_timbre)
        self.montant_ht = to_tnd(self.montant_ht)
        self.montant_fodec = to_tnd(self.montant_fodec)
        self.montant_tva = to_tnd(self.montant_tva)
        self.montant_ttc = to_tnd(self.montant_ttc)
        if self.lignes:
            self.recalculer_totaux()
        if self.reglements:
            self.recalculer_statut_reglement()

    def recalculer_totaux(self) -> None:
        """Recalcule HT, FODEC, TVA et TTC strictement à partir des lignes (jamais saisis à la main - RG-28)."""
        self.montant_ht = to_tnd(sum((l.montant_ht_net for l in self.lignes), ZERO_TND))
        self.montant_fodec = to_tnd(sum((l.montant_fodec for l in self.lignes), ZERO_TND))
        self.montant_tva = to_tnd(sum((l.montant_tva for l in self.lignes), ZERO_TND))
        self.montant_ttc = to_tnd(self.montant_ht + self.montant_fodec + self.montant_tva + self.droit_timbre)

    @property
    def total_regle(self) -> Decimal:
        return to_tnd(sum((r.montant for r in self.reglements), ZERO_TND))

    @property
    def reste_a_payer(self) -> Decimal:
        reste = to_tnd(self.montant_ttc - self.total_regle)
        return reste if reste > ZERO_TND else ZERO_TND

    def recalculer_statut_reglement(self) -> StatutReglement:
        """Déduit statut_reglement depuis la somme des encaissements (RG-29)."""
        if self.montant_ttc <= ZERO_TND or self.statut_document in (StatutDocument.ANNULE, StatutDocument.REFUSE):
            self.statut_reglement = StatutReglement.SANS_OBJET
        elif self.total_regle <= ZERO_TND:
            self.statut_reglement = StatutReglement.NON_PAYE
        elif self.total_regle < self.montant_ttc:
            self.statut_reglement = StatutReglement.ACOMPTE
        else:
            self.statut_reglement = StatutReglement.SOLDE
        return self.statut_reglement


@dataclass
class SAVAgent:
    """Technicien interne ou prestataire externe (profil : DOMICILE, USINE ou POLYVALENT)."""
    nom_complet: str
    id_agent: Optional[int] = None
    specialite: str = ""
    type_agent: TypeAgent = TypeAgent.INTERNE
    profil_technicien: str = "POLYVALENT"  # DOMICILE | USINE | POLYVALENT
    id_site: Optional[int] = None
    actif: bool = True


@dataclass
class SAVUtilisateur:
    """Compte applicatif dédié (indépendant de Polysoft) avec rôle RBAC, droits granulaires et lien agent."""
    login: str
    nom_complet: str
    role: RoleUtilisateur
    id_utilisateur: Optional[int] = None
    mot_de_passe_hash: str = ""
    id_agent: Optional[int] = None
    id_site: Optional[int] = 1
    actif: bool = True
    permissions: Optional[List[str]] = None
    date_creation: datetime = field(default_factory=datetime.now)

    def __post_init__(self) -> None:
        self.login = self.login.strip().lower()
        self.nom_complet = self.nom_complet.strip()
        if isinstance(self.role, str) and not isinstance(self.role, RoleUtilisateur):
            self.role = RoleUtilisateur(self.role)
        if not self.login:
            raise ValueError("Le login utilisateur est obligatoire.")
        if not self.nom_complet:
            raise ValueError("Le nom complet de l'utilisateur est obligatoire.")


@dataclass
class SAVPieceJointe:
    """Photo, mémo audio (AUDIO_CR) ou signature stocké sur disque (chemin uniquement en base - §8.12)."""
    id_reclamation: int
    type_piece: TypePieceJointe
    chemin_fichier: str
    nom_original: str
    ajoute_par: str
    id_piece_jointe: Optional[int] = None
    id_ligne: Optional[int] = None
    date_ajout: datetime = field(default_factory=datetime.now)


@dataclass
class SAVPieceConsommee:
    """Pièce détachée consommée en atelier, pour état de sortie vers Polysoft (RG-32)."""
    id_reclamation: int
    id_ligne: int
    designation: str
    quantite: Decimal
    cout_unitaire: Decimal
    id_agent: int
    id_consommation: Optional[int] = None
    code_piece_erp: Optional[str] = None
    date_sortie: datetime = field(default_factory=datetime.now)
    reporte_dans_erp: bool = False

    def __post_init__(self) -> None:
        self.quantite = to_decimal(self.quantite, "0.001")
        self.cout_unitaire = to_tnd(self.cout_unitaire)


@dataclass
class SAVHistoriqueStatut:
    """Entrée immuable du journal d'audit des changements de statut (§8.14)."""
    id_reclamation: int
    nouveau_statut: StatutDossier
    utilisateur_action: str
    id_log: Optional[int] = None
    id_ligne: Optional[int] = None
    ancien_statut: Optional[StatutDossier] = None
    date_changement: datetime = field(default_factory=datetime.now)
    commentaire_technique: Optional[str] = None


@dataclass
class SAVReclamation:
    """Dossier principal SAV (agrégat racine)."""
    numero_dossier: str
    source_origine: SourceOrigine
    mode_intervention: ModeIntervention
    client: SAVClient
    id_reclamation: Optional[int] = None
    id_site: int = 1
    date_creation: datetime = field(default_factory=datetime.now)
    cree_par: str = "ACCUEIL"
    canal_reception: CanalReception = CanalReception.MAGASIN
    priorite: Priorite = Priorite.NORMALE
    numero_bc_erp: Optional[str] = None
    date_bc_erp: Optional[date] = None
    magasin_bc_erp: Optional[str] = None
    adresse_intervention: str = ""
    remarques_client: str = ""
    date_visite_predictive: Optional[date] = None
    statut_global: StatutDossier = StatutDossier.PRISE_EN_CHARGE
    id_agent_affecte: Optional[int] = None
    id_agent_atelier: Optional[int] = None
    date_reception_usine: Optional[datetime] = None
    date_fin_reparation: Optional[datetime] = None
    date_cloture: Optional[datetime] = None
    nb_reouvertures: int = 0
    motif_annulation: Optional[str] = None
    row_version: int = 1
    lignes: List[SAVReclamationLigne] = field(default_factory=list)
    rendez_vous: List[SAVRendezVous] = field(default_factory=list)
    documents: List[SAVDocument] = field(default_factory=list)
    pieces_jointes: List[SAVPieceJointe] = field(default_factory=list)
    historique: List[SAVHistoriqueStatut] = field(default_factory=list)

    @property
    def contient_lignes_payantes(self) -> bool:
        return any(l.est_payante for l in self.lignes)

    def peut_remettre_article(self, derogation_responsable: bool = False) -> Tuple[bool, str]:
        """
        Vérifie RG-30 : un article payant n'est remis au client qu'après règlement soldé,
        sauf dérogation explicite du responsable SAV.
        """
        if not self.contient_lignes_payantes:
            return True, "Dossier 100% sous garantie (gratuit)."
        docs_actifs = [
            d for d in self.documents
            if d.type_document in (TypeDocument.DEVIS_SAV, TypeDocument.BL_REPARATION)
            and d.statut_document not in (StatutDocument.ANNULE, StatutDocument.REFUSE, StatutDocument.EXPIRE)
            and d.montant_ttc > ZERO_TND
        ]
        if not docs_actifs:
            if derogation_responsable:
                return True, "Remise autorisée par dérogation responsable."
            return False, "Aucun document valorisé émis pour ce dossier payant (RG-30)."
        non_soldes = [d for d in docs_actifs if d.recalculer_statut_reglement() != StatutReglement.SOLDE]
        if non_soldes and not derogation_responsable:
            reste_total = to_tnd(sum((d.reste_a_payer for d in non_soldes), ZERO_TND))
            return False, f"Règlement non soldé (reste à payer : {format_tnd(reste_total)}) — remise bloquée (RG-30)."
        return True, "Règlement soldé ou dérogation accordée."
