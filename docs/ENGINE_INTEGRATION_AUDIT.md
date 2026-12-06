# DowFlow Engine Integration — audit et rapport

**Date :** 30 novembre 2026  
**Périmètre :** Comet, WAStream, LooStream, orchestration, classement et configuration.  
**Statut :** adaptateurs et orchestrateur livrés et testés localement ; validation de lecture réelle limitée par l'absence de sources/débrid/TMDB et par l'absence de test dans Stremio.

## 1. Décision d'architecture

Les trois moteurs restent des addons Stremio **indépendants**. DowFlow ne copie
ni ne réécrit leurs scrapers, proxys ou modèles de données. L'extension ajoute :

- un adaptateur HTTP Stremio commun ;
- une recherche parallèle avec timeout indépendant et résultats partiels ;
- une déduplication et un classement locaux ;
- une configuration et des diagnostics.

```text
Stremio
  │
  ▼
DowFlow Extension (FastAPI, 127.0.0.1:8090)
  ├── catalogue local + Delivery Engine
  ├── Unified Search (core/unified.py)
  ├── Smart Ranking (core/ranking.py)
  └── adaptateurs HTTP
        ├── Comet     127.0.0.1:8000   (GPL-3.0, non copié)
        ├── WAStream 127.0.0.1:7000   (MIT, optionnel)
        └── LooStream 127.0.0.1:7002  (MIT, optionnel)
```

Aucun proxy interne des moteurs n'est dupliqué. Le Delivery Engine DowFlow reste
la couche de livraison de l'extension et continue de gérer Direct/HTTP/HLS,
jetons, allowlist, anti-SSRF et limites.

## 2. Dépôts et licences

| Moteur | Dépôt | Version / commit | Licence | Copie dans DowFlow |
|---|---|---|---|---|
| Comet | dépôt local existant | v2.59.0, `a3b75ec` | GPL-3.0 | **Non** |
| WAStream | `https://gitlab.com/10ho/wastream` | v3.9.1, `356faff` | MIT | Non : clone isolé `films/wastream` |
| LooStream | `https://github.com/Loo-Stick/LooStream` | v1.31.0, `a8732ea` | MIT | Non : clone isolé `films/loostream` |

Les clones sont dans `films/`, déjà ignoré par le dépôt DowFlow. Ils ne font pas
partie du code livré et ne sont pas nécessaires aux tests automatisés.

## 3. Modules livrés

| Fichier | Rôle |
|---|---|
| `dowflow_extension/engines/base.py` | erreurs d'adaptateur (`timeout`, `network`, `http`, `config`) |
| `dowflow_extension/engines/normalize.py` | normalisation Stremio, provenance, clé de déduplication, rejet des liens externes seuls |
| `dowflow_extension/engines/stremio.py` | client HTTP commun : manifeste, capacités, santé, streams, timeout |
| `dowflow_extension/engines/adapters.py` | déclarations Comet, WAStream, LooStream |
| `dowflow_extension/engines/registry.py` | registre et diagnostics parallèles |
| `dowflow_extension/core/unified.py` | recherche parallèle, timeouts, annulation, cache, erreurs partielles |
| `dowflow_extension/core/cache.py` | cache TTL borné, protection des URLs temporaires |
| `dowflow_extension/core/availability.py` | historique borné de disponibilité par moteur/flux |
| `dowflow_extension/service_manager.py` | démarrage/arrêt, health checks, ports, CPU/RAM, logs, orphelins |
| `dowflow_extension/installer.py` | installation/vérification des environnements isolés |
| `dowflow_extension/core/ranking.py` | déduplication inter-moteurs, score et fusion des provenances |
| `dowflow_extension/delivery/config.py` | `EngineConfig`, `EnginesConfig`, `PreferencesConfig`, persistance |
| `dowflow_extension/app.py` | `/stream`, `/health`, `/unified/status`, `/api/config`, page de configuration |
| `test/test_engine_integration.py` | tests avec vrais serveurs Stremio loopback |

## 4. Comet

Comet conserve son dépôt, son processus et son proxy. Aucun fichier Comet n'a été
modifié.

Validation réelle le 30/11/2026 :

- manifeste `stremio.comet.fast`, version `2.0.0` ;
- ressources `stream` movie/series, préfixes `tt`/`kitsu` ;
- `GET /stream/movie/tt1254207.json` : **16 flux** ;
- le nouvel adaptateur `CometEngine` lit ces 16 flux ;
- la recherche unifiée Comet + WAStream renvoie **16 flux**, sans doublon.

## 5. WAStream

### Routes vérifiées dans le code

