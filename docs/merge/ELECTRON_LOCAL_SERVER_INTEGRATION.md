# Intégration du serveur local central dans Electron — P2.1

Statut : **implémenté et vérifié sur Windows** (branche `main`, commit P2.1 séparé).
Périmètre : le shell Electron « DowFlow Music » démarre le serveur central sur
`http://127.0.0.1:8765` et l’utilise comme unique backend. Les anciens ports
internes ne sont pas encore supprimés du dépôt ; ils ne sont plus utilisés par
le chemin Electron.

## 1. Résultat

| Exigence | Implémentation |
| --- | --- |
| Démarrage automatique | `LocalServerManager.start()` est appelé dans `app.whenReady()` **avant** `createWindow()`. |
| Attente de disponibilité | Sonde `GET /api/server/health` toutes les 250 ms, avec un délai maximal de 45 s. |
| Timeout / erreur | État `error` avec message affiché dans l’interface ; le processus enfant est arrêté si la sonde expire. |
| Démarrages multiples | Une seule promesse `start()` est partagée ; un serveur central déjà actif est **attaché**, pas relancé. |
| Redémarrage | Surveille la santé toutes les 5 s ; maximum 3 tentatives par 120 s, puis bouton « Réessayer ». |
| Point d’entrée unique | `dowflow-backend.ts` ne connaît que `http://127.0.0.1:8765` ; plus aucun scan de 5001 à 5010. |
| Jeton desktop | 32 octets aléatoires encodés en base64url, générés à chaque lancement. |
| Endpoints sensibles | Tous les `/api/server/*` sauf `/api/server/health` exigent `X-DowFlow-Desktop`. |
| Isolation Electron | `contextIsolation: true`, `nodeIntegration: false`, `webSecurity: true` conservés. |
| Réseau | Uvicorn et les sondes écoutent uniquement sur `127.0.0.1` ; le serveur n’est pas exposé au LAN. |
| Arrêt | `POST /api/server/shutdown` authentifié, puis arrêt de l’enfant, puis `taskkill /T /F` en dernier recours Windows. |
| Processus externes | Un serveur non possédé n’est jamais arrêté ; un port occupé par un service étranger produit une erreur et aucun kill. |
| Interface | Pastille « Serveur local : démarrage / actif / erreur / arrêté » et bouton « Réessayer ». |

## 2. Architecture

```text
Electron main
  ├─ LocalServerManager
  │    ├─ génère DOWFLOW_DESKTOP_TOKEN
  │    ├─ spawn python -m dowflow_local_server  (dev)
  │    │   ou resources/backend/DowFlow-Music.exe --server  (packagé)
  │    ├─ attend GET /api/server/health
  │    ├─ surveille la santé et redémarre au besoin
  │    └─ POST /api/server/shutdown avec le jeton
  ├─ dowflow-backend.ts  ──►  http://127.0.0.1:8765 uniquement
  └─ preload.ts  ──►  statut + « Réessayer » (jamais le jeton)

Serveur central (FastAPI/Uvicorn)
  ├─ DesktopSessionGuard  : jeton sur /api/server/*
  ├─ LocalOriginGuard     : Host loopback, Origin local, refus cross-site
  ├─ Flask historique     : pages et API existantes
  ├─ DowFlow Extension    : /addon et alias racine
  ├─ Stremio Web          : /stremio et proxy player
  └─ moteurs              : /engines/<nom>
```

Le renderer Liner reste le shell musical ; les pages Flask ne remplacent pas
l’interface Liner. Elles sont servies par le même serveur central et ont été
vérifiées en HTTP.

## 3. Cycle de vie

### Démarrage

1. `app.whenReady()` crée `LocalServerManager` avec la racine projet, les
   ressources, `app.isPackaged`, `DOWFLOW_DATA_ROOT` et le fichier
   `logs/local-server.log`.
2. Le gestionnaire génère le jeton, l’injecte dans l’environnement du processus
   Python et expose `DOWFLOW_BACKEND_URL=http://127.0.0.1:8765`.
3. Si `GET /api/server/health` renvoie `service = "DowFlow Local Server"`, le
   serveur existant est réutilisé (`owned: false`).
4. Si le port répond mais que le service n’est pas DowFlow, l’état passe à
   `error` et **aucun processus n’est tué**.
