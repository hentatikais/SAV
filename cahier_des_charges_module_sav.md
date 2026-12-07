# Cahier des Charges Fonctionnel et Technique : Module de Suivi des Après-Ventes (SAV)

> **Version :** 2.2 — ERP Polysoft (SQL Server) + Accès Mobile Terrain simplifié (PWA + STT local `faster-whisper`) via Tailscale

Les noms de tables et de colonnes Polysoft non encore vérifiés sur l'instance de production restent configurables via un dictionnaire externe (Annexe A). Les tables déjà confirmées dans l'écosystème (`BCDVCLI`, `BCDVCLIL`, `BLBR`, `REGCLI`) sont pré-intégrées dans l'architecture.

---

## 0. Contexte, périmètre et glossaire

| Terme | Définition |
| :--- | :--- |
| **ERP** | Polysoft, base Microsoft SQL Server, consultée strictement en lecture seule |
| **Base SAV** | Base indépendante (SQL Server distincte ou PostgreSQL) contenant 100 % des données générées par le module |
| **BC / BL** | Bon de commande client (`BCDVCLI`) / Bon de livraison effectif (`BLBR`) |
| **Dossier SAV** | Une réclamation client, de l'ouverture jusqu'à la clôture |
| **Snapshot** | Copie figée dans la base SAV des données ERP utiles au dossier au moment de sa création |
| **PWA Mobile** | Interface web mobile épurée (« zéro clavier ») installable sur le smartphone du technicien (Android / iOS), servie par une API FastAPI interne |
| **STT Local (`faster-whisper`)** | Moteur de reconnaissance vocale (Speech-to-Text) exécuté **100 % localement** sur le serveur SAV pour transcrire automatiquement les comptes-rendus audio (français + arabe tunisien) |
| **Constats rapides** | Puces tactiles pré-paramétrées permettant au technicien de qualifier une intervention en un seul clic sans utiliser le clavier |
| **Tailscale** | Réseau privé maillé chiffré (WireGuard) reliant les smartphones des agents au serveur SAV en HTTPS natif (`*.ts.net`) **sans aucune ouverture de port** |

**Hors périmètre strict :** toute écriture dans Polysoft (stock, comptabilité, facturation fiscale légale, création/modification de fiches clients ou articles ERP) et tout envoi d'enregistrements audio clients/techniciens vers des services cloud tiers.

---

## 1. Architecture et Sécurité des Données

### 1.1 Principe : deux bases, aucune écriture croisée
* **Polysoft :** consultée uniquement via un compte SQL dédié en lecture seule (`sav_reader`).
* **Base SAV :** base distincte, seule base dans laquelle les clients desktop et l'API mobile écrivent.
* **Aucune clé étrangère inter-bases :** le lien avec l'ERP se fait par codes texte (`code_client_erp`, `numero_bc_erp`, `code_article_erp`) complétés par un **snapshot** (§1.4).

### 1.2 Connexion Polysoft en lecture seule (RG-01 à RG-04)
* **RG-01 :** Le mode lecture seule est garanti par les permissions SQL Server, jamais uniquement par le code applicatif.
* **RG-02 :** Principe du moindre privilège — pas de rôle `db_datareader` global. Attribution de `SELECT` par liste blanche sur les seules tables utiles (`BCDVCLI`, `BCDVCLIL`, `BLBR`, `REGCLI`, `CLIENT`, `ARTICLE`) + `DENY INSERT, UPDATE, DELETE, ALTER, EXECUTE ON SCHEMA::dbo`.
* **RG-03 :** Aucun objet créé dans Polysoft (ni vue, ni index, ni procédure stockée, ni déclencheur).
* **RG-04 :** Validation préalable auprès de l'éditeur Polysoft de la compatibilité de l'accès SQL en lecture avec le contrat de support.

### 1.3 Couche d'accès ERP (« ERP Gateway » — RG-05 à RG-09)
* **RG-05 :** Point d'accès unique (`erp_gateway.py`). L'application desktop passe exclusivement par ce module ; **l'API mobile n'y accède jamais**.
* **RG-06 :** Correspondance configurable (`erp_config.json`) avec validation regex stricte des identifiants SQL (`^[A-Za-z_][A-Za-z0-9_]*$`) pour empêcher toute injection.
* **RG-07 :** Requêtes paramétrées non bloquantes (`SET LOCK_TIMEOUT 3000`, `WITH (NOLOCK)` en recherche interactive, `TOP N`, colonnes explicites).
* **RG-08 :** Recherche optimisée sur colonnes indexées (code client exact, téléphone, préfixe `LIKE 'abc%'` — pas de `%abc%` par défaut).
* **RG-09 :** Mode dégradé automatique si Polysoft est injoignable : bandeau d'alerte, poursuite des dossiers existants grâce aux snapshots et création locale marquée `a_rapprocher_erp = 1`.