- `GET /{user_uuid}/{enc_password}/manifest.json` : manifeste sécurisé ;
- `GET /{user_uuid}/{enc_password}/stream/{type}/{id}` : flux ;
- `GET /health` : santé ;
- création d'utilisateur via `POST /user` ;
- manifeste `community.wastream`, types movie/series/anime, préfixes `tt`/`kitsu`.

### Instance locale réelle

- clone `films/wastream`, environnement Python isolé ;
- `GET /health` : `status=healthy`, version `3.9.1`, base SQLite active ;
- utilisateur de test créé, manifeste sécurisé `community.wastream` v3.9.1 ;
- flux `tt1254207` : `{"streams":[]}` car aucune source DDL, aucun débrid et
  aucun TMDB ne sont configurés ;
- l'adaptateur DowFlow lit le manifeste et le flux sécurisé avec l'URL complète
  `http://127.0.0.1:7000/<uuid>/<mot-de-passe-chiffré>`.

### Compatibilité rencontrée

WAStream déclare `selectolax` sans borne supérieure. `selectolax>=1.0` a supprimé
le backend `modest` importé par WAStream, ce qui empêche le démarrage. Le clone a
été lancé avec `selectolax<1.0` (**0.4.13**) ; **aucun code WAStream n'a été
modifié**. Cette dépendance devra être épinglée en amont ou dans l'installation
locale.

### Limites

- Sans source, débrid, TMDB et mot de passe d'addon, aucun flux réel ne peut être
  produit.
- Le préfixe sécurisé est obligatoire pour l'adaptateur ; l'URL racine
  `http://127.0.0.1:7000` seule ne suffit pas.
- Le proxy interne WAStream n'a pas été activé ni dupliqué.

## 6. LooStream

### Routes vérifiées dans le code

- `GET /manifest.json` et `GET /:config/manifest.json` ;
- `GET /stream/:type/:id.json` et `GET /:config/stream/:type/:id.json` ;
- `/configure`, `/api/health`, `/api/cache`, proxy local `/proxy/*` ;
- manifeste `community.loostream.stremio`, types movie/series, préfixes
  `tt`/`tmdb:`.

### Instance locale réelle

- clone `films/loostream`, build TypeScript dans `dist/` ;
- `better-sqlite3` a nécessité l'installation du binaire précompilé
  (`prebuild-install`) ; aucun code source LooStream n'a été modifié ;
- `GET /manifest.json` : `community.loostream.stremio` v1.31.0 ;
- `GET /api/health` : `degraded` (plusieurs sources externes indisponibles) ;
- `GET /stream/movie/tt1254207.json` : un message de configuration
  (« Pseudo requis ») avec `externalUrl` seulement, pas une vidéo.

### Traitement DowFlow

Le normaliseur **rejette les objets qui ne contiennent qu'un `externalUrl`** :
ce sont des invitations à ouvrir `/configure`, pas des flux lisibles. LooStream
n'apparaît donc pas comme un faux flux dans Stremio. Un flux valide peut avoir
`url`, `infoHash` ou `ytId`.

### Limites

- Aucun pseudo LooStream, aucune clé TMDB et aucun MediaFlow réels n'ont été
  fournis ; aucun flux vidéo LooStream n'a donc été validé.
- Les modes Direct / MediaFlow / Local et le proxy propre à LooStream restent
  gérés par LooStream ; DowFlow ne les réimplémente pas.
- Le test `/api/health` est un diagnostic du moteur, pas une preuve de lecture.

## 7. Unified Search et Smart Ranking

### Recherche

- les moteurs activés sont lancés en parallèle ;
- chaque adaptateur a son propre timeout ;
- un timeout global annule les tâches restantes ;
- une erreur d'un moteur est conservée sans bloquer les autres ;
- les résultats partiels sont renvoyés ;
- le cache est optionnel, avec TTL et nombre maximal d'entrées ;
- une recherche concurrente identique partage la même tâche ;
- les URLs de diagnostic ne sont pas injectées dans les flux.

### Déduplication

La clé privilégie `infoHash` + `fileIdx` + nom de fichier, puis `url`,
`externalUrl` ou `ytId`. Les doublons inter-moteurs sont fusionnés : le meilleur
représentant est conservé, `dowflowEngines` liste les provenances et
`dowflowDuplicateCount` compte les sources.

### Score

Le classement est local et explicable. Il combine :

- résolution (2160/1440/1080/720/576/480/360) ;
- qualité préférée (`auto` ou valeur explicite) ;
- HDR et Dolby Vision ;
- codec HEVC/AV1/H.264 ;
- langues audio préférées ;
- sous-titres préférés ;
- taille connue et taille raisonnable ;
- fiabilité observée (historique de disponibilité) ;
- latence mesurée ;
- source directe et indicateur de cache.

