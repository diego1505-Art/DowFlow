# Rapport de validation d'intégration — DowFlow

> Date : 2 décembre 2026
> Branche : `main`
> Périmètre : cinq commits d'intégration, MediaFusion, Source Manager DMM,
> shell Electron et interactions entre moteurs.
> Environnement : Windows 11 Home 10.0.26300, Python 3.14.3, Node 24.14.1,
> dépôt `C:\Users\diego\Desktop\DowFlow-main`.

## 0. Verdict

**L'intégration est cohérente côté code et testée sur les services réellement
présents, mais elle n'est pas validée de bout en bout pour MediaFusion, les
providers Debrid réels et la distribution commerciale.**

Points favorables :

- les cinq commits sont propres, sans fichier utilisateur suivi ni écrasé ;
- la suite Python complète passe : **269 tests, 1 warning, 11 subtests** ;
- Comet, LooStream, Keyless, Stremio Web et DowFlow Extension répondent
  réellement sur cette machine ;
- un moteur en panne (MediaFusion) n'empêche pas les autres moteurs de
  répondre ;
- le Source Manager conserve ses données après redémarrage et ne divulgue pas
  les clés dans les réponses HTTP ou les logs ;
- Electron se compile, se lance, expose un preload minimal et communique
  réellement avec le backend Flask via `musicSettings()`.

Points bloquants ou non vérifiés :

- **MediaFusion n'a pas été démarré** : Docker Desktop, WSL2 et le moteur Linux
  sont absents. Les migrations PostgreSQL, Redis, l'API et le worker réels ne
  sont pas validés ;
- **aucun compte Debrid réel** n'est disponible : les trois providers sont
  testés sur contrats HTTP simulés, pas contre Real-Debrid, AllDebrid ou TorBox ;
- **la licence Liner interdit la redistribution publique** sans autorisation
  écrite : c'est un risque juridique bloquant pour une distribution DowFlow ;
- un test Vitest sur 1 064 échoue sous Windows car le processus n'a pas le
  privilège de création de lien symbolique (`EPERM`) ; le test n'a pas été
  supprimé ni contourné.

## 1. Niveaux de preuve

Ce rapport distingue volontairement quatre niveaux. Un test d'un niveau ne vaut
pas validation du niveau supérieur.

| Niveau | Ce qui est réellement exercé | Ce qui ne l'est pas |
|---|---|---|
| Unitaire | fonctions Python, parseurs, stores SQLite, classes providers avec `httpx.MockTransport` | réseau, comptes, service distant |
| HTTP local | routes FastAPI sur `127.0.0.1:8097`, avec copies temporaires des données | providers Debrid réels, MediaFusion |
| Service réel | Comet 8000, LooStream 7002, Keyless 7010, Stremio Web 8080, DowFlow Extension 8090, Flask 5001 | MediaFusion 8010, WAStream 7000, comptes Debrid |
| Interactif | fenêtre Electron, preload, IPC, toujours-au-premier-plan, appel Electron → Flask | revue visuelle exhaustive, lecture vidéo |

**Aucun test avec `MockTransport` n'est présenté comme un test de service réel.**
Les réponses des providers Debrid n'ont pas été obtenues depuis leurs API
publiques : aucun appel authentifié réel n'a été effectué.

## 2. Audit Git

### 2.1 Les cinq commits d'intégration

| Commit | Objet | Fichiers | Vérification |
|---|---|---|---|
| `35cab42` | MediaFusion : moteur isolé et sidecar local | 18 fichiers, +613/−31 | `git show --check` : OK |
| `f842525` | Electron : réglage Toujours au premier plan | 9 fichiers, +143/−5 | `git show --check` : OK |
| `6dd28bf` | Source Manager natif DMM | 18 fichiers, +2854/−31 | `git show --check` : OK |
| `cc433ef` | Documentation du résultat de test MediaFusion | 1 fichier, +1 | `git show --check` : OK |
| `f37f567` | Alignement du chemin de base Source Manager | 3 fichiers, +3/−2 | `git show --check` : OK |

