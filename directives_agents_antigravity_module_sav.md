# AGENTS.md — Directives d'Orchestration Swarm (Module SAV Polysoft + Mobile Tailscale & STT Local)

> **Version :** 2.3 — Architecture Agent-First (Antigravity / Swarm Development à 5 Agents)
>
> **Cible :** Module autonome de Suivi des Après-Ventes (SAV) connecté en lecture seule à l'ERP **Polysoft** (MS SQL Server) + Accès Mobile Terrain simplifié (« Zéro Clavier » + STT local `faster-whisper`) via **Tailscale**
>
> **Écosystème :** Python 3.11+ · PySide6 (Desktop Windows 10/11) · FastAPI + PWA (Mobile Terrain) · **`faster-whisper` + `ffmpeg`** (STT local FR/AR) · Tailscale (`tailscale serve` HTTPS, zéro port ouvert) · MS SQL Server (`pyodbc`) · Base SAV indépendante (SQL Server / PostgreSQL ; SQLite tests)

---

## 1. Mission & Périmètre du Projet

Concevoir et livrer une suite logicielle professionnelle permettant :

1. **Au bureau / atelier (Desktop PySide6) :** accueil SAV (Cas A/B/C, multi-lignes, lignes libres), calcul de garantie depuis Polysoft, devis payants TND, règlements, pièces consommées et pilotage KPI.
2. **Sur le terrain (Smartphone agent via PWA « zéro clavier » sur Tailscale) :** consultation des visites à domicile du jour, qualification par **puces de constats rapides (1 tap)**, **compte-rendu dicté à la voix transcrit automatiquement en texte en local (`faster-whisper`)**, prise de photos, signature tactile du client et **création immédiate d'un Bon de Retour (`BR-`)** si le matériel doit rentrer en usine.

### Hors périmètre strict
* Toute écriture dans la base ERP Polysoft (stock, facturation fiscale légale, comptabilité, clients/articles ERP).
* Toute création d'objet SQL dans Polysoft (`CREATE VIEW`, `CREATE INDEX`, `CREATE PROCEDURE`, `CREATE TRIGGER`).
* Toute ouverture de port entrant sur le routeur ou exposition publique directe sur Internet.
* Tout appel à un service cloud externe pour la reconnaissance vocale (Google Speech, Apple Dictation, OpenAI API, etc.) — **Option B 100 % locale obligatoire**.

---

## 2. Règles d'Or Non-Négociables (Hard Constraints)

Tout agent doit vérifier ces **10 garde-fous** avant de clôturer une tâche :

1. **Isolation ERP absolue (`RG-01` à `RG-04`) :**
   * Connexion Polysoft via un compte SQL dédié (`sav_reader`) avec `SELECT` par liste blanche et `DENY INSERT, UPDATE, DELETE, ALTER, EXECUTE`.
   * Tout accès Polysoft passe exclusivement par `erp_gateway.py`. **Interdiction absolue** d'importer `erp_gateway.py` dans `mobile_api.py` ou `stt_service.py`.
   * Requêtes non bloquantes : `SET LOCK_TIMEOUT 3000`, `WITH (NOLOCK)` en recherche interactive, `TOP N`, colonnes explicites, requêtes paramétrées (`?`).

2. **Sécurité sur le mapping dynamique (`RG-06`) :**
   * Les noms de tables/colonnes Polysoft (`BCDVCLI`, `BCDVCLIL`, `BLBR`, `REGCLI`, `CLIENT`, `ARTICLE`) viennent de `erp_config.json`.
   * Validation regex stricte (`^[A-Za-z_][A-Za-z0-9_]*$`) + échappement `[identifiant]` avant toute interpolation SQL.

3. **Précision monétaire TND (`RG-28`) :**
   * **Interdiction d'utiliser `float`** pour tout montant financier. Utiliser `decimal.Decimal` quantifié à `Decimal('0.001')` (`ROUND_HALF_UP`) via `to_tnd()` dans `models.py` et `DECIMAL(15,3)` en base.
   * TVA (7 %, 13 %, 19 %), droit de timbre et retenues paramétrables via `sav_parametres`.

