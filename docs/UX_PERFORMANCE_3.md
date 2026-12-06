# DowFlow UX & Performance 3.0 — audit et corrections

**Date :** 30 novembre 2026
**Périmètre :** navigation de `/configure`, latences réelles, configuration et
diagnostic WAStream/LooStream, section Engines, profils de recherche.
**Contraintes respectées :** aucun build, aucun packaging, aucun Docker, aucun
moteur supprimé, aucun code upstream réécrit, Delivery Engine et Smart Ranking
conservés, sauvegarde préalable effectuée.

Sauvegarde avant modification :
`backups/dowflow-ux-performance-3-20261130-232021` (10 762 fichiers, sans
`films/`, `node_modules`, `.venv`, bases runtime ni secrets).

## 1. Audit — mesures avant correction

Outil ajouté : `tools/audit_latency.py` (lecture seule). Il mesure TTFB et temps
total, en connexion persistante et avec un client neuf, plus la fusion et le
classement locaux sur une charge Comet réelle et le CPU/RAM des processus.

Résultats initiaux (profil Équilibré, Comet actif, 5 mesures) :

| Endpoint | p50 | p95 |
|---|---:|---:|
| `/configure` | **2 839,6 ms** | 2 867,8 ms |
| `/dowflow` | **2 836,6 ms** | 2 842,3 ms |
| `/system/status` | **2 815,1 ms** | 2 853,6 ms |
| `/unified/status` | 4,8 ms | 6,5 ms |
| `/health` | 5,5 ms | 7,3 ms |
| `/stream/movie/tt0012349` | **236,7 ms** | 266,7 ms |
| `/stream/series/tt8014982:1:1` | **220,7 ms** | 297,6 ms |
| Comet direct `/stream/movie/tt0012349` | 10,4 ms | 11,0 ms |

Détail mesuré du `status()` du Service Manager :

```text
comet              health=True    25,7 ms   port ok
wastream           health=False 1021,5 ms   port 356,2 ms
loostream          health=False 1022,8 ms   port 355,0 ms
dowflow_extension  health=True    17,4 ms
status() total                2823,6 ms
```

### Causes identifiées

1. **Sondes de services séquentielles avec des timeouts pleins.** Chaque moteur
   arrêté coûtait ~1,38 s : la connexion TCP vers un port fermé n'échoue pas
   immédiatement sous Windows (~0,35 s), puis la sonde HTTP attendait son
   timeout d'1 s. Deux moteurs arrêtés = 2,76 s en série, payés à **chaque**
   chargement de `/configure` et `/dowflow`.
2. **Triple attente en série dans `/configure`** : état Comet (santé), puis
   `status_all()`, puis Delivery, puis Service Manager — alors qu'ils sont
   indépendants.
3. **Client HTTP recréé à chaque requête moteur.** `httpx.AsyncClient` était
   instancié dans un `async with` par appel : aucune connexion keep-alive, un
   handshake TCP par recherche, et le coût se répétait à chaque profil.
4. **Extraction de features dupliquée** : `filter_streams` puis `rank_streams`
   relançaient les mêmes regex sur chaque flux.
5. **Aucune mise en cache du snapshot de services** : le coût ci-dessus était
   repayé même sans changement d'état.

## 2. Corrections appliquées

| Correction | Fichier | Effet mesuré |
|---|---|---|
| Sondes parallèles + port fermé → pas de sonde HTTP | `service_manager.py` | 2,82 s → 0,8 ms (cache) / ~0,4 s à froid |
| Snapshot de services avec TTL 2 s + `invalidate()` après start/stop/restart | `service_manager.py` | pages instantanées |
| Timeouts bornés (0,6 s santé / 0,2 s port) | `service_manager.py` | borne le pire cas |
| `asyncio.gather` pour Delivery + moteurs + services | `app.py` | plus d'addition des latences |
| Client `httpx` persistant par moteur (pool 16, keep-alive 30 s) + recréation si la boucle asyncio change | `engines/stremio.py` | recherche 237 ms → **39 ms** |
| Extraction de features calculée une fois, réutilisée filtre + classement | `core/unified.py`, `core/ranking.py` | classement 9,1 ms → 8,1 ms, filtre 8,2 ms → 7,8 ms |
| État par moteur (dernière erreur, latence, nombre de flux, horodatage) | `engines/stremio.py` | diagnostic réel dans l'UI |

### Mesures après correction

| Endpoint | avant p50 | après p50 | gain |
|---|---:|---:|---:|
| `/configure` | 2 839,6 ms | **5,9 ms** | −2 833,7 ms |
| `/dowflow` | 2 836,6 ms | **4,3 ms** | −2 832,3 ms |
| `/configure`, client neuf | 2 835,6 ms | **7,0 ms** | −2 828,6 ms |
| `/system/status` | 2 815,1 ms | **0,8 ms** | −2 814,3 ms |
| film `tt0012349` | 236,7 ms | **39,3 ms** | −197,4 ms |
| série `tt8014982:1:1` | 220,7 ms | **31,8 ms** | −188,9 ms |
| Comet direct (référence) | 10,4 ms | 9,0 ms | — |