5. Sinon, le serveur est lancé et attendu jusqu’à 45 s. La fenêtre n’est créée
   qu’après ce démarrage.

En développement, la commande est `python -m dowflow_local_server` avec
`DOWFLOW_LOCAL_SERVER=1`. En version packagée, le gestionnaire cherche
`resources/backend/DowFlow-Music.exe` puis `DowFlow.exe`, et lance `--server`.

### Surveillance et récupération

- Sonde de santé toutes les 5 s lorsque l’état est `ready`.
- En cas de perte : état `error`, puis redémarrage avec backoff
  (750 ms, 1,5 s, 2,25 s, plafonné à 5 s).
- Trois échecs en 120 s maximum ; au-delà, le bouton « Réessayer » remet le
  compteur à zéro et relance proprement.
- `local-server:status` renvoie l’état courant ; `local-server:retry` déclenche
  une récupération. Les deux canaux passent par `handleTrusted`, avec contrôle
  de l’origine IPC.

### Arrêt

À `before-quit`, si cette instance possède un enfant encore vivant :

1. `POST /api/server/shutdown` avec le jeton, pour laisser Uvicorn exécuter son
   `lifespan` et arrêter les moteurs qu’il a lancés.
2. Attente de sortie (3 s), puis `child.kill()` (1 s).
3. Dernier recours Windows : `taskkill /PID <pid> /T /F`, uniquement sur le PID
   de l’enfant possédé. Cela couvre le shim Python et son processus Uvicorn.
4. Un watchdog Python arrête aussi les services si le parent Electron disparaît
   brutalement.

Si le serveur était déjà actif avant Electron (`owned: false`), il n’est pas
arrêté à la fermeture.

## 4. Sécurité

- **Jeton** : `crypto.randomBytes(32).toString("base64url")`, généré par
  lancement. Il n’est jamais envoyé au renderer ni écrit dans un fichier.
- **Protection** : `DesktopSessionGuard` compare avec `hmac.compare_digest`.
  `/api/server/health` reste public pour permettre la sonde initiale ; tous les
  autres endpoints `/api/server/*`, dont `status`, `services` et `shutdown`,
  exigent le header.
- **Flask** : en mode central, le jeton Flask ne protège plus que `/api/status`,
  afin de ne pas casser les pages historiques. Les routes lifecycle restent
  protégées par la garde ASGI.
- **Origines** : `LocalOriginGuard` refuse un `Host` non loopback, une `Origin`
  inconnue, `Origin: null`, et les écritures `Sec-Fetch-Site: cross-site`.
- **Réseau** : l’hôte est forcé sur `127.0.0.1` (ou `localhost`/`::1`) ; aucun
  bind `0.0.0.0`.
- **Electron** : `contextIsolation` et `webSecurity` restent actifs,
  `nodeIntegration` reste désactivé. Le preload n’expose que le statut et la
  commande de réessai.

## 5. Interface

`LocalServerStatus.tsx` affiche une pastille dans le shell Liner :

- `starting` : « Démarrage du serveur local… »
- `ready` : « Serveur local actif »
- `error` : message du gestionnaire et bouton « Réessayer »
- `stopped` : « Serveur local arrêté »

Les libellés existent dans `en.json` et `fr.json`. L’état est aussi diffusé à
toutes les fenêtres via `broadcastLocalServerStatus()`.

## 6. Tests réellement exécutés

### Tests automatisés

| Commande | Résultat |
| --- | --- |
| `node node_modules/typescript/bin/tsc -b` (dans `desktop/liner`) | **succès** |
| `node node_modules/vite/bin/vite.js build` | **succès** (renderer, main, preload) |
| `node node_modules/vitest/vitest.mjs run electron/local-server.test.ts` | **5 passed** |
| `.venv/Scripts/python.exe -m pytest -q test/test_local_server.py test/test_electron_shell.py` | **27 passed** |
| `.venv/Scripts/python.exe -m pytest -q` | **540 passed**, 1 skipped, 12 subtests, 1 warning, 120,19 s |
| `node node_modules/vitest/vitest.mjs run` | **174 fichiers passed**, 1068 tests passed, 1 skipped, 117,45 s |

Le test `test_music_packaging.py` a été adapté à la nouvelle architecture : il
vérifie désormais `LocalServerManager`, l’URL 8765, le header desktop, l’absence
d’URL 5001–5010 dans `dowflow-backend.ts`, et l’utilisation du gestionnaire dans
`main.ts` au lieu de l’ancien `startBundledDowflowBackend`.