Aucun des cinq commits ne contient de binaire, de base de données, de bibliothèque
Stremio ou de configuration utilisateur. Les fichiers ajoutés/modifiés sont du
code, des tests, des documents et des fichiers Compose/notice.

### 2.2 Données utilisateur

Les fichiers suivants ne sont **pas suivis par Git** et sont ignorés par
`.gitignore` :

| Fichier | Ignoré par | Hash SHA-256 constaté | État pendant la phase |
|---|---|---|---|
| `dowflow.db` | `.gitignore:61` | `96c73d033aa972c63052cab5d65c87c369053494c48944fcfaefb42778d20ca7` | inchangé ; mtime 28 nov 2026 21:36, antérieur à la phase |
| `film-library.json` | `.gitignore:70` | `fd01fa777d48ca2cc73eb0bd7d2ec6c72a2afafe6faebbcd6621ca82e2135966` | hash identique à la sauvegarde ; 2 entrées de bibliothèque |
| `data/dowflow-extension.json` | `.gitignore:66` (`data/`) | `4d4228e96c2e781ff96e0653f605c127fab11d4a2a52d4ab14e2cfffede05b8a` | hash identique à la sauvegarde |
| `dowflow-reliability.db` | `.gitignore:62` | `d795fde75b506485e57f6e5b7c0c16ff46f232347c2f693c0e0c32b889a5f78d` | hash identique à la sauvegarde |

`git log --all --numstat -- dowflow.db film-library.json
data/dowflow-extension.json dowflow-reliability.db` ne renvoie aucune entrée :
ces fichiers n'ont jamais été suivis dans l'historique disponible.

Le `dowflow.db` courant diffère de la sauvegarde utilisateur, mais son mtime
précède cette phase de validation ; aucune écriture de cette phase n'a été
constatée. Tous les tests et serveurs de validation ont utilisé des copies
temporaires. Le Source Manager crée sa propre base additive
`dowflow-sources.db` (ignorée), jamais `dowflow.db`.

La bibliothèque Stremio a été lue, pas réécrite : `film-library.json` contient
`library_recent` (2 entrées), `profile` (4 clés) et `saved_at`. Le catalogue
local de validation a renvoyé 2 métadonnées ; la recherche Stremio sur le
catalogue local a renvoyé 0 résultat pour le terme de test « Validation », ce qui
est cohérent avec les données présentes, pas une erreur HTTP.

### 2.3 Différences avec le DMM d'origine

DMM audité : `debridmediamanager/debrid-media-manager`, commit
`8175e547adbc79b1915bbc26120213640ac78346`, version 4.0.1, AGPL-3.0-only.

| DMM d'origine | DowFlow | Différence |
|---|---|---|
| `src/utils/extractHashes.ts` : magnets, BTIH hex/base32, conservation de `dn`/`tr`, déduplication | `sources/torrents.py` | Traduction Python fidèle sur le parsing et la conservation des métadonnées ; types Python et helpers de stockage ajoutés |
| `src/services/realDebrid.ts` : OAuth, upload `.torrent`, ajout magnet, sélection, info, suppression, refresh de token, rate limiter, proxy | `sources/providers.py` (Real-Debrid) | Seulement `addMagnet → selectFiles → info → unrestrict` ; pas d'upload `.torrent`, pas de suppression, pas de refresh OAuth, pas de rate limiter complet |
| `src/services/allDebrid.ts` : PIN, upload magnet/fichier, statut, fichiers, suppression, redémarrage, liens sauvegardés | `sources/providers.py` (AllDebrid) | Seulement `magnet/upload → magnet/status → link/unlock` ; pas de PIN, pas d'upload fichier, pas de suppression/redémarrage, pas de liens sauvegardés |
| `src/services/torbox.ts` : torrent/webdl/usenet, contrôle, export, cache, refresh token, budgets par endpoint | `sources/providers.py` (TorBox) | Seulement `createtorrent` multipart → `mylist` → `requestdl` ; pas de webdl/usenet, contrôle, export, refresh token ni budgets complets |
| UI Next.js, Prisma/MySQL, service worker, proxy, addons Cast, bibliothèque multi-utilisateur | non repris | DowFlow garde son stockage SQLite additif et son UI locale |