Recherche enregistrée par `/configure` après correction : **23 flux, premier
résultat 17 ms, total 27 ms**. CPU au repos : 0 % ; RSS extension ~72 Mo.

Ces gains ne suppriment aucun moteur et ne réduisent aucun timeout utile : les
profils Rapide / Équilibré / Complet gardent leur sémantique (`fast` 0,75 s de
grâce, `complete` attend le timeout moteur max + 2 s).

## 3. Navigation de `/configure`

- **Tableau de bord DowFlow** : lien direct `/dowflow`.
- **← Retour à Stremio** : revient par l'historique à la page précédente
  lorsqu'elle existe (onglet ouvert depuis Stremio Web, ou page de configuration
  chargée dans la fenêtre DowFlow). Sinon, dans un navigateur, ouvre Stremio Web
  local (`127.0.0.1:8080`) dans le même onglet ; dans un client embarqué sans
  historique, la page DowFlow reste ouverte, elle n'est plus fermée
  automatiquement.
- **Fermer la configuration** : `window.close()`, avec message si le navigateur
  refuse.
- **Aucune sauvegarde automatique** : les champs ne déclenchent qu'un état
  « modifications non enregistrées ». Le bouton Enregistrer est **désactivé**
  quand rien n'a changé, et un clic sans modification est ignoré
  (`stopImmediatePropagation` en phase capture).
- **Avertissement uniquement si nécessaire** : `beforeunload` et les deux
  boutons de sortie ne demandent confirmation qu'en cas de modification réelle.
- **Paramètres préservés entre les pages** : brouillon dans `sessionStorage`
  (hors secrets), restauré seulement si l'empreinte de configuration serveur
  (`config_revision`) correspond ; sinon il est jeté pour éviter d'écraser une
  configuration modifiée ailleurs.
- **Stremio Web / application DowFlow** : la page de configuration reste
  servie par l'addon. Dans l'application DowFlow (pywebview/WebView2), le clic
  sur l'engrenage ouvre `/configure` dans la fenêtre elle-même au lieu du
  navigateur par défaut ; « Retour à Stremio » revient à la page précédente par
  l'historique. Seul un vrai navigateur sans historique rejoint Stremio Web.

Vérifié dans le navigateur local sur la page réellement servie :

```text
avant édition   : « aucune modification », bouton Enregistrer désactivé
après édition   : « modifications non enregistrées », bouton actif, brouillon créé
après retour    : « aucune modification », bouton désactivé, brouillon effacé
lignes Engines  : 3 · champ jeton TMDB WAStream présent
```

## 4. Section Engines (historique)

> **Mise à jour B2.0 (6 décembre 2026) :** les panneaux de configuration
> Engines ne sont plus rendus dans `/configure`. Les endpoints
> `/api/engines/setup` et `/api/services/restart` ont été retirés avec eux ;
> `/api/engines` reste le diagnostic en lecture seule. Voir
> `docs/B2.0-DEBRID-AUDIT.md` pour l'architecture actuelle.

Chaque moteur affichait : nom et URL réellement appelée, activation, état réel,
temps de réponse, nombre de résultats, dernière erreur, bouton **Tester**,
bouton **Redémarrer** (actif uniquement si le Service Manager possède le
processus — sinon désactivé avec la raison), et un panneau de configuration.

`Tester tous les moteurs` interroge les moteurs en parallèle et les affiche au
fur et à mesure via SSE (`/api/engines/test/stream`) : chaque moteur apparaît
dès sa réponse, avec sa latence et son nombre de flux, sans attendre le plus
lent. `POST /api/engines/test` existe aussi pour un test ponctuel.

Endpoints ajoutés :

```text
GET  /api/engines                  état réel + services + manques de configuration
GET  /api/engines/test/stream      test progressif (SSE)
POST /api/engines/test             test JSON de tous/plusieurs moteurs
POST /api/engines/setup            retiré en B2.0
POST /api/services/restart         retiré en B2.0
```

Toutes les écritures vérifient l'origine (`Origin` non local → 403) ; le
redémarrage réutilise la vérification d'identité du Service Manager.

Test réel : `POST /api/services/restart` sur Comet (processus externe) →
`comet n'a pas été arrêté : processus externe ou non possédé par DowFlow`,
Comet toujours joignable.

## 5. Pourquoi WAStream ne retournait aucun flux

Chaîne complète mesurée, étape par étape :

1. **Aucun fichier `.env`** dans `films/wastream`. Le service refusait de
   démarrer :
   `ValidationError: SECRET_KEY is required and must be at least 32 characters`.
   C'est la cause du « hors ligne » observé jusqu'ici.
2. Avec une clé générée, WAStream démarre mais **`/manifest.json` répond 404** :
   ses routes Stremio sont préfixées par utilisateur
   (`/{uuid}/{mot-de-passe-chiffré}/manifest.json`). L'URL `http://127.0.0.1:7000`
   configurée dans DowFlow ne pouvait donc jamais fonctionner.
