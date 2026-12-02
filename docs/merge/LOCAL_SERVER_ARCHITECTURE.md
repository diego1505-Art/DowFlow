# DowFlow Local Server — architecture

Date de l'audit : 2 décembre 2026  
Périmètre : point d'entrée HTTP local unique pour DowFlow, ses pages, son
addon Stremio et ses moteurs.

## 1. État audité avant migration

DowFlow est aujourd'hui une collection de processus indépendants. Chaque
interface connaît les ports de ses voisins, et le navigateur peut contourner
l'application en appelant directement un moteur.

| Composant | Port actuel | Propriétaire | Routes / usage |
|---|---:|---|---|
| Serveur Flask principal | `5001` (`5002`… si occupé) | `app.py`, `launcher.py` | pages HTML, API musique/vidéo, bibliothèque film, stats, mises à jour, téléchargements |
| DowFlow Extension (addon Stremio) | `8090` | `dowflow_extension/` | `/manifest.json`, `/catalog`, `/meta`, `/stream`, `/local`, `/proxy`, `/configure`, `/sources`, `/api/*`, `/health` |
| Stremio Web (fork DowFlow) | `8080` | `film_service.py`, `film_web_server.py` | application web statique, proxy `/streaming-server`, `/hlsv2`, `/<infohash>` |
| Stremio Streaming Server | `11470` | `film_service.py` | `/settings`, `/hlsv2`, `/proxy`, `/stats.json` |
| Comet | `8000` | `dowflow_extension.service_manager` | manifeste et flux Stremio |
| WAStream | `7000` | `dowflow_extension.service_manager` | manifeste, santé et flux |
| LooStream | `7002` | `dowflow_extension.service_manager` | manifeste et flux |
| Keyless | `7010` | `dowflow_extension.service_manager` | santé et flux |
| MediaFusion | `8010` | Docker Compose | API addon, worker, PostgreSQL et Redis |

Points d'entrée existants :

- `launcher.py` démarre Flask sur `5001`, puis ouvre la fenêtre pywebview.
- `desktop/liner/electron/dowflow-backend.ts` cherche Flask sur `5001` à
  `5010` via `/api/status`.
- `app.py` lance les services Films à la demande via `film_service.ensure_stack()`
  (Streaming Server, Comet, extension, Stremio Web).
- `dowflow_extension/service_manager.py` possède déjà le cycle de vie des
  moteurs, la vérification d'identité des PID, les verrous et l'état
  `logs/dowflow-engines.json`.
- `film_web_server.py` sert le bundle Stremio et proxifie les endpoints du
  Streaming Server sur la même origine que `8080`.

Contraintes constatées :

- Flask et FastAPI sont deux stacks différentes ; Flask est WSGI et FastAPI
  est ASGI.
- Le bundle Stremio utilise des assets relatifs et résout ses appels player
  contre `window.location.origin` (`/streaming-server`, `/hlsv2`).
- Les moteurs gardent leurs propres bases SQLite, leurs variables
  d'environnement et leurs dépendances ; les réécrire serait risqué.
- MediaFusion est un stack Docker lourd, optionnel, qui ne doit pas démarrer
  sur une simple requête de flux.
- Les données utilisateur (`dowflow.db`, `film-library.json`,
  `data/dowflow-extension.json`, `dowflow-reliability.db`) ne doivent pas être
  dupliquées ni migrées sans nécessité.

## 2. Décision d'architecture

Le nouveau point d'entrée est un processus ASGI unique :