La notice `dowflow_extension/sources/NOTICE` conserve l'URL, le commit, la
version, la licence et le copyright DMM. Le texte complet AGPL est dans
`LICENSE`.

### 2.4 Licences, notices et attributions

| Composant | Licence constatée | Notice / texte | Verdict |
|---|---|---|---|
| DowFlow | AGPL-3.0-only | `LICENSE` complet | OK |
| DMM | AGPL-3.0-only | `dowflow_extension/sources/NOTICE`, commit et fichiers adaptés | OK |
| MediaFusion | MIT, copyright « 2023 TamilBlaster Stremio Add-on » | `services/mediafusion/NOTICE` et `third_party/licenses/MediaFusion-MIT.txt` | Corrigé pendant la phase |
| Liner (`desktop/liner`) | **Liner Source-Available & Non-Commercial Contribution License 1.1** | `desktop/liner/LICENSE` | **Risque bloquant : pas AGPL, redistribution publique interdite sans autorisation** |
| Stremio Enhanced | MIT | aucun code Enhanced copié à ce stade | Notice à ajouter seulement si du code est copié |

Corrections documentaires effectuées :

- `docs/THIRD_PARTY_LOCK.md` ne prétend plus qu'« aucun composant tiers n'a été
  copié » ; il distingue l'adaptation DMM, le sidecar MediaFusion et le shell
  Liner ;
- la licence Liner n'est plus décrite comme AGPL-3.0-only ;
- le copyright exact de MediaFusion est rétabli dans sa notice ;
- le texte MIT complet de MediaFusion a été ajouté ;
- `docs/merge/LICENSE_COMPATIBILITY.md` inclut Liner et le risque de
  distribution.

La présence du code Liner dans le dépôt ne vaut pas autorisation de le
redistribuer. Il faut une autorisation écrite du titulaire, un accord de licence
distinct, ou remplacer le shell avant toute publication. Ce point n'est pas
résolu par l'AGPL de DowFlow.

## 3. MediaFusion

### 3.1 Validation statique du Compose

Fichier : `services/mediafusion/docker-compose.yml`. Il a été parsé avec
PyYAML 6.0.3.

| Élément | Constat |
|---|---|
| Services | `mediafusion-api`, `mediafusion-worker`, `postgres`, `redis` |
| Image API/worker | `mhdzumair/mediafusion:6.2.0`, épinglée |
| Commande worker | `/usr/local/bin/mediafusion-worker` |
| API | `127.0.0.1:8010:8000` uniquement |
| PostgreSQL | `postgres:18-alpine`, volume nommé `/var/lib/postgresql`, non publié |
| Redis | `redis:7-alpine`, volume nommé, non publié |
| Santé | API `/health`, PostgreSQL `pg_isready`, Redis `redis-cli ping` |
| Dépendances | API et worker attendent PostgreSQL et Redis sains |
| Réseau | réseau Compose interne `mediafusion` |
| Secret | `SECRET_KEY` obligatoire via `.env` (`:?` si absent) |

Le Compose upstream 6.2.0 confirme la commande worker et le démarrage des
migrations sqlx à l'initialisation de l'API et du worker. Le Compose DowFlow
n'inclut volontairement ni TRAWL, ni Prowlarr, ni nginx : les scrapers protégés
par Cloudflare peuvent être dégradés sans TRAWL. L'API et le worker sont
configurés pour démarrer, mais ce point n'a pas été observé en runtime.