La priorité du moteur **n'ajoute plus de points** : le classement est indépendant
de l'origine du flux. Les filtres optionnels (résolution minimale, qualités
exclues, taille maximale) ne suppriment jamais un flux dont la métadonnée est
inconnue. Les liens externes seuls sont filtrés avant le classement.

### Cache

`cache_enabled=false` par défaut. `cache_ttl` (5–3600 s), `cache_max_entries`
(1–256) et `cache_enabled` sont configurables. Le cache est vidé lors d'un
changement de configuration. `cache_stable_only=true` par défaut : un résultat
contenant seulement une URL temporaire n'est jamais réutilisé. Un cache
métadonnées séparé (TTL 300 s) sert `/meta`, et l'historique de disponibilité est
borné et séparé des résultats.

## 8. Configuration et diagnostics

La page `/dowflow/config` et `POST /api/config` acceptent :

- `engines.comet`, `engines.wastream`, `engines.loostream` : `enabled`, `url`,
  `priority`, `timeout`, `max_results` ;
- `preferences` : qualité préférée et minimale, qualités exclues, taille
  maximale, langues audio, sous-titres, HDR, Dolby Vision, HEVC, nombre de
  résultats, cache, TTL, entrées et timeout global.

Les réglages de performance (concurrence, tentatives, délai après le premier
résultat, historique de disponibilité, timeouts adaptatifs et monitoring) ne
sont plus exposés dans `/api/config` : ils sont calculés automatiquement par
`core/performance.py`. Les anciennes clés présentes dans un fichier de
configuration sont ignorées.

Endpoints :

- `GET /stream/{type}/{id}.json` : recherche unifiée ;
- `GET /health` : catalogue, Delivery, moteurs, cache, préférences ;
- `GET /unified/status` : manifestes, capacités, priorités, cache ;
- `GET /configure` : page locale ouverte par le bouton Configure de Stremio ;
- `GET /dowflow/config` : formulaire et diagnostics ;
- `GET /system/status` : état des services, PID possédés, CPU/RAM ;
- `GET/POST /api/config` : configuration avec sauvegarde horodatée.

Valeurs par défaut : Comet activé ; WAStream et LooStream désactivés. Une URL
WAStream doit inclure le préfixe utilisateur sécurisé.

## 9. Tests exécutés

Commande :

```bash
./.venv/Scripts/python.exe -m pytest -q \
  test/test_engine_integration.py \
  test/test_dowflow_extension.py \
  test/test_delivery_engine.py \
  test/test_film_service.py \
  test/test_ultimate_stability.py
```

Résultat final Ultimate : **54 passed, 1 warning** (avertissement de
dépréciation Starlette/httpx, sans échec).

Les sept tests d'intégration couvrent :

1. deux moteurs parallèles, déduplication et classement ;
2. moteur cassé non bloquant ;
3. timeout d'un moteur avec résultats partiels ;
4. préférence 4K/Dolby Vision ;
5. mise à jour des moteurs et préférences par l'API, cache et diagnostics.
6. rejet des liens de configuration `externalUrl` sans média lisible ;
7. cache : une seconde recherche ne rappelle pas le moteur.

Validation réelle complémentaire : configuration temporaire avec les trois
moteurs actifs → `/health` `ok`, trois moteurs en ligne, `/stream` 200 avec
16 flux Comet, `/unified/status` 200, `/dowflow/config` 200.

## 10. Non testé / limites restantes

- Lecture réelle d'un flux WAStream ou LooStream dans Stremio : impossible sans
  source/débrid/TMDB/pseudo configurés.
- Lecture HLS externe avec coupure Internet : non testée.
- MediaFlow réel : non disponible ; le Delivery Engine conserve son adaptateur
  facultatif.
- Aucune validation de lecture vidéo dans Stremio officiel ; le bouton
  Configure et `/configure` ont seulement été vérifiés en HTTP local.
- Le service manager ne tue pas les processus qu'il n'a pas lancés.
- LooStream et WAStream restent des sidecars optionnels ; leur installation
  complète dans le packaging Windows n'est pas automatisée.
- Le proxy interne de WAStream/LooStream n'est volontairement pas dupliqué.

## 11. Sauvegardes

- Avant cette phase : `backups/dowflow-engine-integration-20261130-213413/`.
- Sauvegarde antérieure : `backups/dowflow-extension-20261130-210831/`.
- Aucun commit n'a été créé.
