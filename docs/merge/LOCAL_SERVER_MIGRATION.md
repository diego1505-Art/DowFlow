# DowFlow Local Server — plan de migration

Objectif final : **un seul port public local, `127.0.0.1:8765`**. Les ports
`5001`, `7000`, `7002`, `7010`, `8000`, `8010`, `8080` et `8090` ne doivent
plus être nécessaires à l'interface.

La migration est progressive. Aucun ancien port n'est supprimé avant que les
routes, les moteurs, le streaming réel et les non-régressions soient validés.

## 1. Principe de sécurité de la migration

Le serveur central est **additif** :

- il peut démarrer à côté de l'installation actuelle ;
- il monte Flask et l'extension dans son propre processus ;
- il proxyfie les moteurs existants ;
- les anciens lancements restent disponibles comme retour arrière ;
- aucune base ni donnée utilisateur n'est migrée.

Le mode central est le défaut depuis P2.2 :

```bash
DOWFLOW_LOCAL_SERVER=1          # défaut
DOWFLOW_LOCAL_SERVER_PORT=8765  # défaut
```

`DOWFLOW_LOCAL_SERVER=0` conserve volontairement le retour arrière historique
sur `5001`. `DOWFLOW_PORT` n'est plus lu par le mode central : il appartient au
serveur Flask historique.

## 2. Ce qui est déjà implémenté

| Étape | État | Détail |
|---|---|---|
| Audit des ports et routes | fait | voir `LOCAL_SERVER_ARCHITECTURE.md` |
| Serveur ASGI `8765` | fait | `dowflow_local_server/__main__.py` |
| Flask monté sur `/` | fait | `WSGIMiddleware`, toutes les routes historiques |
| Extension montée sur `/addon` | fait | `Settings.base_path`, alias racine |
| Stremio Web monté sur `/stremio` | fait | bundle statique, assets relatifs |
| Proxy Streaming Server | fait | `/streaming-server`, `/hlsv2`, `/proxy`, `/<infohash>` |
| Proxy moteurs | fait | `/engines/comet`, `wastream`, `loostream`, `keyless`, `mediafusion` |
| Démarrage à la demande | fait | `ServiceRegistry.ensure_for_request` |
| API de cycle de vie | fait | `/api/server/services/...` |
| Sécurité loopback/CSRF | fait | `LocalOriginGuard` |
| Arrêt propre | fait | `shutdown`, watchdog parent |
| Lancement central par défaut | fait (P2.2) | `launcher.py` démarre `dowflow_local_server` sur `8765` |
| Backend embarqué Music | fait | découvre et démarre le serveur `8765` |
| Cutover par défaut | fait (P2.2) | `DOWFLOW_LOCAL_SERVER=0` est le seul retour arrière |
| Suppression des anciens ports | non fait, volontaire | ils restent des cibles internes ou des secours explicites |

## 3. Phases de migration

### Phase 0 — Baseline

1. Noter les hachages des données utilisateur.
2. Vérifier que les suites existantes passent.
3. Relever les ports réellement ouverts et les processus propriétaires.

Critère de sortie : baseline reproductible, aucune donnée modifiée.

### Phase 1 — Serveur central et Flask

1. Lancer `python -m dowflow_local_server`.
2. Vérifier `/api/server/health`, `/api/status`, `/`, `/video`.
3. Comparer les réponses avec `http://127.0.0.1:5001`.

Critère de sortie : toutes les routes Flask échantillonnées répondent à
l'identique sur `8765`, sans démarrage de Flask sur `5001`.

### Phase 2 — Addon Stremio

1. Vérifier `/addon/manifest.json` et l'alias `/manifest.json`.
2. Vérifier `/configure`, `/sources`, `/api/config`, `/health`.
3. Vérifier que les URL générées contiennent `/addon`, jamais `8090`.
4. Installer l'addon dans Stremio avec l'URL centrale et vérifier catalogue,
   méta, flux et delivery.

Critère de sortie : l'addon fonctionne sans `8090`, y compris les liens
`/local` et `/proxy`.

### Phase 3 — Moteurs

1. Vérifier chaque préfixe `/engines/<nom>/manifest.json` ou `/health`.
2. Vérifier le démarrage à la demande d'un moteur arrêté.
3. Vérifier qu'un moteur non installé renvoie `502` proprement, sans laisser
   de processus orphelin.
4. Vérifier `POST /api/server/services/<nom>/stop`, puis `/start`.
5. Vérifier que MediaFusion ne démarre pas sur une requête de flux.

Critère de sortie : chaque moteur est joignable via `8765`, et aucun client
n'a besoin de connaître son port.

### Phase 4 — Stremio Web et Streaming Server

1. Ouvrir `http://127.0.0.1:8765/stremio/`.
2. Vérifier les assets, le routeur hash et le service worker.
3. Vérifier `/streaming-server/settings` via `8765`.
4. Lire un flux réel : le player doit appeler `/streaming-server` et
   `/hlsv2` sur `8765`, jamais `11470`.
5. Vérifier les recherches, les changements de piste, les sous-titres et le
   seek (Range).