### 3.2 Préparation Docker Windows

La procédure préparée est dans `docs/merge/DOCKER_WINDOWS.md`. Constat sur cette
machine :

| Élément | Valeur |
|---|---|
| Virtualisation BIOS | activée |
| Hyperviseur Windows | absent (`HypervisorPresent: False`) |
| WSL | non installé (`wsl --status` indisponible) |
| Docker / Compose | absents |
| Paquet winget | `Docker.DockerDesktop` 4.101.0 disponible |

Les commandes préparées sont `wsl --install --no-distribution`, redémarrage,
puis installation de Docker Desktop, `docker compose pull`, `docker compose up
-d` et `scripts/check_mediafusion.py`. Elles nécessitent une élévation
administrateur et un redémarrage ; **elles n'ont pas été exécutées**. Aucun
contournement n'a été tenté.

### 3.3 Runtime réel : échec attendu, pas succès

`python scripts/check_mediafusion.py` a réellement contacté le port 8010 :

```json
{
  "base": "http://127.0.0.1:8010",
  "health": null,
  "manifest": null,
  "stream": null,
  "ok": false,
  "error": "URLError: <urlopen error [WinError 10061] ... connexion refusée>"
}
```

Le port 8010 n'a aucun listener. Ce résultat prouve que le sidecar n'est pas
démarré ; il ne valide ni le manifeste, ni une recherche, ni un flux
MediaFusion.

### 3.4 Ce qui n'a pas été validé

| Élément demandé | Statut |
|---|---|
| Compose réellement démarré | **Non** : Docker absent |
| Migrations PostgreSQL exécutées | **Non** |
| Redis réel | **Non** |
| API `/health` sur 8010 | **Non** : connexion refusée |
| Worker réel | **Non** |
| Manifeste Stremio réel | **Non** |
| Recherche réelle | **Non** |
| Récupération de flux réelle | **Non** |
| Comet 8000 + MediaFusion 8010 simultanés | **Non** : 8010 fermé |

## 4. Source Manager

### 4.1 Providers et contrats

| Provider | API documentée utilisée | Flux DowFlow |
|---|---|---|
| Real-Debrid | `https://api.real-debrid.com/rest/1.0` | `POST /torrents/addMagnet`, `POST /torrents/selectFiles/{id}`, `GET /torrents/info/{id}`, `POST /unrestrict/link` |
| AllDebrid | `https://api.alldebrid.com/v4.1` | `POST /magnet/upload`, `POST /magnet/status`, `POST /link/unlock` |
| TorBox | `https://api.torbox.app/v1/api` | `POST /torrents/createtorrent` multipart, `GET /torrents/mylist`, `GET /torrents/requestdl` |

Les contrats couvrent timeout, 401/403, 429 avec `Retry-After`, JSON non-objet,
réponses malformées, champs manquants et tokens absents. **Aucun appel réel
authentifié n'a été effectué** : il n'existe ni compte ni clé Debrid sur cette
machine. Les tests utilisent `httpx.MockTransport`.

### 4.2 Tests unitaires et API simulée

| Commande | Résultat |
|---|---|
| `.venv/Scripts/python.exe -m pytest -q` | **269 passed, 1 warning, 11 subtests** |
| `pytest -q test/test_source_manager.py` | **11 passed, 1 warning, 5 subtests** |
| `pytest -q test/test_electron_shell.py` | **6 passed** |

Les tests providers couvrent les régressions trouvées :

- `e2a4905` : TorBox `createtorrent` doit être `multipart/form-data`, pas
  `application/x-www-form-urlencoded` ;
- `034fd30` : Real-Debrid accepte `202` sur `selectFiles`, et rejette les liens
  ou identifiants malformés sans crash ;
- `8ba31bd` : AllDebrid `statusCode` 5 est une erreur, pas un statut prêt ; les
  codes non numériques sont rejetés ;