### 1.4 Snapshot des données ERP (RG-10)
À la sélection d'un client, BC ou article ERP, le module copie dans la base SAV : nom, téléphones, adresse, n° et date de BC, désignation, famille, fournisseur, date de livraison effective (`BLBR.datfac`) et durée de garantie. Le dossier reste ainsi lisible sur poste fixe et sur le smartphone de l'agent même si Polysoft est indisponible.

### 1.5 Base SAV, concurrence et traçabilité (RG-11)
* **SGBD client/serveur obligatoire :** dès lors que le bureau (accueil, atelier, caisse) et les téléphones des agents écrivent en parallèle, héberger la base SAV sur **SQL Server (base séparée de Polysoft)** ou **PostgreSQL** (SQLite réservé uniquement aux tests unitaires et prototypes mono-poste).
* **Concurrence optimiste :** colonne `row_version` sur `sav_reclamations` et `sav_documents` pour détecter toute édition simultanée entre le bureau et un agent sur le terrain.
* **RG-11 :** Aucune suppression physique de dossier, document ou règlement — annulation logique avec motif obligatoire.

### 1.6 Utilisateurs, rôles et données personnelles
* Comptes applicatifs dédiés (indépendants de Polysoft), mots de passe hachés (`bcrypt` / `argon2`), chiffrement des secrets locaux via Windows DPAPI.
* **5 rôles minimum :**

| Rôle | Droits principaux |
| :--- | :--- |
| **Accueil / Réception SAV** | Créer/consulter les dossiers, planifier les RDV, éditer les bons de retour |
| **Technicien** | Voir ses dossiers affectés (desktop et **PWA mobile**), saisir constats rapides, dicter le compte-rendu audio, prendre des photos, créer un Bon de Retour sur site, déclarer « réparé » |
| **Responsable SAV** | Tout le workflow, affectations, dérogations de garantie ou de remise, réouvertures, annulations |
| **Caisse / Comptabilité** | Devis, règlements, documents valorisés, exports comptables |
| **Administrateur** | Paramètres, utilisateurs, référentiels (dont `sav_ref_constats_rapides`), gestion des accès Tailscale |

* **Conformité RGPD / Loi tunisienne n° 2004-63 :** accès limité par rôle (un technicien mobile ne voit que ses propres visites du jour), pas d'export non contrôlé, **traitement vocal 100 % sur site** (aucun flux audio transmis à Google, Apple ou un tiers cloud), aucune donnée personnelle client dans les journaux techniques.

---

## 2. Parcours Utilisateur et Logique de Saisie (Création d'une Réclamation)