Les fichiers Vitest `bundle-manager.test.ts` et `outageScenarios.test.ts`, qui
avaient expiré lors d’une première exécution sous forte charge, passent
isolément (26 tests) et dans la suite complète finale.

### Electron lancé réellement

Commande type (données et profil dans un dossier temporaire, jamais les données
utilisateur) :

```bash
cd desktop/liner
DOWFLOW_DATA_ROOT="<temp>/data" \
DOWFLOW_DESKTOP_TOKEN="p21-test-token" \
./node_modules/electron/dist/electron.exe . \
  --remote-debugging-port=9224 \
  --user-data-dir="<temp>/profile"
```

Constats observés dans l’application réelle :

- L’interface Liner se charge ; `window.linerElectron` est présent.
- `local-server:status` renvoie
  `{"state":"ready","owned":true,"origin":"http://127.0.0.1:8765","pid":...}`.
- La pastille affiche « Serveur local actif ».
- `GET /api/server/health` : **200**, service `DowFlow Local Server`.
- Pages vérifiées en HTTP sur 8765 : `/`, `/video`, `/film`, `/stremio/`,
  `/configure`, `/sources` : **200**.
- Manifeste central : **200**.
- API principales : `/api/music/settings`, `/api/music/folder`,
  `/api/films/status` : **200**.
- `/api/server/status` sans jeton : **403** ; avec un mauvais jeton : **403** ;
  avec le jeton attendu : **200**.
- `/api/server/services` avec jeton : **200**.
- Serveur enfant tué volontairement (`taskkill /PID <pid> /F`) : redémarrage
  automatique, `uptime` reparti à 0,4 s, `restarts: 1`, interface de nouveau
  active.
- Port 8765 occupé par `python -m http.server` : état `error`, message
  « Le port 8765 est déjà utilisé… », aucun serveur central lancé, serveur
  étranger toujours vivant.
- Après libération du port, clic « Réessayer » : état `ready`, santé **200**.
- Deuxième instance Electron : sortie immédiate (`SECOND_EXITED`), un seul
  listener sur 8765.
- Fermeture via `window.linerElectron.close()` : plus de listener 8765, plus de
  processus `dowflow_local_server`, plus d’Electron.
- Aucun fichier de données utilisateur n’a été ciblé : les essais utilisaient
  `DOWFLOW_DATA_ROOT` dans `%TEMP%`.

## 7. Limites et points non couverts

- **Packaging non testé** : `build/dowflow.spec` embarque désormais
  `dowflow_local_server`, FastAPI, Starlette, Uvicorn et Websockets, mais aucun
  installeur PyInstaller/Electron n’a été construit dans cette phase.
- **Pages Flask dans Electron** : le renderer reste Liner ; les pages ont été
  vérifiées par HTTP, pas à l’intérieur de la fenêtre Electron.
- **Accueil Liner** : le flux d’accueil musical échoue sans l’API musicale
  `localhost:1337`, indépendante du serveur central.
- **Anciens ports** : les routes et services historiques restent dans le code ;
  leur suppression est prévue pour une phase ultérieure.
- **Suite complète** : la première exécution Vitest avait subi cinq timeouts
  sous charge ; la réexécution complète finale passe intégralement (1068 tests,
  1 ignoré).

## 8. Fichiers modifiés

Principal :

- `desktop/liner/electron/local-server.ts` (nouveau)
- `desktop/liner/electron/local-server.test.ts` (nouveau)
- `desktop/liner/electron/main.ts`
- `desktop/liner/electron/dowflow-backend.ts`
- `desktop/liner/electron/preload.ts`
- `desktop/liner/src/app/LocalServerStatus.tsx` (nouveau)
- `desktop/liner/src/app/App.tsx`
- `desktop/liner/src/languages/locales/{en,fr}.json`

Serveur :

- `dowflow_local_server/security.py`
- `dowflow_local_server/app.py`
- `dowflow_local_server/__main__.py`
- `app.py`
- `launcher.py`
- `build/dowflow.spec`

Tests et documentation :

- `test/test_local_server.py`
- `test/test_music_packaging.py`
- `docs/merge/ELECTRON_LOCAL_SERVER_INTEGRATION.md`