4. **Réactivité UI & Threading PySide6 :**
   * Aucune requête SQL, génération PDF ou compression d'image sur le thread principal Qt. Utiliser `QThread` / `QRunnable` (`ui/workers.py`).

5. **Snapshots & Mode dégradé (`RG-09`, `RG-10`) :**
   * À la sélection d'un client/BC/article Polysoft, copier les données clés dans la base SAV afin que le desktop et le smartphone fonctionnent même si Polysoft est hors ligne.
   * Bandeau « Mode dégradé — ERP hors ligne » sur le desktop en cas de perte de connexion Polysoft.

6. **Intégrité, Concurrence & Audit (`RG-11`, `RG-22`, `RG-33`) :**
   * Aucune suppression physique (`DELETE`) sur dossiers, documents ou règlements.
   * Contrôle d'accès concurrent optimiste (`row_version`) obligatoire sur `sav_reclamations` et `sav_documents` (critique pour les écritures simultanées Bureau + Smartphones).
   * Séquences atomiques transactionnelles (`sav_sequences`) partagées entre desktop et API mobile (`SAV-`, `BE-`, `BR-`, `DEV-SAV-`, `BL-SAV-`).
   * Validation systématique des transitions via `verifier_transition()` (`models.py`) et trace dans `sav_historique_statuts`.

7. **Secrets & Conformité (Loi tunisienne n° 2004-63) :**
   * Aucun secret en clair dans le dépôt. Utiliser Windows DPAPI (`dpapi_encrypt`/`dpapi_decrypt`) ou `.env` (exclu par `.gitignore`).
   * Encodage Unicode intégral (`UTF-8` / `NVARCHAR`) pour le français et l'arabe.

8. **Intégration native Windows 10/11 :**
   * Thèmes Windows Clair/Sombre (`Segoe UI`), barre de titre native via `dwmapi.dll` (`DwmSetWindowAttribute`), notifications toast Windows (`ui/windows_native.py`).

9. **Accès Mobile Terrain & Sécurité Tailscale (`RG-34` à `RG-36`) :**
   * `mobile_api.py` (FastAPI / Uvicorn) écoute **strictement sur `127.0.0.1:8000`** (jamais `0.0.0.0`).
   * Exposition uniquement via `tailscale serve --bg 8000` (HTTPS natif `*.ts.net` requis pour le micro, la caméra et la PWA, **zéro port ouvert** sur le routeur).
   * Authentification JWT obligatoire (`Authorization: Bearer <token>`) ; un technicien mobile ne peut consulter ou modifier que les dossiers où `id_agent_affecte` correspond à son compte.
   * Ergonomie **3 écrans « zéro clavier »** : puces `sav_ref_constats_rapides`, délais prévisionnels prédéfinis (`+3j`, `+7j`, `+15j`), micro, caméra, signature Canvas.

10. **Transcription Audio → Texte 100 % Locale — Option B (`RG-37`, `RG-38`) :**
    * Capture navigateur standard `MediaRecorder` (`webm` / `mp4`) compatible Android et iOS (ne pas dépendre de Web Speech API).
    * Exécution locale via **`faster-whisper`** (`stt_service.py`) dans un pool de workers dédié (`ThreadPoolExecutor` / file asynchrone) pour ne jamais bloquer la boucle d'événements FastAPI.
    * Aucun appel STT externe. Archivage obligatoire du fichier audio sur disque en pièce jointe `AUDIO_CR` (jamais de BLOB en base) et conservation de `compte_rendu_transcription_brute` dans `sav_rendez_vous`.
    * Durée maximale et taille de fichier audio bornées côté API (ex. max 120 s / 5 Mo, validation MIME/extension) pour protéger le serveur.

---

## 3. Architecture Cible & Matrice de Propriété Exclusive (Swarm Ownership)

Chaque agent dispose d'un périmètre d'écriture exclusif pour éliminer tout conflit de fusion lors du développement parallèle. `models.py` constitue le contrat immuable partagé après la Phase 0.

