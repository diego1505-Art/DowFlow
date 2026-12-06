# DowFlow Local Server — validation

Date : 2 décembre 2026  
Machine : Windows, dépôt `DowFlow-main`, environnement `.venv`.

Ce document distingue ce qui a réellement été exécuté de ce qui reste à
valider. Un test unitaire avec un amont simulé ne prouve pas une lecture
réelle de torrent.

## 1. Tests automatisés

### Suite Python complète

```bash
.venv/Scripts/python.exe -m pytest -q
```

Résultat :

```text
540 passed, 1 skipped, 1 warning, 12 subtests passed in 120.19s
```

L'avertissement restant est :

- `starlette.testclient` déprécie l'usage direct de `httpx`.

L'avertissement `starlette.middleware.wsgi.WSGIMiddleware` a été supprimé par
la migration vers `a2wsgi`.

### Nouveaux tests du serveur central

```bash
.venv/Scripts/python.exe -m pytest test/test_local_server.py -q
```

Résultat :

```text
21 passed, 1 warning
```

Couverture réelle :

- Flask reste monté sur `/` (`/api/status`, `/`, `/video`) ;
- manifeste addon sur `/manifest.json` et `/addon/manifest.json`, logo central ;
- pages `/configure`, `/sources`, `/health` via les alias ;
- `/api/server/health`, `/api/server/status`, `/api/server/services` ;
- refus d'un `Host` non loopback (`403`) ;
- refus d'une origine étrangère et de `Sec-Fetch-Site: cross-site` (`403`) ;
- proxy moteur : réécriture des URL privées en URL centrales ;
- conservation d'une réponse `206`, de `Content-Range`, `Accept-Ranges` et du
  corps partiel ;
- réécriture d'une playlist HLS (URL absolues et chemins root-relatifs) ;
- `/streaming-server/settings` avec retrait du préfixe ;
- `/hlsv2/...` proxifié sans masquer `/api/status` (Flask) ;
- bundle Stremio servi sur `/stremio/` ;
- proxy WebSocket avec écho réel entre un client de test et un serveur
  `websockets` local ;
- `Settings(base_path="/addon")` génère les bonnes URL ;
- `ServiceRegistry` délègue bien le démarrage de Comet au `ServiceManager`.
- le pont `a2wsgi` conserve le streaming, `send_file` avec `Range` et les
  cookies de session Flask.

### Packaging PyInstaller

Un build `video` a été généré et lancé avec `--server` : le spec génère
lui-même `build/app_scope.json`, `a2wsgi` est présent dans `_internal`, `/`
redirige vers `/video` (Flask) et `/api/status` répond en `200`. Le binaire
gelé n'utilise donc plus le module WSGI déprécié de Starlette.

Commande de reproduction :

```bash
DOWFLOW_BUILD_SCOPE=video DOWFLOW_BUILD_NAME=DowFlow-Video \
  .venv/Scripts/python.exe -m PyInstaller --noconfirm \
  --distpath build/out-video --workpath build/work-video build/dowflow.spec
DOWFLOW_LOCAL_SERVER=1 DOWFLOW_LOCAL_SERVER_PORT=8765 \
  build/out-video/DowFlow-Video/DowFlow-Video.exe --server
```

Vérifier ensuite `GET /video` et `GET /api/status` sur `127.0.0.1:8765`.

### Vérification TypeScript

```bash
cd desktop/liner && ./node_modules/.bin/tsc -b
```

Résultat : code de sortie `0`, aucune erreur.

## 2. Démarrage réel sur 127.0.0.1:8765

Commande :

```bash
.venv/Scripts/python.exe -m dowflow_local_server
```

Sortie observée :

```text
Uvicorn running on http://127.0.0.1:8765
```

### Requêtes exécutées

| Requête | Résultat observé |
|---|---|
| `GET /api/server/health` | `200`, `{"status":"ok","service":"DowFlow Local Server",...}` |
| `GET /api/status` | `200`, `{"service":"DowFlow","ready":true,...}` (Flask) |
| `GET /manifest.json` | `200`, addon `org.dowflow.extension`, logo `http://127.0.0.1:8765/addon/icon.png` |
| `GET /api/server/status` | `200`, URL publiques, moteurs, services |
| `GET /streaming-server/settings` | `200`, JSON du Streaming Server |
| `GET /stremio/` | `200`, `text/html`, 10 673 octets |
| `GET /stremio/<hash>/scripts/main.js` | `200`, `text/javascript` |
| `GET /film` | `200`, `STACK.central: true`, `STACK.url: http://127.0.0.1:8765/stremio`, `STACK.ready: true` |
| `GET /api/films/status` | `200`, `central: true`, `url: http://127.0.0.1:8765/stremio` |
| `GET /configure` | `200` |
| `GET /engines/comet/manifest.json` | `200`, manifeste Comet réel |
| `GET /api/config` | `200`, configuration publique de l'extension |
| `GET /api/status` avec `Host: 192.168.1.20:8765` | `403` |
| `GET /api/status` via `http://localhost:8765` | `200` |

