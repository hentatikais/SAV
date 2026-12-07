# Déploiement Mobile Terrain via Tailscale + STT Local (`faster-whisper`)

> **Architecture Zéro Port Ouvert (RG-34 / RG-37) :**
> L'API mobile écoute **strictement sur `127.0.0.1:8000`**. Aucune ouverture de port n'est requise sur le routeur ou le pare-feu Windows.

## 1. Préparation du Serveur Windows SAV

1. **Installer Tailscale Windows** et connecter la machine au tailnet avec le tag `tag:sav-server`.
2. **Installer `ffmpeg`** et vérifier sa présence dans le `PATH` :
   ```powershell
   ffmpeg -version
   ```
3. **Pré-télécharger le modèle `faster-whisper` en local** (Option B, 100 % hors-ligne) :
   ```powershell
   python -c "from faster_whisper import WhisperModel; WhisperModel('medium', device='auto', compute_type='int8')"
   ```
   *(Sur serveur avec GPU NVIDIA CUDA, utiliser `large-v3-turbo` avec `compute_type='float16'`.)*
4. **Définir la clé secrète JWT** dans les variables d'environnement système Windows :
   ```powershell
   [Environment]::SetEnvironmentVariable("SAV_JWT_SECRET", "<votre-cle-aleatoire-64-hex>", "Machine")
   ```
5. **Lancer le serveur ASGI localement (boucle locale uniquement)** :
   ```powershell
   uvicorn mobile_api:app --host 127.0.0.1 --port 8000
   ```
6. **Activer le reverse-proxy HTTPS natif Tailscale** :
   ```powershell
   tailscale serve --bg 8000
   tailscale serve status
   ```
   L'interface PWA est désormais accessible uniquement dans le tailnet sur :
   `https://<nom-serveur>.<votre-tailnet>.ts.net`

## 2. Application de la Politique ACL Tailscale (Moindre Privilège)

Copier le contenu de `deploy/tailscale_acl.json` dans la console d'administration Tailscale (**Access Controls**) afin que seuls les téléphones `tag:sav-mobile` puissent joindre le port `443` de `tag:sav-server`.

## 3. Configuration des Smartphones Techniciens (Android & iOS)

1. Installer l'application **Tailscale** depuis Google Play / App Store et connecter l'appareil avec `tag:sav-mobile`.
2. Ouvrir `https://<nom-serveur>.<votre-tailnet>.ts.net` dans Chrome (Android) ou Safari (iOS).
3. Choisir **« Ajouter à l'écran d'accueil »** pour installer la PWA.
4. Autoriser l'accès au **microphone** (dictée `faster-whisper`) et à l'**appareil photo** lors de la première visite.
5. En cas de perte d'un téléphone, révoquer l'appareil en un clic dans la console Tailscale.