3. Un utilisateur a été créé réellement via son API (`POST /user`, configuration
   `debrid_services`) : manifeste **200** (`WAStream | AD`), puis
   `/stream/movie/tt0012349` → **`{"streams": []}`** avec, dans son propre log :
   `No TMDB token` → `TMDB metadata failed for tt0012349`.
4. Ses propres logs au démarrage confirment aussi l'absence de sources :
   `No direct source or import feeder configured; the addon will not find
   content`, toutes les sources `NOT CONFIGURED`.

Conclusion : WAStream exige **quatre** éléments, dont aucun n'était présent :
clé `SECRET_KEY`, URL utilisateur préfixée, **jeton TMDB**, **clé débrideur** et
au moins **une source**. DowFlow peut désormais saisir les quatre dans
`/configure` : la clé secrète et le domaine source vont dans `.env`, le compte
débrideur est créé via l'API WAStream (elle chiffre la clé), et l'URL préfixée
est enregistrée comme URL du moteur.

## 6. Pourquoi LooStream ne retournait aucun flux

LooStream démarre correctement (`manifest` 200) mais son URL racine ne porte
aucune configuration. Mesuré :

```text
GET http://127.0.0.1:7002/stream/movie/tt0012349.json
{"streams":[{"name":"LooStream ⚠️","title":"Pseudo requis\nOuvre la configuration
et ajoute un pseudo pour activer l'addon."}]}
```

Sa configuration est un JSON base64 **dans le chemin** de l'URL. Avec un pseudo
encodé, la recherche s'exécute réellement, puis :

```text
[TMDB] No API key configured!
[Stream] Could not get TMDB info
{"streams":[]}
```

Conclusion : deux paramètres manquaient — le **pseudo** (sinon l'addon refuse de
servir) et la **clé TMDB** (sinon aucune résolution IMDB → titre). Le mode de
livraison (`direct`, `local`, `mediaflow`) est le troisième réglage utile.

DowFlow construit maintenant cette URL depuis `/configure` (pseudo, clé TMDB,
mode de livraison, qualité préférée) et affiche les manques en clair.

## 7. Qualité de recherche

Aucun moteur n'a été retiré ni son timeout réduit. Les profils restent
disponibles et inchangés dans leur comportement. Les résultats partiels
continuent d'être fusionnés par le Smart Ranking ; le test progressif concerne
l'interface Engines (SSE), car le protocole addon Stremio attend une réponse
`/stream` unique — DowFlow ne peut pas envoyer des flux en plusieurs réponses au
client.

## 8. Vérifications

```text
python -m pytest -q                         204 passed, 6 subtests passed (41 s)
python -m compileall -q dowflow_extension   OK
tools/audit_latency.py avant/après          comparaison chiffrée ci-dessus
POST /api/engines/test                      comet : 49 flux, 13 ms
Origin externe sur /api/engines/test        403
POST /api/services/restart (comet externe)  refusé, Comet toujours en ligne
POST /api/engines/setup (LooStream)         URL encodée + manque TMDB signalé
Création utilisateur WAStream réelle         manifeste 200, flux [] + « No TMDB token »
UI /configure (DOM)                         navigation, 3 lignes Engines, brouillon OK
```

Tests ajoutés : `test/test_ux_performance.py` (8 tests) — URL LooStream
aller/retour et diagnostics, `.env` WAStream idempotent, sondes parallèles et
cache, présence de la navigation et des préférences de qualité/langues, garde d'origine,
configuration LooStream sans clé TMDB, configuration WAStream sans débrideur,
équivalence du classement avec cache de features.

## 9. Limites restantes (honnêtes)

- **Aucune lecture réelle WAStream ou LooStream n'a été validée.** Les deux
  moteurs nécessitent des clés personnelles (débrideur + TMDB) que je n'ai pas.
  Le câblage est vérifié jusqu'à la réponse réelle du moteur ; la lecture vidéo
  reste à confirmer avec les clés de l'utilisateur.
- **WAStream** : aucune source n'est configurée ; même avec un débrideur, sans
  domaine source il ne trouvera rien.
- **LooStream** : sans clé TMDB, `{"streams":[]}` est la réponse normale. Le mode
  `mediaflow` exige en plus une instance MediaFlow (non disponible ici).
- **Test progressif** : limité à l'interface Engines ; le protocole addon ne
  permet pas un envoi progressif des flux à Stremio.
- Les mesures CPU/RAM portent sur les processus backend locaux, pas sur la
  machine entière ni sur le navigateur.
- Stremio Desktop n'a pas été utilisé dans cette phase ; la navigation a été
  conçue pour les deux clients mais seule la page locale a été inspectée.

## 10. Reproduire l'audit

```bat
.venv\Scripts\python.exe tools\audit_latency.py --repeats 5 --output logs\audit-latency-after.json --compare logs\audit-latency-before.json
```

Démarrage des moteurs : `.venv\Scripts\python.exe -m dowflow_extension.service_manager start` puis `http://127.0.0.1:8090/dowflow`.