```text
sav_module/
├── AGENTS.md                     # Directives globales (Orchestrateur)
├── cahier_des_charges_sav.md     # Spécifications v2.2 (Référence)
├── erp_config.json               # Dictionnaire tables/colonnes Polysoft (@agent-erp)
├── models.py                     # Contrats DTO / Enums / Calculs TND (@agent-arch, verrouillé post-Phase 0)
├── erp_gateway.py                # Passerelle SQL Server Polysoft Read-Only (@agent-erp)
├── sav_database.py               # Couche persistance SAV, transactions, workflow (@agent-db)
├── sav_security.py               # Auth bcrypt/JWT, RBAC 5 rôles, DPAPI, Audit (@agent-db)
├── migrations/                   # Migrations versionnées Alembic/SQL (@agent-db)
├── sav_main.py                   # Point d'entrée & Fenêtre principale PySide6 (@agent-ui)
├── ui/
│   ├── themes.py                 # QSS Clair/Sombre Fluent Windows 11 (@agent-ui)
│   ├── windows_native.py         # API Win32/DWM (barre titre, toast) (@agent-ui)
│   ├── workers.py                # QThread workers asynchrones (@agent-ui)
│   ├── wizard_reclamation.py     # Création Cas A / B / C + Lignes libres (@agent-ui)
│   ├── dialog_devis.py           # Devis versionnés, règlements, dérogations (@agent-ui)
│   ├── dialog_rdv.py             # Agenda & conflits techniciens + lecteur audio CR (@agent-ui)
│   └── tab_dashboard.py          # Tableau de bord KPI SAV (PyQtGraph) (@agent-ui)
├── mobile_api.py                 # API FastAPI locale (127.0.0.1:8000) derrière Tailscale (@agent-mobile)
├── stt_service.py                # Service STT local faster-whisper + worker async + cleanup optionnel (@agent-mobile)
├── mobile_web/                   # PWA Mobile Terrain 3 écrans « Zéro Clavier » (@agent-mobile)
│   ├── index.html                # Écrans : 1) Visites, 2) Constats/Micro/Photos, 3) Sortie/Signature/BR
│   ├── manifest.json             # Manifest PWA installable Android/iOS
│   ├── sw.js                     # Service Worker (cache shell + résilience réseau)
│   └── app.js                    # MediaRecorder audio, puces 1-tap, Canvas signature, file IndexedDB
├── deploy/
│   ├── tailscale_setup.md        # Procédure serveur Windows (Tailscale + faster-whisper) + smartphones (@agent-mobile)
│   └── tailscale_acl.json        # Politique ACL Tailscale moindre privilège (@agent-mobile)
├── docs_generator.py             # Génération PDF (BE, BR avec signature, DEV-SAV, BL-SAV, QR) (@agent-qa)
├── exports.py                    # Exports comptable Polysoft (RG-31) & Stock (RG-32) (@agent-qa)
└── tests/
    ├── conftest.py               # Fixtures DB + Mock Polysoft (@agent-qa)
    ├── test_erp_gateway.py       # Tests Read-Only, NOLOCK, mode dégradé (@agent-erp / @agent-qa)
    ├── test_sav_database.py      # Tests workflow, Decimal(15,3), row_version (@agent-db / @agent-qa)
    ├── test_stt_service.py       # Tests stt_service.py avec mock faster-whisper + validation audio (@agent-mobile)
    ├── test_mobile_api.py        # Tests JWT, périmètre agent, audio-cr, CR, création BR mobile (@agent-mobile)
    └── test_e2e_workflow.py      # Scénarios complets Desktop + Mobile (@agent-qa)
```

### Topologie de l'Essaim (5 Agents)