### 2.1 Les trois scénarios d'initialisation
* **Cas A — Recherche par Fiche Client (Polysoft) :** recherche client -> sélection d'un Bon de Commande (`BCDVCLI`) -> sélection du ou des articles.
* **Cas B — Recherche par Bon de Commande (Polysoft) :** recherche directe du n° BC -> sélection du ou des articles (client déduit du BC).
* **Cas C — Hors ERP (Autre fournisseur) :** création locale de la fiche client (si absent de l'ERP) et/ou création manuelle de l'article dans `sav_articles_externes`.

### 2.2 Combinaisons Client / Article et multi-lignes (RG-12 à RG-18)
* **RG-12 (4 combinaisons) :** Client ERP + Article ERP ; Client ERP + Article Externe (payant) ; Client Externe + Article Externe (payant) ; Client Externe + Article ERP (cas cadeau, `a_rapprocher_erp = 1`).
* **RG-13 (Multi-articles) :** un dossier peut contenir plusieurs lignes d'articles d'un même BC, chacune ayant son diagnostic et son statut de garantie.
* **RG-14 (Ligne libre / défaut partiel) :** lorsqu'une seule pièce ou partie de l'article est défectueuse (mécanisme, assise, pied, tiroir), ajout d'une ligne libre (`est_partie_libre = 1`, `libelle_partie` obligatoire).
* **RG-15 (Multi-sites) :** enregistrement du magasin / point de vente d'origine.
* **RG-16 (Photos, audio & pièces jointes) :** stockage sur disque/partage réseau (chemins en base uniquement, jamais de BLOB) avec compression automatique des photos en JPEG (max 1920 px) et archivage des mémos vocaux (`AUDIO_CR`).
* **RG-17 (Doublons) :** alerte à l'ouverture si un dossier non clôturé existe déjà pour le même client et le même article.
* **RG-18 (Rapprochement ultérieur) :** rattachement sans doublon d'un client local à sa fiche Polysoft lorsqu'il est créé ultérieurement dans l'ERP.

---

## 3. Règles de Gestion Financière (Garantie vs Payant)

* **RG-19 (Calcul automatique) :** `date_fin_garantie = date de livraison effective (BLBR.datfac) + durée de garantie` (issue de Polysoft ou de `sav_ref_garantie`). Si la cause de panne est marquée « non couverte », proposition automatique en `HORS_GARANTIE`.
* **Statuts de garantie :**
  * `SOUS_GARANTIE` : article ERP dans le délai, cause couverte (gratuit).
  * `HORS_GARANTIE` : article ERP hors délai ou cause exclue (payant).
  * `EXTERNE_PAYANT` : article créé manuellement / autre fournisseur (obligatoirement payant, verrouillé).
* **RG-20 (Dérogation commerciale) :** un Responsable SAV peut forcer la gratuité sur un article ERP avec motif écrit, identifiant du valideur et date (conservation de la valeur calculée et de la valeur retenue).
* **RG-21 (Garantie par ligne) :** un même dossier peut combiner une ligne sous garantie et une ligne payante.

---

## 4. Workflow de Prise en Charge et Traitement

### 4.1 Circuits opérationnels
* **Option 1 — Visite à domicile (pilotée depuis la PWA mobile sans saisie clavier) :**
  1. Planification du RDV client (créneau, technicien, adresse et repères d'accès).
  2. Intervention sur place : sélection de constats rapides en 1 clic, dictée vocale transcrite automatiquement en texte (`faster-whisper`) et prise de photos depuis la PWA mobile.
  3. Issue sur site (en 2 clics) :
     * **Réparé sur place :** signature tactile du client -> clôture (`CLOTURE_LIVRE`) après vérification règlement si payant (RG-30).
     * **Retour en usine nécessaire :** sélection du délai prévisionnel par puces (`+3 j`, `+7 j`, `+15 j` ou calendrier) + choix *Emporté maintenant* (`BON_RETOUR_EMIS`) ou *À enlever par camion* (`ENLEVEMENT_PLANIFIE`) + signature client -> **création immédiate du Bon de Retour (`BR-`)** et partage PDF WhatsApp.
     * **Devis préalable requis :** bascule vers `ATTENTE_ACCORD_DEVIS`.
* **Option 2 — Retour en usine / atelier :**
  1. Enlèvement chez le client (`BE-`) si transport dédié.
  2. Émission du Bon de Retour pour Réparation (`BR-`) avec date prévisionnelle de retour.
  3. Réception en usine (`RECU_USINE`) avec contrôle d'état et photos d'entrée.
  4. Affectation à un agent technique et diagnostic (`EN_DIAGNOSTIC`).
  5. Si payant : Devis SAV (`DEV-SAV-`) -> accord client (`ATTENTE_ACCORD_DEVIS`).
  6. Réparation (`EN_REPARATION`, avec éventuelle `ATTENTE_PIECES`) -> `REPARE`.
  7. RDV de livraison (`RDV_LIVRAISON_PLANIFIE`) -> BL de réparation (`BL-SAV-`), règlement si payant et décharge client (`CLOTURE_LIVRE`).

### 4.2 Transitions autorisées et règles de workflow (RG-22 à RG-26)
* **RG-22 :** Transitions strictement contrôlées via `sav_ref_transitions` :
  * `OUVERT` -> `RDV_VISITE_PLANIFIE`, `ENLEVEMENT_PLANIFIE`, `BON_RETOUR_EMIS`, `ANNULE`
  * `RDV_VISITE_PLANIFIE` -> `VISITE_EFFECTUEE`, `RDV_VISITE_PLANIFIE` (report), `ANNULE`
  * `VISITE_EFFECTUEE` -> `CLOTURE_LIVRE`, `ENLEVEMENT_PLANIFIE`, `BON_RETOUR_EMIS`, `ATTENTE_ACCORD_DEVIS`
  * `ENLEVEMENT_PLANIFIE` -> `BON_RETOUR_EMIS`, `ANNULE`
  * `BON_RETOUR_EMIS` -> `RECU_USINE`, `ANNULE`
  * `RECU_USINE` -> `EN_DIAGNOSTIC`
  * `EN_DIAGNOSTIC` -> `ATTENTE_ACCORD_DEVIS`, `EN_REPARATION`, `IRREPARABLE`
  * `ATTENTE_ACCORD_DEVIS` -> `EN_REPARATION`, `RESTITUTION_SANS_REPARATION`
  * `EN_REPARATION` -> `ATTENTE_PIECES`, `REPARE`
  * `ATTENTE_PIECES` -> `EN_REPARATION`
  * `REPARE` -> `RDV_LIVRAISON_PLANIFIE`
  * `RDV_LIVRAISON_PLANIFIE` -> `CLOTURE_LIVRE`, `RDV_LIVRAISON_PLANIFIE` (report)
  * `RESTITUTION_SANS_REPARATION` / `IRREPARABLE` -> `CLOTURE_LIVRE`
* **RG-23 :** En v1, les lignes d'un même dossier avancent ensemble sur le statut global.
* **RG-24 :** Réouverture d'un dossier clôturé réservée au Responsable SAV / Admin avec motif écrit et incrémentation de `nb_reouvertures`.
* **RG-25 :** Annulation logique uniquement avec motif écrit.
* **RG-26 :** Table dédiée `sav_rendez_vous` (types `VISITE`, `ENLEVEMENT`, `LIVRAISON` ; statuts `PLANIFIE`, `REALISE`, `REPORTE`, `CLIENT_ABSENT`, `ANNULE`) avec détection de conflit d'agenda par technicien.

---

## 5. Gestion Commerciale des Réparations Payantes (Devis & Facturation)

* **RG-27 (Documents figés et versionnés) :** tout devis émis est immuable ; une modification crée une nouvelle version (`version + 1`, `id_document_remplace`).
* **RG-28 (Dinar Tunisien — 3 décimales) :** tous les montants sont en `DECIMAL(15,3)` côté base et `Decimal('0.001')` (`ROUND_HALF_UP`) côté Python. Aucun `float` autorisé. TVA (7 %, 13 %, 19 %), droit de timbre et retenues sont paramétrables (`sav_parametres`).
* **RG-29 (Règlements multi-modes) :** table dédiée `sav_reglements` (Espèces, Chèque, Carte, Virement, référence, encaissé par). Le `statut_reglement` (`NON_PAYE`, `ACOMPTE`, `SOLDE`, `SANS_OBJET`) est calculé et séparé du `statut_document`.
* **RG-30 (Verrou de remise) :** un article payant ne peut être livré/clôturé qu'une fois soldé, sauf dérogation motivée du Responsable SAV.
* **RG-31 (Conformité fiscale — Option 1 recommandée) :** le module SAV émet les devis, fiches de prestation et BL valorisés ; la facture fiscale légale reste centralisée dans Polysoft à partir d'un export comptable périodique (Excel/CSV) généré par le module.

---

## 6. Pièces de Rechange et Stock (RG-32)

* Le module lit le catalogue de pièces Polysoft (`ARTICLE`) pour proposer les prix de vente (snapshot sur le devis) mais **n'écrit jamais dans le stock Polysoft**.
* Les consommations sont enregistrées dans `sav_pieces_consommees` afin de produire un état périodique de sorties de pièces que le magasinier reporte dans Polysoft (`reporte_dans_erp = 1`).

---

## 7. Accès Mobile Terrain Simplifié (PWA « Zéro Clavier » + STT Local via Tailscale)

### 7.1 Architecture réseau zéro port ouvert (RG-34)
* **Backend dédié :** service Python **FastAPI** (`mobile_api.py`) partageant exactement les mêmes règles métier (`models.py`, `sav_database.py`, `docs_generator.py`) que l'application desktop PySide6.
* **Écoute locale stricte :** FastAPI écoute **uniquement sur `127.0.0.1:8000`** (jamais sur `0.0.0.0` ni sur une interface publique).
* **Transport chiffré Tailscale :** exposition exclusivement au sein du réseau privé Tailscale (tailnet) via `tailscale serve --bg 8000`, qui fournit automatiquement un certificat **HTTPS valide (`https://<serveur>.<tailnet>.ts.net`)**.
  * **Aucune ouverture de port** sur le routeur ou le pare-feu Windows.
  * Fonctionnement transparent derrière un routeur 4G/5G (CGNAT) ou une IP dynamique.
  * Le HTTPS natif débloque l'accès au **microphone** (`MediaRecorder`), à l'**appareil photo** (`getUserMedia` / `capture`) et l'installation en **PWA** sur l'écran d'accueil Android et iOS.

### 7.2 Isolation et sécurité mobile (RG-35)
* **Zéro accès ERP :** `mobile_api.py` ne doit jamais importer `erp_gateway.py`. Toutes les informations affichées sur le téléphone proviennent des snapshots de la base SAV.
* **Double couche de sécurité :**
  1. **Réseau (Tailscale ACLs) :** seuls les téléphones explicitement enrôlés (`tag:sav-mobile`) peuvent joindre le port 443 Tailscale du serveur SAV (`tag:sav-server`). Un appareil perdu est révoqué en un clic dans la console Tailscale.
  2. **Applicatif (JWT + RBAC) :** authentification par identifiant/mot de passe haché (`bcrypt`), jeton JWT à durée de vie limitée, cloisonnement strict aux seuls dossiers où `id_agent_affecte` correspond au technicien connecté.

### 7.3 Interface terrain ultra-simplifiée en 3 écrans (« Zéro Clavier » — RG-36)
L'ergonomie mobile est conçue pour des interventions rapides sur le terrain, avec de gros boutons tactiles et un minimum de saisie manuelle :
* **Écran 1 — Mes visites du jour :**
  * Liste des dossiers au statut `RDV_VISITE_PLANIFIE` attribués à l'agent (heure, nom client, article/ligne libre, garantie).
  * 3 actions en un clic : **Appeler** (`tel:`), **GPS** (Google Maps), **Ouvrir la visite**.
  * Bouton rapide **Client absent** (`CLIENT_ABSENT`) avec photo justificative optionnelle, sans aucune saisie texte obligatoire.
* **Écran 2 — Constat, Audio & Photos (sans clavier) :**
  * **Puces de constats rapides (1 tap, cumulables) :** chargées depuis `sav_ref_constats_rapides` (ex. *Réglage effectué*, *Mécanisme bloqué*, *Tissu/couture endommagé*, *Pièce à commander*, *Dommage client / hors garantie*).
  * **Bouton Micro (Dictée vocale) :** enregistrement d'un mémo vocal de 15 à 60 s transcrit automatiquement en texte (§7.4). Le texte généré reste modifiable si l'agent souhaite corriger un mot.
  * **Caméra directe :** 2 boutons dédiés (*Photo défaut* / *Photo après*) ouvrant la caméra arrière (`capture="environment"`), avec compression JPEG automatique (max 1920 px).
* **Écran 3 — Sortie de visite en 2 clics :**
  * **Réparé sur place :** signature tactile du client (Canvas PNG) -> `VISITE_EFFECTUEE` -> `CLOTURE_LIVRE` (bloqué automatiquement selon RG-30 si dossier payant non soldé).
  * **Retour atelier (Bon de Retour `BR-`) :** choix rapide du délai prévisionnel par puces (`+3 j`, `+7 j`, `+15 j`, ou date personnalisée) + mode *Emporté maintenant* (`BON_RETOUR_EMIS`) ou *À enlever par camion* (`ENLEVEMENT_PLANIFIE`) + signature tactile client -> génération atomique du `BR-` et partage immédiat du PDF au client via WhatsApp.
  * **Devis préalable requis :** bascule directe vers `ATTENTE_ACCORD_DEVIS`.

### 7.4 Pipeline Audio → Texte automatique 100 % local (Option B : `faster-whisper` — RG-37)
Pour garantir la compatibilité Android/iOS, la gestion du mélange **français technique / arabe tunisien**, le mode hors-ligne et la confidentialité (Loi 2004-63), la transcription vocale utilise exclusivement **l'Option B (STT local sur le serveur SAV)** :
1. **Capture mobile universelle :** la PWA capture la voix via `MediaRecorder` (`audio/webm` ou `audio/mp4`, ~150 Ko pour 30 s) et l'envoie à `POST /api/visites/{id}/audio-cr`.
2. **Transcription locale `faster-whisper` :** le serveur exécute `faster-whisper` (modèle multilingue `medium` ou `large-v3-turbo` avec quantification `int8`/`float16`) dans un **worker asynchrone dédié** (`stt_service.py`) afin de ne jamais bloquer l'API FastAPI.
3. **Traçabilité & preuve audio :** le fichier audio est archivé sur disque en pièce jointe (`AUDIO_CR`, jamais en BLOB en base) et la sortie brute est conservée dans `compte_rendu_transcription_brute`.
4. **Mise au propre optionnelle :** un post-traitement local optionnel (ex. petit LLM local via Ollama sur le même serveur) peut reformuler la transcription brute dialectale en compte-rendu français structuré, affiché à l'agent pour validation en un clic.

### 7.5 Résilience hors-ligne (Zones sans 4G/5G — RG-38)
* Si la connexion 4G/5G ou Tailscale est coupée chez le client, la PWA met automatiquement en cache local (`IndexedDB` + `localStorage`) le mémo vocal enregistré, les puces cochées, les photos compressées, le délai choisi et la signature client.
* Dès que le réseau revient, la PWA synchronise l'envoi, déclenche la transcription `faster-whisper` sur le serveur et applique le contrôle optimiste `row_version`.

---

## 8. Documents et Éditions (RG-33)

| Document | Préfixe | Canal d'émission | Contenu clé |
| :--- | :--- | :--- | :--- |
| **Bon d'enlèvement** | `BE-` | Desktop / Mobile | Adresse, article, état constaté, signature client |
| **Bon de Retour pour Réparation** | `BR-` | Desktop & **PWA Mobile** | Détail article/ligne libre, statut garantie/payant, date prévisionnelle, signature tactile |
| **Devis SAV** | `DEV-SAV-` | Desktop | Lignes chiffrées TND (3 déc.), TVA, validité, version |
| **BL de réparation** | `BL-SAV-` | Desktop | Travaux effectués, pièces, montant si payant, signature de réception |
| **Étiquette atelier** | — | Desktop | QR Code / Code-barres du `numero_dossier` |

* **RG-33 :** Séquences atomiques par `(type_document, annee, id_site)` dans `sav_sequences` (verrou transactionnel partagé entre desktop et API mobile).

---

## 9. Architecture de la Base de Données Indépendante (Modèle Relationnel v2.2)

Conventions globales : horodatage cohérent, `date_creation`, `cree_par`, `date_modification`, `modifie_par`, `row_version` sur les tables principales, `NVARCHAR` (Unicode FR/AR), montants en `DECIMAL(15,3)`.

* **Tables de référence :**
  * `sav_sites`, `sav_ref_statuts`, `sav_ref_transitions`, `sav_ref_causes_panne`, `sav_ref_garantie`, `sav_sequences`, `sav_parametres`.
  * `sav_utilisateurs` (compte, hash mot de passe, rôle, `id_agent` nullable pour lier un compte `TECHNICIEN`).
  * **`sav_ref_constats_rapides`** *(nouveau v2.2)* : `id_constat` (PK), `libelle`, `ordre`, `actif` (alimente les puces 1-tap de la PWA mobile).
* **`sav_clients` :** `id_client_sav`, `code_client_erp` (unique filtré), `est_externe`, `nom_raison_sociale`, `telephone`, `telephone_2`, `email`, `adresse`, `ville`, `gouvernorat`, `matricule_fiscal`, `date_snapshot_erp`, `a_rapprocher_erp`.
* **`sav_articles_externes` :** `id_article_ext`, `designation`, `marque_fournisseur`, `numero_serie`, `date_achat_declaree`.
* **`sav_reclamations` :** `id_reclamation`, `numero_dossier`, `id_site`, `canal_reception`, `priorite`, `source_origine`, `id_client_sav`, `numero_bc_erp`, `date_bc_erp`, `magasin_bc_erp`, `mode_intervention`, `adresse_intervention`, `statut_global`, `id_agent_affecte`, `date_reception_usine`, `date_fin_reparation`, `date_cloture`, `nb_reouvertures`, `motif_annulation`, `row_version`.
* **`sav_reclamation_lignes` :** `id_ligne`, `id_reclamation`, `type_ligne`, `code_article_erp`, `id_article_ext`, snapshots (`designation`, `famille`, `fournisseur`, `numero_serie`, `quantite`), `date_livraison_origine`, `date_fin_garantie`, `est_partie_libre`, `libelle_partie`, `description_partie`, `id_cause_panne`, `description_panne`, `diagnostic_technique`, `type_garantie_calcule`, `type_garantie_retenu`, `derogation`, `motif_derogation`, `derogation_validee_par`, `date_derogation`.
* **`sav_rendez_vous` :** `id_rdv`, `id_reclamation`, `type_rdv`, `date_debut`, `date_fin`, `id_agent`, `adresse`, `statut_rdv`, `constats_rapides` *(JSON/liste — nouveau v2.2)*, `compte_rendu`, `compte_rendu_transcription_brute` *(nouveau v2.2)*, `signature_client_chemin`, `canal_saisie` (`DESKTOP` / `MOBILE_PWA`).
* **`sav_documents` :** `id_document`, `id_reclamation`, `id_site`, `type_document`, `numero_document`, `version`, `id_document_remplace`, `date_emission`, `date_validite`, `date_retour_previsionnelle`, `droit_timbre`, `montant_ht`, `montant_tva`, `montant_ttc`, `statut_document`, `statut_reglement`, `motif_annulation`, `chemin_pdf`, `signature_client_chemin`, `canal_emission` (`DESKTOP` / `MOBILE_PWA`), `row_version`.
* **`sav_lignes_chiffrage` :** `id_ligne_chiffrage`, `id_document`, `type_prestation`, `designation_prestation`, `code_piece_erp`, `quantite`, `prix_unitaire_ht`, `remise_pct`, `taux_tva`, `cout_revient`.
* **`sav_reglements` :** `id_reglement`, `id_document`, `date_reglement`, `montant`, `mode_reglement`, `reference`, `encaisse_par`.
* **`sav_pieces_jointes` :** `id_piece_jointe`, `id_reclamation`, `id_ligne` (Nullable), `type` (`PHOTO_DEFAUT`, `PHOTO_RECEPTION`, `PHOTO_APRES`, `PREUVE_ACHAT`, **`AUDIO_CR`**, `AUTRE`), `chemin_fichier`, `nom_original`, `date_ajout`, `ajoute_par`.
* **`sav_agents`, `sav_pieces_consommees`, `sav_historique_statuts` :** conformes v2.0.

---

## 10. Pilotage, Indicateurs et Exigences Non Fonctionnelles

* **KPI 100 % base SAV :** dossiers par statut et vieillissement, retards sur date prévisionnelle, délais moyens par étape, répartition garantie/payant et visite/usine, top articles/fournisseurs en panne, coût garantie vs CA SAV, taux d'acceptation devis, taux de réouverture, absences client, charge par technicien.
* **Performance :**
  * Recherche Polysoft < 2 s ; ouverture dossier desktop < 1 s ; chargement fiche visite mobile via Tailscale < 1,5 s.
  * Transcription audio locale `faster-whisper` : cible < 5–10 s pour un mémo vocal de 30 s (traitement asynchrone non bloquant avec indicateur visuel sur la PWA).
* **Intégration Windows 10/11 :** thème natif Clair/Sombre, police `Segoe UI`, barre de titre native via `dwmapi.dll` (`DwmSetWindowAttribute`), notifications toast système, chiffrement DPAPI des secrets.
* **Pile technique :** Python 3.11+, PySide6 (desktop), FastAPI + Uvicorn (API mobile locale derrière `tailscale serve`), **`faster-whisper` + `ffmpeg`** (STT local Option B), PWA HTML/JS sans dépendance de store, `pyodbc` / SQLAlchemy, Alembic, ReportLab / Qt `QPdfWriter`.

---

## 11. Phasage Proposé

| Phase | Contenu |
| :--- | :--- |
| **Phase 0 — Contrats** | `models.py` (DTO, `Decimal(15,3)`, machine à états, champs audio/constats/signature), RBAC, fixtures de test Polysoft |
| **Phase 1 — Cœur SAV** | Connexion Polysoft lecture seule + Gateway, création Cas A/B/C + multi-lignes + ligne libre, calcul garantie (`BLBR`), circuits desktop, `BR-` / `BL-SAV-`, historique, rôles, table `sav_ref_constats_rapides` |
| **Phase 2 — Payant & Mobile Terrain (« Zéro Clavier » + STT Local)** | Devis versionnés, règlements multi-modes, RDV & photos compressées, exports comptable & stock, **API FastAPI + PWA 3 écrans via Tailscale (`tailscale serve`), constats rapides, dictée audio transcrite localement par `faster-whisper` (Option B), signature tactile et création directe `BR-`** |
| **Phase 3 — Pilotage & Terrain Avancé** | Tableau de bord KPI (`pyqtgraph`), rapprochement hors-ligne (`RG-18`), étiquettes QR, notifications Windows/WhatsApp, **file d'attente hors-ligne IndexedDB (audio + formulaire)**, reformulation locale optionnelle (Ollama), durcissement ACLs Tailscale |

---

## Annexe A — Dictionnaire de correspondance Polysoft (Intégré depuis `kpi_dashboard_v3.py`)

| Entité logique SAV | Table Polysoft | Colonnes connues / à confirmer | Rôle dans le module SAV |
| :--- | :--- | :--- | :--- |
| **Entête BC** | `BCDVCLI` *(confirmée)* | `typfac='BC'`, `annuler='0'`, `datfac`, `Datbc`, `DateLiv`, `mntbon`, `TotAcmpt`, `TotLivre`, n° BC, code client, dépôt | Cas B recherche BC, snapshot commande |
| **Lignes BC** | `BCDVCLIL` *(à confirmer)* | n° BC, code article, désignation, quantité, prix | Sélection multi-articles du BC |
| **Livraison (BL)** | `BLBR` *(confirmée)* | `typfac IN ('BL','TV')`, `annuler='0'`, **`datfac`** (date livraison effective), `mntbon`, `reste` | **Point de départ du calcul de garantie (RG-19)** |
| **Règlements** | `REGCLI` *(confirmée)* | `numcais`, `mntreg`, `modreg` | Consultation historique règlements en lecture seule |
| **Fiche Client** | `CLIENT` *(à confirmer)* | Code client, raison sociale, téléphone(s), adresse, matricule fiscal | Cas A recherche client, snapshot client |
| **Articles / Pièces** | `ARTICLE` *(à confirmer)* | Code article, désignation, famille, fournisseur, prix, garantie | Catalogue pièces de rechange & garantie |

---

## Annexe B — Déploiement Réseau Mobile via Tailscale (Zéro port ouvert)

1. **Sur le serveur Windows hébergeant la base SAV et `faster-whisper` :**
   * Installer Tailscale Windows et connecter la machine au tailnet avec le tag `tag:sav-server`.
   * Vérifier la disponibilité de `ffmpeg` dans le `PATH` et pré-télécharger le modèle `faster-whisper` (`medium` ou `large-v3-turbo`) en local.
   * Lancer FastAPI uniquement en boucle locale : `uvicorn mobile_api:app --host 127.0.0.1 --port 8000`.
   * Activer le reverse-proxy HTTPS natif Tailscale :
     ```powershell
     tailscale serve --bg 8000
     ```
   * L'application mobile devient accessible uniquement sur le tailnet à l'adresse `https://<nom-serveur>.<tailnet>.ts.net` avec certificat TLS valide.
2. **Sur les smartphones des agents techniques :**
   * Installer l'application **Tailscale** (Google Play / App Store), connecter l'appareil (`tag:sav-mobile`).
   * Ouvrir l'URL `https://<nom-serveur>.<tailnet>.ts.net` dans Chrome / Safari et sélectionner **« Ajouter à l'écran d'accueil »**.
   * Autoriser l'accès au **microphone** et à la **caméra** lors de la première utilisation.
3. **Exemple de règle ACL Tailscale (principe du moindre privilège) :**
   ```json
   {
     "tagOwners": {
       "tag:sav-server": ["autogroup:admin"],
       "tag:sav-mobile": ["autogroup:admin"]
     },
     "acls": [
       {
         "action": "accept",
         "src": ["tag:sav-mobile"],
         "dst": ["tag:sav-server:443"]
       }
     ]
   }
   ```

---

## Annexe C — Décisions à trancher avant démarrage

1. **Facture SAV (§5.4 / RG-31) :** validation de l'Option 1 (export vers Polysoft) par la comptabilité.
2. **Garantie (§3.1) :** confirmation de la présence de la durée de garantie dans `ARTICLE` ou alimentation initiale de `sav_ref_garantie`.
3. **Contrat Polysoft (RG-04) :** confirmation de l'accès SQL lecture seule.
4. **SGBD de la base SAV (§1.5) :** choix définitif entre SQL Server (base distincte) et PostgreSQL pour supporter les accès simultanés bureau + smartphones.
5. **Flotte Tailscale :** compte unique partagé par profil ou comptes individuels par agent (gratuit jusqu'à 3 utilisateurs / 100 appareils sur le plan Personal de Tailscale).
6. **Dimensionnement STT local (`faster-whisper`) :** vérifier si le serveur Windows dispose d'un GPU NVIDIA (modèle `large-v3-turbo` en `float16`, < 2 s) ou uniquement CPU (modèle `medium` ou `small` en `int8`, ~5–8 s), et décider si la reformulation optionnelle par LLM local (Ollama) est activée en Phase 3.