- `f70692c` : les tokens sont remplacés par `[redacted]` dans les messages
  d'erreur ;
- `2dac578` : tests de contrat timeout/401/429/JSON invalide.

Un test API a été ajouté pour vérifier la traduction HTTP :

| Erreur | Réponse |
|---|---|
| `DebridError(kind="auth")` | 403 |
| `DebridError(kind="rate_limit")` | 429 + `Retry-After` |
| `DebridError(kind="network")` | 503 |
| `DebridError(kind="upstream")` | 502 |
| `DebridPending` | 409 + `Retry-After` |

Après ces erreurs, `/health` répond encore 200 : une résolution provider en
échec ne bloque pas le reste de l'addon.

### 4.3 HTTP local réel

Serveur de validation : `dowflow_extension` sur `127.0.0.1:8097`, avec
`dowflow.db`, `film-library.json` et `config.json` copiés dans
`%LOCALAPPDATA%\Temp\dowflow-validation`. Le Source Manager était activé avec un
faux token local, uniquement pour tester l'API.

| Vérification | Résultat réel |
|---|---|
| `/health` | 200 |
| Import d'un magnet | 1 source créée |
| Réimport du même hash | 1 doublon, pas de seconde source |
| Collection « Validation » | créée, 1 source |
| Filtre `?collection_id=1` | 1 source |
| Origine `https://malicious.example` | 403 |
| `/api/config` | aucune valeur de token dans la réponse |
| Logs de validation | aucune occurrence du token |
| `sources.db` | aucune colonne de token |
| Redémarrage du serveur | source et collection toujours présentes |

Le détail de la source importée indiquait 0 fichier et 0 lien : l'import seul ne
contacte pas le provider ; la résolution n'a pas été effectuée avec un vrai
compte.

### 4.4 Secrets

- Les réponses `/api/config` et `/api/sources/status` n'exposent que
  `*_configured` / `configured_providers`.
- Les erreurs providers sont redactées ; les tests vérifient qu'un token présent
  dans un corps HTTP 500 est remplacé par `[redacted]`.
- Le fichier de configuration local contient le token en clair pour que le
  provider puisse l'utiliser. Ce n'est pas un stockage chiffré : il doit être
  protégé par les permissions du profil utilisateur.
- Aucune clé n'a été trouvée dans les logs de validation.

### 4.5 Limites par rapport à DMM

DowFlow ne reproduit pas :

- l'upload de fichiers `.torrent` (magnets/hashes seulement) ;
- la suppression, le redémarrage et la gestion complète des torrents ;
- les web downloads, l'Usenet, les PIN OAuth, les liens sauvegardés ;
- les rate limiters complets, les budgets par endpoint et les retries
  exponentiels de DMM ;
- MySQL/Prisma, l'UI Next.js, les addons Cast, la synchronisation de
  bibliothèque DMM et le multi-utilisateur.

Le Source Manager est une adaptation ciblée, pas un remplacement fonctionnel de
DMM. Il est désactivé par défaut et n'est pas branché dans la recherche unifiée
des moteurs Stremio.

## 5. Electron

### 5.1 Build et tests

| Commande | Résultat |
|---|---|
| `desktop/liner/node_modules/.bin/tsc -b` | succès, code 0 |
| `desktop/liner/node_modules/.bin/vite build` | succès, code 0 |
| `vitest run` (suite complète) | **1 063 passés / 1 064** ; 172 fichiers de test sur 173 passent |
| `vitest run electron/local-tracks/library.test.ts` | 13 passés / 14 ; 1 échec EPERM |

L'unique échec est :

```text
Error: EPERM: operation not permitted, symlink
  ...\sources\id_rsa -> ...\sources\song.mp3
  at electron/local-tracks/library.test.ts:91
```

Le test vérifie qu'un lien symbolique nommé `song.mp3` mais pointant vers un
fichier non audio est refusé. Il crée le lien avec `fs.symlink`.