| Agent ID | Rôle | Écriture exclusive | Lecture autorisée |
| :--- | :--- | :--- | :--- |
| **`@agent-arch`** | Orchestrateur & Contrats | `models.py`, `AGENTS.md`, `requirements.txt` | Tout le dépôt |
| **`@agent-erp`** | Ingénieur Passerelle Polysoft | `erp_config.json`, `erp_gateway.py`, `tests/test_erp_gateway.py` | `models.py` |
| **`@agent-db`** | Architecte Base SAV & Sécurité | `sav_database.py`, `sav_security.py`, `migrations/*`, `tests/test_sav_database.py` | `models.py` |
| **`@agent-ui`** | Développeur Desktop PySide6 | `sav_main.py`, `ui/*` | `models.py`, signatures `erp_gateway`, `sav_database`, `docs_generator` |
| **`@agent-mobile`** | Ingénieur Mobile FastAPI/PWA, STT Local & Tailscale | `mobile_api.py`, `stt_service.py`, `mobile_web/*`, `deploy/*`, `tests/test_mobile_api.py`, `tests/test_stt_service.py` | `models.py`, `sav_database.py`, `sav_security.py`, `docs_generator.py` *(jamais `erp_gateway.py`)* |
| **`@agent-qa`** | Auditeur QA, PDF & Exports | `docs_generator.py`, `exports.py`, `tests/conftest.py`, `tests/test_e2e_workflow.py` | Tout le dépôt |

---

## 4. Contrats d'Interface & Données Connues

### 4.1 Mapping Polysoft confirmé (`kpi_dashboard_v3.py`)
* **`BCDVCLI`** : En-têtes BC (`typfac = 'BC'`, `annuler = '0'`, `datfac`, `Datbc`, `DateLiv`, `mntbon`, `TotAcmpt`, `TotLivre`).
* **`BCDVCLIL`** : Lignes BC (code article, désignation, quantité, prix).
* **`BLBR`** : Bons de Livraison (`typfac IN ('BL', 'TV')`, `annuler = '0'`, **`datfac`** = point de départ garantie, `mntbon`, `reste`).
* **`REGCLI`** : Règlements (`numcais`, `mntreg`, `modreg`).
* **`CLIENT` / `ARTICLE`** : Tables référentielles confirmées via `discover_schema()` (lecture `INFORMATION_SCHEMA`).

### 4.2 Contrat `erp_gateway.py` (Desktop uniquement)
```python
rechercher_clients(query: str, limit: int = 30) -> list[ERPClientDTO]
get_client(code_client: str) -> ERPClientDTO | None
rechercher_bc(numero_bc: str | None = None, code_client: str | None = None, limit: int = 50) -> list[ERPBonCommandeDTO]
get_lignes_bc(numero_bc: str) -> list[ERPLigneBCDTO]
get_date_livraison_effective(numero_bc: str, code_article: str | None = None) -> date | None
rechercher_pieces_catalogue(query: str, limit: int = 30) -> list[ERPArticleDTO]
check_health() -> dict  # {"status": "ONLINE" | "DEGRADED", "latency_ms": int}
```

### 4.3 Contrat API Mobile `mobile_api.py` & `stt_service.py` (Exposés via `tailscale serve --bg 8000`)

Tous les endpoints (hors `/api/auth/login` et `/api/health`) requièrent un JWT valide lié à un utilisateur `TECHNICIEN`, `RESPONSABLE_SAV` ou `ADMIN` :