```text
                        127.0.0.1:8765
                               |
                    DowFlow Local Server
                    (FastAPI + Starlette)
                               |
      +------------------------+-------------------------+
      |                        |                         |
   Flask WSGI             Extension FastAPI          Proxy HTTP/WS
   monté sur `/`          monté sur `/addon`          `/engines/*`
      |                        |                         |
 pages + API            addon Stremio             Comet 8000
 bibliothèque           config / sources           WAStream 7000
 téléchargements        delivery                   LooStream 7002
                                                   Keyless 7010
                                                   MediaFusion 8010
                                                   Streaming 11470

      Stremio Web statique monté sur `/stremio`
      endpoints player `/streaming-server`, `/hlsv2`, `/proxy`, `/<infohash>`
      proxyfiés vers le Streaming Server
```

### 2.1 Flask reste Flask, mais ne possède plus de port public

Flask est monté dans le processus ASGI avec `WSGIMiddleware`. Toutes ses
routes, ses templates, ses fichiers statiques, son streaming `send_file`, ses
règles `before_request`/`after_request` et son jeton Desktop restent actifs.
Aucune route Flask n'est réécrite ou dupliquée.

Conséquence : `5001` n'est plus nécessaire à l'interface. Le serveur central
peut être lancé seul sur `8765` et servir `/`, `/video`, `/film`, `/api/status`,
`/api/music/*`, `/api/films/*`, etc.

`WSGIMiddleware` est encore fourni par Starlette mais marqué déprécié. Le
remplacement prévu est `a2wsgi`, sans changer les routes ni le comportement.

### 2.2 L'extension est montée sous `/addon`

`create_app()` reçoit un `Settings` avec :

```python
Settings(host="127.0.0.1", port=8765, base_path="/addon")
```

`base_path` ne change ni la base SQLite ni la configuration : il ne modifie
que les URL générées (logo, manifeste, liens de delivery, fichiers locaux).
Ainsi :

- manifeste canonique : `http://127.0.0.1:8765/addon/manifest.json` ;
- ancienne URL conservée : `http://127.0.0.1:8765/manifest.json` ;
- configuration : `/addon/configure`, avec alias `/configure` ;
- pages : `/addon/sources`, `/addon/dowflow/config` et alias racine ;
- API : `/addon/api/config`, `/addon/api/sources`, etc., avec alias racine ;
- delivery : `/addon/proxy/http/...`, `/addon/proxy/segment/...`,
  `/addon/proxy/hls/...`.

Un middleware d'alias réécrit uniquement les chemins historiques connus vers
`/addon/...`. Il ne touche ni à `/api/status`, ni aux routes Films, ni aux
routes Musique.

### 2.3 Stremio Web sous `/stremio`

Le bundle `films/stremio-web/build` utilise des chemins relatifs pour ses
assets (`<script src="<hash>/scripts/main.js">`). Il peut donc être monté sous
`/stremio` sans réécriture du bundle.

Le player résout ses appels contre l'origine de la page. Les chemins racine
suivants sont donc interceptés par le serveur central et proxyfiés vers
`127.0.0.1:11470` :

- `/streaming-server/*` (le préfixe est retiré avant l'appel amont) ;
- `/hlsv2/*` ;
- `/proxy/*` sauf les routes de delivery de l'extension ;
- `/subtitles.vtt` ;
- `/embedded-ass/*` ;
- `/stats.json` ;
- `/<infohash 40 hex>/*`.

Le service worker du bundle est remplacé par un stub qui supprime les caches
Workbox et se désinscrit, comme le faisait déjà `film_web_server.py`.

### 2.4 Les moteurs restent des processus indépendants

Aucun moteur n'est réécrit. Le proxy central expose des préfixes stables :

| Préfixe public | Cible privée |
|---|---|
| `/engines/comet` | `http://127.0.0.1:8000` |
| `/engines/wastream` | `http://127.0.0.1:7000` |
| `/engines/loostream` | `http://127.0.0.1:7002` |
| `/engines/keyless` | `http://127.0.0.1:7010` |
| `/engines/mediafusion` | `http://127.0.0.1:8010` |
| `/engines/streaming` | `http://127.0.0.1:11470` |

Les ports internes restent inchangés pendant la migration. Ils ne sont plus
la surface publique : un client doit passer par `8765`.

## 3. Composants du paquet `dowflow_local_server`

| Fichier | Rôle |
|---|---|
| `config.py` | ports, préfixes, cibles moteurs, alias addon, chemins Stremio |
| `security.py` | `LocalOriginGuard` : hôtes loopback, origines, `Sec-Fetch-Site` |
| `proxy.py` | proxy HTTP streaming, Range, HLS, redirections et WebSocket |
| `stremio.py` | serveur statique du bundle et stub service worker |
| `services.py` | `ServiceRegistry` : statut, start/stop/restart, démarrage à la demande, prune, ressources |
| `app.py` | assemblage FastAPI, montage Flask/extension/Stremio, API centrale |
| `__main__.py` | lancement uvicorn, watchdog parent, détection réseau |

### 3.1 Reverse proxy

`ProxyClient` :

- transmet méthode, query, corps et en-têtes utiles (`Range`, `If-Range`,
  `Accept`) ;
- ne bufferise pas les médias : `StreamingResponse` sur `aiter_raw()` ;
- conserve les réponses `206`, `Content-Range`, `Accept-Ranges` et
  `Content-Length` ;
- réécrit les petites réponses JSON et les playlists HLS pour remplacer
  `http://127.0.0.1:<port>` par l'URL publique ;
- réécrit les chemins HLS root-relatifs quand un préfixe public est utilisé ;
- réécrit `Location` pour ne pas fuiter un port privé ;
- retourne `502` avec un JSON explicite quand le moteur est indisponible ;
- proxyfie les WebSocket avec `websockets`, en régénérant les en-têtes de
  handshake et en transmettant les sous-protocoles.

### 3.2 Gestion des services

`ServiceRegistry` réutilise `dowflow_extension.service_manager.ServiceManager`
pour Comet, WAStream, LooStream, Keyless et MediaFusion, et `film_service`
pour le Streaming Server. Il ne tue jamais un processus dont l'identité n'est
pas prouvée.

- `ensure_for_request(name, path)` démarre un moteur à la première requête
  utile (`manifest`, `stream`, etc.). Les requêtes `/health` et `/` ne
  déclenchent rien.
- MediaFusion est exclu du démarrage automatique.
- `prune_idle(idle_minutes)` arrête les moteurs optionnels inutilisés.
- `shutdown()` n'arrête que les services que ce serveur a démarrés.
- Le watchdog parent arrête ces services si le launcher disparaît.

## 4. API centrale

Toutes les réponses sont en JSON, sans secret Debrid.

| Méthode | Route | Rôle |
|---|---|---|
| `GET` | `/api/server/health` | vie du serveur, version, uptime |
| `GET` | `/api/server/status` | URL publiques, moteurs, services, état |
| `GET` | `/api/server/services` | état détaillé des services |
| `POST` | `/api/server/services/{name}/{action}` | `start`, `stop`, `restart` |
| `POST` | `/api/server/services/prune` | arrêt des moteurs optionnels inactifs |
| `GET` | `/api/server/resources` | RAM système et RSS par service |

Noms acceptés : `comet`, `wastream`, `loostream`, `keyless`, `mediafusion`,
`streaming_server`, `stremio_web`, `dowflow_extension`, `stremio_stack`.
`stremio_web` et `dowflow_extension` sont servis dans le processus central et
répondent `in_process: true`.

Codes d'erreur :

- `400` action ou paramètre invalide ;
- `403` hôte non loopback, origine étrangère ou requête cross-site ;
- `409` échec de démarrage/arrêt d'un service ;
- `502` moteur amont indisponible.

## 5. Sécurité

- Uvicorn écoute uniquement `127.0.0.1` (ou `localhost`/`::1`) ; toute autre
  valeur d'hôte est ramenée à `127.0.0.1`.
- `LocalOriginGuard` refuse tout `Host` hors loopback, y compris les accès
  réseau directs.
- Les méthodes mutantes (`POST`, `PUT`, `PATCH`, `DELETE`) doivent avoir une
  origine parmi les origines locales de `8765` ; `Origin: null` et les
  origines distantes sont refusées.
- `Sec-Fetch-Site: cross-site` est refusé même sans `Origin`.
- Les WebSocket sont soumis au même contrôle d'hôte et d'origine.
- Le jeton Desktop de Flask (`DOWFLOW_DESKTOP_TOKEN` /
  `X-DowFlow-Desktop`) reste appliqué par Flask lorsqu'il est configuré ; le
  montage WSGI ne le contourne pas.
- Aucune route centrale ne renvoie les clés Debrid, les secrets d'extension ou
  les variables d'environnement. `/api/config` de l'extension reste la vue
  `public_dict()` existante.
- Les réponses de proxy ne contiennent pas les ports privés dans les URL
  JSON/HLS/redirections.

## 6. Données

- `dowflow.db`, `film-library.json`, `data/dowflow-extension.json` et
  `dowflow-reliability.db` sont utilisés aux mêmes chemins.
- Aucune migration SQLite n'est introduite par le serveur central.
- `base_path` est une donnée de configuration d'URL, pas une migration.
- La bibliothèque Stremio reste dans le profil WebView/localStorage existant ;
  `/stremio` est servi sur la même origine que Flask, ce qui conserve l'accès
  au profil et au stockage du navigateur.
- Le serveur central ne duplique ni la bibliothèque ni les bases des moteurs.

## 7. Ressources

- Le serveur central est léger : Flask et l'extension sont montés dans le
  même processus, sans double serveur HTTP.
- Les moteurs restent des processus séparés, démarrés à la demande.
- Comet et le Streaming Server sont les deux services nécessaires au
  démarrage de Films ; WAStream, LooStream et Keyless sont optionnels.
- MediaFusion reste manuel (Docker Compose) et n'est jamais lancé par le
  proxy.
- `prune_idle` et `shutdown` limitent les processus orphelins.
- `/api/server/resources` expose la RAM disponible et le RSS des services.

## 8. Limites connues

- La migration est additive : les anciens ports restent utilisés comme cibles
  internes tant que la validation réelle n'est pas terminée.
- Le streaming réel (torrent → HLS → player) n'a pas encore été validé de
  bout en bout via `8765`.
- MediaFusion réel reste indisponible sur cette machine (WSL2/Docker absents,
  `8010` refusé).
- `WSGIMiddleware` est déprécié ; un remplacement par `a2wsgi` est à prévoir.
- Les tests unitaires couvrent le routage, le proxy, Range, HLS et WebSocket
  avec des amonts simulés, pas un flux Debrid réel.
- L'ancien port `5001` n'est pas encore supprimé du launcher par défaut ; le
  mode central est opt-in (`DOWFLOW_LOCAL_SERVER=1`).