Le statut central montrait Comet comme moteur réel (`running: true`,
`port: 8000`, `group: engine`) et le Streaming Server comme service Stremio.
L'extension et Stremio Web étaient marqués `in_process: true`.

### Ce que cette exécution prouve

- Le serveur central démarre et répond sur `8765`.
- Flask et l'extension sont réellement montés dans le même processus.
- L'addon et Stremio Web sont accessibles sans `8090` ni `8080`.
- Le proxy moteur atteint un vrai Comet sur `8000` et un vrai Streaming
  Server sur `11470`.
- Le contrôle d'hôte refuse un accès réseau direct.

### Ce que cette exécution ne prouve pas

- Aucune lecture réelle de torrent/HLS n'a été lancée via le player.
- Aucun test de seek, de changement de piste audio ou de sous-titres via
  `8765`.
- Aucun test de charge, de lecture longue ou de veille.
- Aucun test du jeton Desktop Electron.
- Le lancement gelé (`--server`) a depuis été vérifié (voir
  « Packaging PyInstaller ») ; pywebview n'a pas été testé.
- Aucun test de l'arrêt propre après fermeture du launcher.
- Le backend embarqué de DowFlow Music n'est pas encore basculé : il découvre
  `8765` mais démarre l'ancien backend si le serveur central est absent.

## 3. Données utilisateur

Hachages relevés avant et après les tests, identiques :

| Fichier | SHA-256 (préfixe) | Taille |
|---|---|---:|
| `dowflow.db` | `96c73d033aa9` | 49 152 |
| `film-library.json` | `fd01fa777d48` | 52 079 |
| `data/dowflow-extension.json` | `4d4228e96c2e` | 3 008 |
| `dowflow-reliability.db` | `d795fde75b50` | 3 342 336 |

Aucune migration, aucun remplacement de base et aucune duplication n'ont été
effectués.

## 4. Validation réelle restante

### Streaming

À faire sur une session réelle :

1. Ouvrir `http://127.0.0.1:8765/stremio/`.
2. Chercher un film ou une série.
3. Lancer un flux Comet.
4. Vérifier dans l'onglet réseau que le player appelle
   `http://127.0.0.1:8765/streaming-server/...` et
   `http://127.0.0.1:8765/hlsv2/...`, jamais `11470` ou `8000`.
5. Faire un seek, changer de piste audio et activer un sous-titre.
6. Vérifier qu'aucun `502` n'apparaît et que le flux survit à un seek.

### Addon

1. Installer `http://127.0.0.1:8765/manifest.json` dans Stremio.
2. Vérifier catalogue, méta, recherche unifiée et flux.
3. Vérifier un fichier local via `/local/<token>` et un segment via
   `/proxy/...`.

### Cycle de vie

1. Arrêter Comet, puis demander un flux : le démarrage à la demande doit le
   relancer.
2. Arrêter un moteur optionnel et vérifier `prune_idle`.
3. Fermer le launcher et vérifier qu'aucun processus démarré par le serveur
   central ne reste.
4. Vérifier que les services externes non possédés ne sont pas tués.

### MediaFusion

MediaFusion reste non validé sur cette machine : WSL2/Docker ne sont pas
disponibles et le port `8010` refuse la connexion. Le proxy renvoie un `502`
propre ; le démarrage automatique est volontairement désactivé.

## 5. Limites connues

- Le mode central est le défaut depuis P2.2 ; `DOWFLOW_LOCAL_SERVER=0` est le
  retour arrière explicite sur `5001`.
- Les anciens ports `7000`, `7002`, `7010`, `8000`, `8010`, `8080`, `8090` et
  `5001` restent des cibles internes ou des secours explicites. Aucun lien
  d'interface ne les utilise en mode central.
- Les tests de proxy utilisent des serveurs HTTP/WebSocket locaux simulés ;
  ils valident le contrat de transport, pas un moteur Debrid.
- Aucun test Vitest complet n'a été lancé pour ce changement ; seul
  `tsc -b` couvre le fichier TypeScript modifié.