| Méthode & Route | Description | Contrôle métier |
| :--- | :--- | :--- |
| `POST /api/auth/login` | Authentifie l'agent (`bcrypt`) et délivre un JWT | Journalise la connexion |
| `GET /api/visites/constats-rapides` | Retourne la liste active des puces 1-tap (`sav_ref_constats_rapides`) | Cacheable côté PWA |
| `GET /api/visites/mes-visites` | Liste les dossiers affectés à l'agent (`RDV_VISITE_PLANIFIE` / `VISITE_EFFECTUEE`) | Filtre strict sur `id_agent_affecte` |
| `GET /api/visites/{id_reclamation}` | Détail complet depuis les snapshots (client, adresse, lignes, photos d'accueil, `row_version`) | Zéro appel ERP |
| `POST /api/visites/{id_reclamation}/statut-rdv` | Signale `CLIENT_ABSENT` ou `REPORTE` (avec photo optionnelle, sans clavier obligatoire) | Met à jour `sav_rendez_vous` |
| `POST /api/visites/{id_reclamation}/audio-cr` | Reçoit un mémo vocal (`webm`/`mp4`, max 5 Mo / 120 s), l'archive sur disque (`AUDIO_CR`), lance `faster-whisper` en worker asynchrone et renvoie `{transcription_brute, compte_rendu_propose, langue_detectee, id_piece_jointe}` | 100 % local (Option B), jamais bloquant |
| `POST /api/visites/{id_reclamation}/compte-rendu` | Enregistre `constats_rapides`, `compte_rendu`, `compte_rendu_transcription_brute`, signature client (PNG), et transitionne vers `VISITE_EFFECTUEE`, `CLOTURE_LIVRE` ou `ATTENTE_ACCORD_DEVIS` | Vérifie `row_version`, `verifier_transition()` et verrou `RG-30` |
| `POST /api/visites/{id_reclamation}/bon-retour` | Accepte `constats_rapides`, `compte_rendu`, `date_retour_previsionnelle` (ou puce délai `+3j`/`+7j`/`+15j`), `emporte_immediatement` (bool) et signature tactile -> crée le `BON_RETOUR` (`BR-`) atomique, génère le PDF et passe en `BON_RETOUR_EMIS` ou `ENLEVEMENT_PLANIFIE` | Utilise `sav_sequences` + `docs_generator.py` |
| `POST /api/visites/{id_reclamation}/photos` | Upload multipart de photos caméra (`PHOTO_DEFAUT`, `PHOTO_APRES`) | Compression JPEG auto <= 1920 px |
| `GET /api/documents/{id_document}/pdf` | Téléchargement sécurisé du PDF `BR-` pour partage WhatsApp au client sur place | Vérifie que le document appartient à un dossier de l'agent |

**Contrat interne `stt_service.py` :**
```python
class LocalSTTService:
    def __init__(self, model_size: str = "medium", device: str = "auto", compute_type: str = "int8") -> None: ...
    async def transcribe_file(self, audio_path: str, language_hint: str | None = None) -> dict:
        # Retourne {"transcription_brute": str, "compte_rendu_propose": str, "language": str, "duration_sec": float}
        ...
```

---

## 5. Plan d'Implémentation Partitionné (Phases & Barrières de Sync)

> **Règle d'exécution Swarm :** Les tâches d'une même phase s'exécutent **en parallèle**. La phase `N+1` démarre uniquement après validation de la **Gate** de la phase `N`.

### PHASE 0 — Fondations & Contrats (`@agent-arch` + `@agent-qa`)
1. Mettre à jour `models.py` avec les extensions v2.2 : `TypePieceJointe.AUDIO_CR`, `constats_rapides`, `compte_rendu_transcription_brute`, `signature_client_chemin`, `canal_saisie` sur `SAVRendezVous` et `signature_client_chemin` / `canal_emission` sur `SAVDocument`.
2. Mettre en place `tests/conftest.py` (base SAV de test + simulateur SQLite Polysoft `BCDVCLI`, `BCDVCLIL`, `BLBR`, `REGCLI`, `CLIENT`, `ARTICLE`).
* **Gate 0 :** `pytest --collect-only` OK + imports `models.py` validés.

### PHASE 1 — Cœur Opérationnel Desktop & Passerelle ERP (Parallèle — 4 Agents)
* **`@agent-erp` :** `erp_config.json`, validation regex anti-injection, recherches indexées (Cas A/B), `BLBR.datfac` (garantie), mode dégradé.
* **`@agent-db` :** Schéma relationnel complet (incluant `sav_utilisateurs`, `sav_ref_constats_rapides` pré-rempli, `AUDIO_CR`, colonnes audio/constats/signature), contraintes `CHECK`, contrôle doublons `RG-17`, séquences atomiques `RG-33`, `row_version`, `sav_security.py` (`bcrypt` + génération/validation JWT).
* **`@agent-ui` :** `ui/themes.py` (Windows 11 Clair/Sombre), `ui/windows_native.py` (DWM), `ui/workers.py`, `sav_main.py`, `ui/wizard_reclamation.py` (Cas A/B/C, multi-lignes, lignes libres, 2 circuits).
* **`@agent-qa` :** `docs_generator.py` (`BR-` avec incrustation de l'image signature PNG, `BL-SAV-`), tests statiques garantissant 0 écriture vers Polysoft.
* **Gate 1 :** `pytest` 100 % vert (Cas A/B/C, ligne libre, circuits Visite & Usine, mode dégradé).

### PHASE 2 — Cycle Commercial Payant & Mobile Terrain (« Zéro Clavier » + STT Local `faster-whisper`) (Parallèle — 5 Agents)
* **`@agent-erp` :** `rechercher_pieces_catalogue` (`ARTICLE`) et consultation lecture seule `REGCLI`.
* **`@agent-db` :** Devis versionnés `RG-27`, calculs `Decimal(15,3)` `RG-28`, règlements multi-modes `RG-29`, verrou remise `RG-30`, table `sav_rendez_vous` avec détection de conflits, `sav_pieces_consommees`, `sav_pieces_jointes` (incluant `AUDIO_CR`).
* **`@agent-ui` :** `ui/dialog_devis.py`, `ui/dialog_rdv.py` (affichage des constats rapides, de la transcription brute/validée, de la signature client et bouton d'écoute du mémo audio `AUDIO_CR`), panneau pièces jointes avec compression JPEG auto.
* **`@agent-mobile` :**
  * Développer `stt_service.py` (Option B : `faster-whisper` local dans un `ThreadPoolExecutor` dédié, support FR + arabe tunisien, chargement lazy/singleton du modèle, validation taille/format audio).
  * Développer `mobile_api.py` (FastAPI bound sur `127.0.0.1:8000`, JWT, endpoints §4.3 dont `/constats-rapides`, `/audio-cr` et `/bon-retour`, zéro import `erp_gateway.py`).
  * Développer `mobile_web/` (PWA 3 écrans « zéro clavier » : login, Mes visites du jour avec Appel/GPS/Absent, écran Constat avec puces 1-tap + bouton Micro `MediaRecorder` + Caméra directe, écran Sortie avec puces délai `+3j`/`+7j`/`+15j` + Canvas signature + génération/partage PDF `BR-`).
  * Rédiger `deploy/tailscale_setup.md` et `deploy/tailscale_acl.json` (`tailscale serve --bg 8000`, installation `ffmpeg` + préchargement modèle `faster-whisper`, service Windows Uvicorn).
  * Écrire `tests/test_stt_service.py` (mock `faster-whisper`) et `tests/test_mobile_api.py` (isolation technicien, upload audio + archivage `AUDIO_CR`, rejet `row_version` obsolète, création atomique `BR-`, verrou `RG-30`).
* **`@agent-qa` :** Édition PDF `DEV-SAV-` et `BE-`, `exports.py` (export comptable Polysoft Option 1 `RG-31` + état sorties stock `RG-32`), tests d'intégration Bureau <-> Mobile.
* **Gate 2 :** Calculs TND exacts au millime, tests E2E complets incluant une visite créée au bureau -> dictée audio + constats rapides + `BR-` créés via `mobile_api.py` -> réception en usine au bureau ; vérification qu'aucun port n'est lié à `0.0.0.0` et qu'aucun appel STT cloud externe n'existe.

### PHASE 3 — Pilotage KPI, Hors-Ligne Mobile & Audit Final (Parallèle — 5 Agents)
* **`@agent-db` :** Requêtes KPI 100 % base SAV (retards, délais, coût garantie vs CA, taux acceptation/réouverture, top pannes), `rapprocher_client_erp()` (`RG-18`), réouverture tracée (`RG-24`).
* **`@agent-ui` :** `ui/tab_dashboard.py` (`pyqtgraph`), notifications toast Windows natives, envoi de messages client (SMS / WhatsApp lors du passage à `REPARE`), écran d'administration de `sav_ref_constats_rapides`.
* **`@agent-mobile` :** File d'attente hors-ligne **IndexedDB + Service Worker** (`sw.js`) stockant les mémos audio, photos et signatures en zone sans 4G/5G avec resynchronisation automatique ; option de reformulation locale (Ollama) activable par paramètre ; partage natif Web Share API du PDF `BR-` vers WhatsApp ; rate-limiting sur `/api/auth/login`.
* **`@agent-qa` :** Étiquettes atelier QR Code, audit sécurité final (vérification `tailscale_acl.json`, 0 fuite audio cloud, absence de données personnelles dans les logs, couverture >= 80 % sur la logique métier), packaging Windows.
* **Gate 3 :** Couverture >= 80 %, zéro vulnérabilité critique, guide de mise en production Tailscale + `faster-whisper` validé.

---

## 6. Intégration MCP & Artefacts Antigravity

* **MCP SQL Server (Polysoft) :** Lecture seule stricte (`INFORMATION_SCHEMA`, `sys.indexes`, `TOP 5`) réservée à `@agent-erp`.
* **Artefacts obligatoires :** Avant chaque phase, l'orchestrateur produit un *Implementation Plan* ; en fin de phase, `@agent-qa` produit un *Walkthrough* incluant la sortie brute de `pytest` et la checklist des règles `RG-01` à `RG-38`.

---

## 7. Prompts de Lancement Rapide (Prêts à coller dans Antigravity)

* **Lancer Phase 1 (4 agents) :**
  > *"Lis `AGENTS.md` et `models.py`. Lance la Phase 1 en mode Swarm avec `@agent-erp`, `@agent-db`, `@agent-ui` et `@agent-qa` en respectant strictement la matrice de propriété des fichiers et les 10 Hard Constraints (incluant la table `sav_ref_constats_rapides` et `AUDIO_CR`). Valide la Gate 1 (`pytest -v`) avant d'aller plus loin."*

* **Lancer Phase 2 (5 agents — Payant + Mobile Zéro Clavier & STT Local Option B) :**
  > *"Lis `AGENTS.md`. Lance la Phase 2 en mode Swarm avec les 5 agents (`@agent-erp`, `@agent-db`, `@agent-ui`, `@agent-mobile`, `@agent-qa`). Assure-toi que `mobile_api.py` écoute strictement sur `127.0.0.1:8000` (pour `tailscale serve --bg 8000`), n'importe jamais `erp_gateway.py`, implémente la PWA 3 écrans zéro-clavier (puces constats rapides, délais `+3j`/`+7j`/`+15j`, signature tactile) et utilise l'Option B (`stt_service.py` avec `faster-whisper` local en worker asynchrone + archivage disque `AUDIO_CR`). Valide la Gate 2."*

* **Lancer Phase 3 (5 agents — KPI, Hors-Ligne Audio & Finition) :**
  > *"Lis `AGENTS.md`. Lance la Phase 3 en mode Swarm (tableau de bord KPI, rapprochement hors-ligne, file d'attente IndexedDB pour audio/photos hors-ligne, reformulation locale optionnelle, partage PDF WhatsApp, étiquettes QR et audit final). Valide la Gate 3."*

---

## 8. Definition of Done (DoD) — Checklist de Clôture

* [ ] Annotations de type Python, docstrings en français et linting (`ruff`) sans erreur.
* [ ] Zéro requête bloquante sur le thread principal PySide6 ; transcription `faster-whisper` exécutée hors de la boucle d'événements FastAPI.
* [ ] Tous les calculs financiers utilisent `Decimal('0.001')` (zéro `float`).
* [ ] `mobile_api.py` lié uniquement à `127.0.0.1:8000`, documenté pour `tailscale serve`, totalement isolé de `erp_gateway.py` et sans aucun appel STT cloud externe.
* [ ] Tous les médias mobiles (photos JPEG, signatures PNG, mémos vocaux `AUDIO_CR`) stockés sur disque uniquement (zéro BLOB en base).
* [ ] Aucun secret en clair ; `.env` et `erp_config.json` ignorés par Git.
* [ ] `pytest -v` passe à 100 % sur l'ensemble des suites (Desktop, ERP, DB, STT local et Mobile API).