Diagnostic :

- Windows refuse la création de lien symbolique au processus non élevé ;
- le privilège `SeCreateSymbolicLinkPrivilege` n'est pas présent dans le token
  du processus ;
- la valeur `AllowDevelopmentWithoutDevLicense` n'existe pas dans
  `HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\AppModelUnlock` (mode
  Developer désactivé).

Le test n'a **pas** été supprimé, ignoré ou remplacé par une simulation. Pour le
faire passer, il faudrait activer le mode Developer Windows ou exécuter le test
avec un privilège de création de liens symboliques ; ce n'est pas une correction
du produit et cela n'a pas été appliqué.

### 5.2 Lancement réel et IPC

Lancement effectué avec le binaire Electron du dépôt :

```text
desktop/liner/node_modules/electron/dist/electron.exe .
  --remote-debugging-port=9224
```

Résultats observés :

- fenêtre **DowFlow Music** ouverte ;
- `window.linerElectron` présent dans le renderer ;
- `getAlwaysOnTop()` retourne `false` ;
- `setAlwaysOnTop(true)` et le retour à l'état précédent fonctionnent ;
- l'interrupteur « Garder la fenêtre au premier plan » de l'onglet Apparence
  déclenche bien l'IPC et met à jour l'état ;
- aucune erreur renderer ; seule l'alerte CSP préexistante
  (`Insecure Content-Security-Policy`) apparaît ;
- `sandbox:false` reste présent pour les intégrations natives Liner ; ce n'est
  pas le réglage cible d'une fenêtre principale durcie.

### 5.3 Communication Electron → DowFlow

Un backend Flask réel a été démarré sur `127.0.0.1:5001` avec
`DOWFLOW_DESKTOP_SHELL=electron` et un `DOWFLOW_DATA_ROOT` temporaire :

```json
{"build_id":"518c34942054256c","ffmpeg":true,"pid":7136,
 "ready":true,"service":"DowFlow"}
```

`GET /api/music/settings` a répondu 200. Electron a ensuite été lancé avec
`DOWFLOW_BACKEND_URL=http://127.0.0.1:5001`. Une évaluation CDP réelle du
preload a renvoyé :

```json
{
  "has": true,
  "top": false,
  "settings": {
    "success": true,
    "downloadRoot": "C:\\Users\\diego\\Downloads",
    "cookiesDir": "C:\\Users\\diego\\AppData\\Roaming\\DowFlow\\cookies",
    "cookies": ["youtube_cookies.txt"]
  }
}
```

Cela valide la chaîne **renderer → preload → IPC main → `findDowflowBackend` →
Flask** pour une lecture de réglages. Le téléchargement réel n'a pas été lancé :
il aurait contacté un service externe et écrit un fichier utilisateur.

## 6. Tests d'intégration avec les services disponibles

### 6.1 Services et ports

| Service | Port | État constaté | Preuve |
|---|---:|---|---|
| Comet | 8000 | en ligne | HTTP 307/200, manifeste et flux |
| WAStream | 7000 | absent / désactivé | connexion refusée ; moteur `enabled=false` |
| LooStream | 7002 | en ligne | manifeste 200, 6 flux sur `tt0111161` |
| Keyless local | 7010 | en ligne | 100 flux |
| Stremio Web | 8080 | en ligne | page HTML 200 |
| DowFlow Extension | 8090 | en ligne | racine 307, `/manifest.json` 200 |
| MediaFusion | 8010 | **absent** | connexion refusée ; timeout 2 s |
| DowFlow validation | 8097 | en ligne | `/health` 200 |

### 6.2 Diagnostics réels par moteur

`POST /api/engines/test` avec `tt0111161` :

| Moteur | Résultat | Durée |
|---|---|---:|
| Comet | 120 flux | 61 ms |
| LooStream | 6 flux | 18 ms |
| MediaFusion | timeout 2 s | 2 010 ms |
| WAStream | désactivé | 0 ms |