Critère de sortie : lecture réelle complète via `8765`, sans appel direct à
`11470`, `8080` ou `8000`.

### Phase 5 — Lancement et packaging

1. Fait en P2.2 : `DOWFLOW_LOCAL_SERVER=1` est le défaut du launcher.
2. Vérifier le lancement gelé (`--server`) et le mode source.
3. Vérifier que `desktop/liner/electron/dowflow-backend.ts` trouve `8765`.
4. Ajouter `dowflow_local_server`, `fastapi`, `uvicorn`, `httpx` et
   `websockets` au spec PyInstaller avant de basculer le backend embarqué.
5. Vérifier le jeton Desktop Electron sur les routes Flask.
6. Vérifier le watchdog : fermer le launcher doit arrêter les moteurs démarrés
   par le serveur central.

Critère de sortie : un utilisateur lance DowFlow et n'obtient qu'un seul port
visible, `8765`.

### Phase 6 — Retrait des ports

Traiter les ports un par un, jamais tous en même temps.

| Port | Condition avant retrait |
|---:|---|
| `8090` | addon installé et utilisé via `/addon` ; `film_service` ne le démarre plus en mode central |
| `8080` | `/stremio` sert le bundle ; plus aucune fenêtre/iframe ne pointe sur `8080` |
| `5001` | toutes les routes Flask validées via `/` ; Music utilise `8765` ; launcher par défaut migré |
| `8000` | Comet uniquement appelé par `/engines/comet` ; addon et proxy valident les flux |
| `7000` | WAStream optionnel validé via `/engines/wastream` |
| `7002` | LooStream optionnel validé via `/engines/loostream` |
| `7010` | Keyless validé via `/engines/keyless` |
| `8010` | MediaFusion validé via `/engines/mediafusion`, ou reste explicitement optionnel |

Après retrait, les moteurs peuvent conserver des ports loopback privés
(dynamiques ou fixes) tant qu'ils ne sont pas exposés et que le client ne les
connaît pas.

## 4. Commandes

### Démarrer le serveur central

```bash
.venv/Scripts/python.exe -m dowflow_local_server
```

### Démarrer le mode central via le launcher

```bash
DOWFLOW_LOCAL_SERVER=1 .venv/Scripts/python.exe launcher.py
```

Sous Windows, définir la variable dans l'environnement du processus ou via le
script de lancement.

### Vérifier l'état

```bash
curl http://127.0.0.1:8765/api/server/health
curl http://127.0.0.1:8765/api/server/status
curl http://127.0.0.1:8765/api/status
curl http://127.0.0.1:8765/manifest.json
```

### Démarrer/arrêter un service

```bash
curl -X POST http://127.0.0.1:8765/api/server/services/comet/start
curl -X POST http://127.0.0.1:8765/api/server/services/comet/stop
curl -X POST http://127.0.0.1:8765/api/server/services/stremio_stack/start
```

Ces requêtes doivent venir d'une origine locale (`http://127.0.0.1:8765`).
Un `curl` sans `Origin` est accepté car il n'est pas navigateur ; un navigateur
étranger est refusé par `LocalOriginGuard`.

## 5. Retour arrière

Le retour arrière ne touche pas aux données :

1. Arrêter le serveur central.
2. Relancer `launcher.py` sans `DOWFLOW_LOCAL_SERVER`.
3. Flask réutilise `5001` (ou le port suivant) et les services historiques.
4. Les bases et la bibliothèque sont inchangées.

Le serveur central n'écrit pas de schéma ni de migration. Il ne faut donc
jamais supprimer `dowflow.db`, `film-library.json`, `data/dowflow-extension.json`
ou `dowflow-reliability.db` pour revenir en arrière.

## 6. Critères de non-régression

Avant de retirer un port :

- [ ] toutes les routes publiques de l'ancien port ont un équivalent testé sur
      `8765` ;
- [ ] les pages, API, redirections et erreurs répondent avec les mêmes
      contrats ;
- [ ] le streaming réel fonctionne (recherche, lecture, seek, pistes,
      sous-titres) ;
- [ ] les WebSocket nécessaires fonctionnent ;
- [ ] aucun secret n'apparaît dans les réponses ou les logs ;
- [ ] un accès depuis une autre machine au port public est refusé ;
- [ ] les tests Python et Vitest passent ;
- [ ] les hachages des données utilisateur sont inchangés ;
- [ ] un redémarrage ne laisse aucun processus orphelin ;
- [ ] le retour arrière a été essayé.

## 7. Travail restant

- Valider une lecture réelle de bout en bout via `8765`.
- Rendre le mode central par défaut dans `launcher.py` et le packaging.
- Vérifier le lancement gelé et le jeton Desktop Electron.
- Valider MediaFusion ou documenter son maintien en option manuelle.
- Remplacer `WSGIMiddleware` par `a2wsgi` lorsque la version de Starlette le
  nécessitera.
- Retirer les démarrages de `8090` et `8080` du chemin central, puis les
  supprimer du code de production.
- Mettre à jour `docs/merge/MERGE_ARCHITECTURE.md` pour refléter le nouveau
  point d'entrée unique.