`GET /api/engines` confirme :

- Comet `online=true`, statut 200, 120 résultats ;
- LooStream `online=true`, statut 200, 6 résultats ;
- Keyless `online=true`, statut 200, 100 résultats ;
- MediaFusion `online=false`, `last_error_kind=timeout`,
  `last_error="délai dépassé (2s)"` ;
- WAStream `online=false`, `last_error_kind=disabled`.

### 6.3 Flux agrégé

`GET /stream/movie/tt0111161.json` sur 8097 :

- HTTP **200** ;
- **120 flux** ;
- durée **2,11 s** (2,34 s lors d'un autre appel) ;
- répartition observée : 79 flux préfixés `DowFlow` (Comet) et 41
  `DowFlow Keyless` ;
- aucun flux MediaFusion, aucun flux LooStream dans cette réponse finale.

MediaFusion était activé mais injoignable : son timeout de 2 s n'a pas bloqué la
réponse globale. C'est une validation réelle de l'isolation des pannes au niveau
de l'agrégateur HTTP et des moteurs Comet/Keyless. En revanche, le plafond global
de 120 résultats a saturé la réponse avec Comet/Keyless ; les 6 flux LooStream
ont été obtenus par la sonde directe mais n'ont pas été retenus dans ce
classement. Ce n'est pas une preuve que LooStream est inutilisable, mais c'est
une limite de diversité du classement à documenter.

### 6.4 Catalogue et données utilisateur

Sur 8097 :

| Route | Résultat |
|---|---|
| `/catalog/movie/dowflow-local-movies.json` | 200, 2 métadonnées |
| `/catalog/movie/dowflow-local-movies.json?search=Validation` | 200, 0 métadonnée (terme absent des données) |
| `/catalog/series/dowflow-local-series.json` | 200, 0 métadonnée |
| `/meta/movie/dowflow:local:1` | 200, 158 octets |
| `/meta/movie/tt0111161` | 404, normal : ce n'est pas une entrée locale |

La bibliothèque `film-library.json` n'a pas été réécrite. Le catalogue local et
les données utilisateur restent indépendants du Source Manager et de
MediaFusion.

## 7. Bugs bloquants corrigés

Aucune fonctionnalité n'a été ajoutée pendant cette phase. Les corrections
providers ont chacune leur commit :

| Commit | Correction | Test |
|---|---|---|
| `e2a4905` | TorBox envoie le magnet en `multipart/form-data` | `test_source_manager_torbox.py` |
| `034fd30` | Real-Debrid accepte `202` sur `selectFiles`, refuse les liens/fichiers malformés | `test_source_manager_realdebrid.py` |
| `8ba31bd` | AllDebrid traite `statusCode` 5 comme une erreur et rejette les codes non numériques | `test_source_manager_alldebrid.py` |
| `f70692c` | Tokens retirés des messages d'erreur | `test_source_manager_secrets.py` |
| `2dac578` | Contrats timeout/401/429/JSON invalide | `test_source_manager_provider_errors.py` |

Le test API de traduction des erreurs et les corrections de documentation ont
été ajoutés séparément. Aucun correctif n'a été appliqué à MediaFusion, faute de
runtime Docker.

## 8. Vérifications finales

| Vérification | Résultat |
|---|---|
| Suite Python complète | **269 passed, 1 warning, 11 subtests** |
| Tests Source Manager ciblés | 11 passed, 5 subtests |
| Tests Electron Python | 6 passed |
| `tsc -b` Electron | code 0 |
| `vite build` Electron | code 0 |
| Vitest Electron | 1 063/1 064 ; EPERM environnemental |
| `git show --check` des cinq commits | 0 erreur |
| Données utilisateur suivies par Git | aucune |
| `git diff --check` des corrections | 0 erreur |
| MediaFusion réel | **non exécuté** |
| Providers Debrid réels | **non exécutés** |

Une exécution intermédiaire de la suite a échoué une seule fois dans
`test_download_manager.py::MusicIndexTests::test_recording_the_same_url_updates_instead_of_duplicating`
avec `PermissionError: [WinError 5]` sur `os.replace`. Le test isolé a réussi
immédiatement après, puis la suite complète a repassé à **269 passed**. L'échec
n'a pas été reproduit et n'est pas lié aux fichiers modifiés ; il est cohérent
avec un verrou temporaire Windows/antivirus sur le fichier temporaire. Il est
signalé ici plutôt que masqué.

## 9. Blocages et risques résiduels

1. **Docker/WSL2** : installation nécessaire, élévation administrateur et
   redémarrage. MediaFusion ne peut pas être validé avant cela.
2. **Comptes Debrid** : aucune clé réelle. Les providers sont validés sur
   contrats, pas sur API réelles ; les différences de comportement ou de quota
   restent possibles.
3. **Licence Liner** : redistribution publique interdite sans autorisation. La
   distribution DowFlow est juridiquement bloquée tant que ce point n'est pas
   réglé.
4. **TRAWL absent du sidecar** : les scrapers MediaFusion protégés par
   Cloudflare peuvent être dégradés. À documenter comme un choix du sidecar
   minimal, ou ajouter TRAWL avant de promettre la parité de scraping.
5. **Classement à 120 résultats** : sur un titre populaire, LooStream peut être
   évincé par Comet/Keyless. À décider plus tard si une diversité par moteur est
   souhaitée.
6. **EPERM** : le test de sécurité des liens symboliques ne peut pas s'exécuter
   sans privilège Windows ; ce n'est pas un défaut produit, mais la couverture
   de ce cas reste non exécutée sur cette machine.
7. **Secrets au repos** : le token Debrid est en clair dans le fichier de
   configuration local. Il n'est pas exposé par HTTP/logs, mais le fichier doit
   être protégé par les ACL utilisateur.

## 10. Reproductibilité

```bash
# Tests Python complets
.venv/Scripts/python.exe -m pytest -q

# Source Manager ciblé
.venv/Scripts/python.exe -m pytest -q test/test_source_manager.py

# Electron : build
cd desktop/liner
./node_modules/.bin/tsc -b
./node_modules/.bin/vite build

# Electron : suite complète (EPERM attendu sur Windows non élevé)
./node_modules/.bin/vitest run

# MediaFusion : sonde réelle, échoue tant que 8010 n'écoute pas
.venv/Scripts/python.exe scripts/check_mediafusion.py

# Après installation Docker :
cd services/mediafusion
cp .env.example .env
# remplacer MEDIAFUSION_SECRET_KEY
docker compose pull
docker compose up -d
curl -fsS http://127.0.0.1:8010/health
```

Le serveur de validation 8097 et les processus Electron/Flask temporaires ont
été arrêtés après les tests. Les copies temporaires ne remplacent jamais les
fichiers utilisateur.

## 11. Conclusion

La fusion est **prête pour la poursuite du développement et des tests
d'intégration locaux**, pas pour une publication :

- le code et les tests couvrent correctement le Source Manager et l'isolation
  des moteurs ;
- les services réellement disponibles (Comet, LooStream, Keyless, Stremio,
  DowFlow Extension, Electron + Flask) ont été exercés ;
- MediaFusion reste **préparé statiquement mais non démarré** ;
- les providers Debrid restent **testés sur contrats simulés** ;
- la licence Liner doit être réglée avant toute distribution.

La prochaine étape utile est l'installation Docker/WSL2 avec redémarrage, puis
l'exécution de `scripts/check_mediafusion.py` et des migrations PostgreSQL
réelles. Aucun test MediaFusion ne doit être déclaré réussi avant ce runtime.
