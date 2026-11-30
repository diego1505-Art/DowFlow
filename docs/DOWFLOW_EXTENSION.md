# DowFlow Extension — Audit Phase 1 et plan directeur

**Projet :** DowFlow Extension (nom de travail : UnifiedStream Ultimate)
**Version visée :** 1.0
**Plateforme :** Windows 10/11 64 bits, installation locale, sans Docker
**Statut :** **Phase 1 terminée. Addon FastAPI, catalogue local, Delivery Engine v1, moteurs Comet/WAStream/LooStream, Unified Search et Smart Ranking livrés et testés localement. La lecture réelle WAStream/LooStream reste limitée par leurs sources externes.**
**Date :** 30 novembre 2026

## État d'implémentation — 30 novembre 2026

| Brique | État |
|---|---|
| Addon FastAPI `dowflow_extension/` | Livré sur `127.0.0.1:8090` : manifest, catalog, meta, stream, `/health`, `/dowflow` |
| Catalogue local | Livré : lecture de `downloads`, fichiers existants uniquement, parsing des noms, films et séries |
| Livraison des fichiers | Livrée : jetons signés, `HEAD`, `Range`/206, CORS, refus des chemins non autorisés |
| Adaptateur Comet | Livré : appels HTTP vers le Comet local sur `127.0.0.1:8000`, déduplication, timeout, santé |
| Adaptateurs WAStream / LooStream | Livrés : clones isolés MIT, adaptateurs HTTP, manifestes, capacités, erreurs et timeouts ; désactivés par défaut |
| Unified Search | Livré : recherche parallèle, timeouts indépendants, annulation globale, résultats partiels, cache optionnel |
| Smart Ranking 2.0 | Livré : déduplication inter-moteurs, résolution, HDR/Dolby Vision, codec, audio, sous-titres, taille, fiabilité observée et latence ; priorité moteur retirée du score |
| Préférences | Livrées : qualité, langues audio, sous-titres, HDR, DV, HEVC, cache, TTL, nombre de résultats, timeout global |
| Intégration Stremio | Livrée : entrée Comet remplacée par DowFlow Extension, dépendance du fork mise à jour, bundle reconstruit |
| Migration des anciens profils | Livrée : l'ancienne entrée `stremio.comet.fast` est retirée au chargement |
| Démarrage | Livré : `film_service.ensure_stack()` démarre l'extension ; `status()` expose 4 services |
| Delivery Engine | Livré : Direct, proxy HTTP avec Range, proxy HLS avec réécriture, jetons signés, allowlist, anti-SSRF, redirections revalidées, limites et métriques |
| Configuration locale | Livrée : page `/dowflow/config`, API `/api/config`, sauvegarde horodatée, secrets jamais réaffichés |
| Services optionnels | Livrés comme désactivés par défaut : MediaFlow, TMDB, AIOStreams, Trakt ; aucun appel au démarrage |

**Comet n'a pas été recloné ni copié.** Le Comet local déjà modifié reste le
moteur torrent ; l'addon ne fait que l'appeler en HTTP local.

**Livrés dans le jalon Delivery Engine :** `dowflow_extension/delivery/`
(manager, Direct, HTTP, HLS, MediaFlow facultatif, sécurité, limites), les
routes `/proxy/http/{token}`, `/proxy/segment/{token}`, `/proxy/hls/{token}`,
`/delivery/status`, `/api/config`, `/dowflow/config`, et les tests réels avec
serveur HTTP local (Range/206, redirections, SSRF, playlists, clés et segments).
Voir `docs/DELIVERY_ENGINE_AUDIT.md`.

**Reste à valider :** lecture réelle d'un flux WAStream/LooStream dans Stremio
avec sources, débrid, TMDB et pseudo configurés ; MediaFlow réel ; coupure
Internet physique ; packaging Windows des sidecars. Voir
`docs/ENGINE_INTEGRATION_AUDIT.md` pour le rapport détaillé et les limites.

### Jalon Engine Integration — 30 novembre 2026

- Adaptateurs : `dowflow_extension/engines/`.
- Orchestrateur et classement : `dowflow_extension/core/`.
- Routes : `/stream/{type}/{id}.json`, `/unified/status`, `/health` enrichi,
  `/api/config` et `/dowflow/config` étendus aux moteurs et préférences.
- Comet live : manifeste v2.0.0, 16 flux pour `tt1254207`.
- WAStream live : v3.9.1, manifeste sécurisé, `/health` healthy, flux vide sans
  source/débrid (attendu).
- LooStream live : v1.31.0, manifeste lu, `/api/health` degraded, message de
  configuration `externalUrl` filtré comme non lisible.
- Tests : **54 passed** (dont tests d'intégration, Delivery réels et scénarios Ultimate).

### Jalon Ultimate Performance & Stability — 30 novembre 2026

- Installation reproductible sans Docker : `installer.py`, `engines.lock.json`,
  BAT install/start/stop/update ; environnements WAStream/LooStream isolés.
- Service manager central : ordre, health checks, ports, verrou anti-double
  instance, PID possédés, CPU/RAM, logs, orphelins.
- Performance : concurrence bornée, timeouts adaptatifs, grace après premier
  résultat, cache TTL séparé, protection des URLs temporaires, historique de
  disponibilité.
- Bouton Configure Stremio : `behaviorHints.configurable: true` et page locale
  directe `GET /configure`.
- Rapport et mesures : `docs/ULTIMATE_PERFORMANCE_STABILITY.md`.

---

## 0. Décision en une page

Le cahier des charges demande de fusionner Comet, WAStream et LooStream dans un
addon unique, avec un Core, un système de proxy et un catalogue local. Après
audit, une fusion littérale du code des trois projets n'est pas la bonne
approche :

1. **Comet est sous GPL-3.0.** DowFlow est sous Apache-2.0. Recopier du code
   Comet dans DowFlow ferait basculer l'ensemble combiné sous GPL-3.0. La seule
   manière propre de conserver ses fonctions sans changer la licence de DowFlow
   est de garder Comet comme **moteur séparé, exécuté dans son propre processus,
   joint par HTTP local**. Ses éventuelles modifications restent dans son dépôt
   GPL.
2. **Réécrire Comet serait un projet à part entière** (scrapers, classement TPR,
   cache, débrid, proxy, dashboard) et ferait perdre la parité fonctionnelle que
   le cahier des charges exige de préserver.
3. **WAStream et LooStream sont sous MIT**, donc adaptables avec attribution.
   Ils restent eux aussi des moteurs optionnels, pas du code à fondre dans le
   Core.
4. **Le catalogue local est absent du plan initial.** Il devient un module de
   première classe, indépendant des moteurs : il liste les fichiers réellement
   téléchargés par DowFlow et les sert au lecteur, même si Comet, WAStream ou
   LooStream sont arrêtés.

**Architecture recommandée (Option A) :**

```text
Stremio Web
    │  un seul manifest
    ▼
DowFlow Extension  (Apache-2.0, addon local)
    ├── Addon API (manifest, catalog, meta, stream, subtitles)
    ├── DowFlow Core (orchestration, normalisation, déduplication, classement)
    ├── Local Catalog (SQLite DowFlow + serveur de fichiers local)
    ├── Delivery Engine (direct, proxy HTTP, proxy HLS, MediaFlow optionnel)
    └── Adaptateurs de moteurs (HTTP local, processus isolés)
           ├── Comet      (GPL-3.0, non copié, 127.0.0.1:8000)
           ├── WAStream   (MIT, optionnel, 127.0.0.1:7000)
           └── LooStream  (MIT, optionnel, 127.0.0.1:7002)
```

**Décisions prises :**

- **D1 — Comet :** le Comet local existant reste le moteur GPL, dans son propre
  processus. Il n'est ni recloné ni copié dans DowFlow.
- **D2 — Langage :** Python/FastAPI pour le Core et l'addon ; LooStream restera
  un sidecar Node uniquement s'il est activé.
- **D3 — Catalogue local :** les fichiers téléchargés par DowFlow pour la v1 ;
  la bibliothèque Stremio complète n'est pas indexée.

La Phase 2 a démarré sur cette base et le premier jalon est livré (voir la
section « État d'implémentation »).

---

## 1. Périmètre et principes

### Objectif

Un addon Stremio local unique, administrable depuis une page locale, qui :

- agrège des résultats torrent, DDL et streaming ;
- normalise, déduplique, filtre et classe les résultats ;
- conserve les mécanismes utiles des moteurs existants ;
- livre les flux par le mode le plus adapté ;
- expose un catalogue local des fichiers téléchargés par DowFlow ;
- reste utilisable quand un moteur est indisponible ;
- ne dépend ni de Docker, ni d'un service hébergé pour son propre
  fonctionnement.

### Principes non négociables

- **Aucune fonctionnalité existante n'est supprimée sans test de parité.**
- **Aucun moteur n'impose son format au Core.**
- **Aucun proxy ne devient un proxy ouvert.**
- **Aucun contournement de DRM, de restriction géographique ou de limite
  contractuelle d'un fournisseur n'est ajouté.**
- **Aucun secret dans une URL, un log ou le navigateur.**
- **Aucune source de contenu n'est livrée par défaut.** L'utilisateur configure
  les sources auxquelles il a légalement accès.
- **Pas de Docker.** Les moteurs doivent pouvoir tourner comme processus
  Windows ordinaires.
- **Le mode dégradé est un mode normal** : un moteur lent ou arrêté ne bloque
  pas les autres.

---

## 2. État actuel vérifié

### 2.1 DowFlow

- Licence : **Apache-2.0** (`LICENSE` à la racine).
- Backend : Python, Flask, SQLite (`dowflow.db`).
- Page Films : `templates/film.html`, iframe Stremio servie sur
  `127.0.0.1:8080`.
- Bibliothèque et profil Stremio partagés : `film-library.json`.
- Téléchargements : table `downloads` (`database.py`), avec `file_path`,
  `file_size_bytes`, `duration_ms`, `metadata_json`, `status`.

### 2.2 Stack Films actuelle

| Service | Port | Lancement | Licence |
|---|---:|---|---|
| Stremio Web (fork DowFlow) | 8080 | `film_web_server.py` ou webpack | dépôt Stremio |
| Streaming Server | 11470 | `stremio-service.exe --skip-updater` | Stremio |
| Comet | 8000 | `.venv` Python, `python -m comet.main` | **GPL-3.0** |

Comet est enregistré dans le profil Stremio sous :

- `transportUrl` : `http://127.0.0.1:8000/manifest.json`
- `id` : `stremio.comet.fast`
- version de manifest observée : `2.0.0`

Version locale auditée : **Comet v2.59.0**, commit `a3b75ec` (18/11/2026).
DowFlow démarre Comet, attend son manifest, et le remplace seulement s'il est
manifestement bloqué. Ce mécanisme de garde doit être conservé.

### 2.3 Lecture actuelle

- Le WebView charge Stremio Web ; le core Stremio reçoit
  `streamingServerUrl` et `dowflowApi` en paramètres.
- Les torrents (`infoHash`) sont lus par le **Streaming Server**, qui convertit
  en HLS. Le proxy HTTP de DowFlow relaie `/streaming-server`, `/hlsv2`,
  `/subtitles.vtt`, etc.
- Un flux HTTP direct peut être joué par le lecteur, mais Stremio Web est soumis
  au CORS ; les flux non directs doivent passer par un proxy local ou un
  MediaFlow configuré.
- **Distinction capitale :** un proxy HTTP ne remplace pas le moteur P2P de
  Stremio. Les torrents restent traités par le Streaming Server.

### 2.4 Catalogue local : état des lieux

Le plan initial ne le mentionne pas. DowFlow possède pourtant déjà les données
nécessaires :

- table `downloads` : 3 lignes au moment de l'audit, dont 2 succès avec fichier
  et 1 téléchargement en cours ;
- chemins et tailles réels, mais `metadata_json` vide et `duration_ms` nul sur
  les exemples présents ;
- l'addon « Local Files » de Stremio est installé **sans support de catalogue**,
  donc il n'affiche pas de rangée de contenu local.

Conséquence : le catalogue local doit fonctionner **sans métadonnées
obligatoires**, à partir du nom de fichier et des données de la table, puis
s'enrichir progressivement (TMDB/Cinemeta) sans bloquer l'affichage.

---

## 3. Audit des dépôts

### 3.1 Comet

**Dépôt :** https://github.com/g0ldyy/comet
**Version auditée :** v2.59.0, commit `a3b75ec`
**Licence :** GNU GPL-3.0
**Stack :** Python ≥ 3.13, FastAPI/aiohttp, SQLite ou PostgreSQL, uv.

Fonctions confirmées dans le dépôt local :

- scrapers : Torrentio, Prowlarr, Jackett, Torznab, Zilean, MediaFusion,
  Debridio, StremThru, AIOStreams, Comet, Jackettio, TorBox, Nyaa, BitMagnet,
  TorrentsDB, Peerflix, DMM, SeaDex ;
- classement intelligent via `torrent-parse-rank` (TPR) ;
- cache SQLite/PostgreSQL, cache HTTP, TTL par type ;
- scraper d'arrière-plan et file de priorités ;
- débrid : Real-Debrid, AllDebrid, Premiumize, TorBox, Debrid-Link, Debrider,
  EasyDebrid, OffCloud, PikPak ;
- proxy de flux débrid, gestion de bande passante, limites de connexions par IP,
  dashboard, métriques Prometheus ;
- CometNet (réseau P2P de métadonnées, expérimental) ;
- support Kodi, Torznab, ChillLink.

Points de vigilance :

- **Licence GPL-3.0** : incompatible avec une copie de code dans un projet
  Apache-2.0.
- **SQLite déconseillé par Comet lui-même** pour la production (verrous,
  concurrence). Pour un usage Windows personnel, il faut soit accepter ses
  limites, soit prévoir PostgreSQL local optionnel — mais le cahier des charges
  interdit de rendre PostgreSQL obligatoire.
- Le README revendique un proxy pour « bypass debrid restrictions ». Cette
  fonction est explicitement hors périmètre : le proxy DowFlow doit servir la
  compatibilité (CORS, HLS, multi-appareils autorisés), pas contourner les
  limites d'un fournisseur.
- CometNet est expérimental et implique des connexions réseau ; désactivé par défaut.
- Les scrapers sont nombreux et hétérogènes ; ils doivent être activables
  individuellement, sans activation automatique de tout le catalogue.

**Décision :** conserver Comet comme moteur séparé, non copié. L'adaptateur
DowFlow appelle ses routes Stremio et son API locale. Toute modification de
Comet reste dans un fork GPL distinct.

### 3.2 WAStream

**Dépôt :** https://gitlab.com/10ho/wastream
**Licence :** MIT
**Stack :** Python ≥ 3.11, port 7000, SQLite ou PostgreSQL, Docker recommandé
mais exécution source possible.

Fonctions confirmées par le README :

- agrégation DDL générique, sources configurables par variables d'environnement ;
- résolution via débrid : AllDebrid, TorBox, Premiumize, 1Fichier, NZBDav ;
- cache intelligent avec verrou distribué ;
- vérification de disponibilité avant lecture ;
- filtres qualité, langue, taille ;
- déduplication ;
- enrichissement TMDB/Kitsu ;
- dashboard admin, logs, état des sources, liens morts, pastebin scraper ;
- protection par mot de passe optionnelle.

Points de vigilance :

- Projet jeune (6 commits au moment de l'audit) ; il doit rester optionnel et
  isolé.
- Le README ne documente pas de proxy HLS local : la livraison dépend des URLs
  rendues par le service de débrid. À confirmer dans le code avant de déclarer
  un mode « proxy » pour WAStream.
- Les sources DDL et les comptes débrid sont des dépendances externes et
  personnelles ; aucune source ne doit être livrée avec DowFlow.
- La configuration par `.env` et par page web doit être importée dans le Source
  Manager, sans exposer les clés.

**Décision :** adaptateur optionnel, désactivé par défaut. Le Core ne dépend pas
de WAStream pour démarrer.

### 3.3 LooStream

**Dépôt :** https://github.com/Loo-stick/loostream
**Licence :** MIT
**Stack :** Node.js ≥ 20, port 7002, Docker recommandé mais exécution source
possible.

Fonctions confirmées par le README :

- agrégation de sources streaming ;
- trois modes : Direct, MediaFlow, Proxy Local ;
- le direct est prioritaire quand le client peut lire la source ;
- proxy HLS local avec réécriture des playlists ;
- whitelist de domaines et blocage des IP privées (anti-SSRF) ;
- rate limiting ;
- configuration des endpoints à chaud (`fs.watch`) ;
- dashboard admin et bot Telegram optionnel.

Point critique pour DowFlow :

- **Le mode Direct ne fonctionne pas dans Stremio Web** à cause du CORS ; le
  README recommande MediaFlow pour le web. DowFlow embarquera donc
  obligatoirement un **proxy local** ou un **MediaFlow** pour ces sources.
- `AUTO_WHITELIST=true` relâche l'allowlist ; à ne pas activer par défaut.
- Les domaines changent souvent ; la mise à jour doit être journalisée,
  réversible et validée, jamais automatique sans trace.
- Le projet inclut des sources de streaming dont l'usage relève de la
  responsabilité de l'utilisateur ; aucune source ne doit être préconfigurée.

**Décision :** reprendre les concepts de proxy HLS, whitelist et SSRF dans le
Delivery Engine ; intégrer LooStream comme moteur Node optionnel si nécessaire.
Le proxy local reste la voie par défaut pour Stremio Web.

### 3.4 AIOStreams

**Dépôt :** https://github.com/bmcode-dev/aiostreams
**Licence :** MIT
**Rôle :** référence fonctionnelle, pas moteur.

À retenir :

- fusion de plusieurs addons dans une seule réponse ;
- filtres par résolution, qualité, HDR/DV, audio, langues, regex, taille ;
- déduplication intelligente et priorité par service/addon ;
- tri multicritère ;
- formatage configurable et prévisualisation ;
- limite de résultats par résolution.

À écarter :

- le proxy destiné à contourner les restrictions d'IP simultanées ;
- la dépendance obligatoire à MediaFlow/StremThru ;
- l'import de code non nécessaire.

**Décision :** réimplémenter les concepts dans le Core, sans copier le projet.

---

## 4. Matrice des licences

| Projet | Licence | Copie dans DowFlow Apache-2.0 ? | Usage recommandé | Obligations |
|---|---|---|---|---|
| DowFlow | Apache-2.0 | — | Core, addon, UI | Conserver LICENSE/NOTICE |
| Comet | **GPL-3.0** | **Non** | Processus séparé, adaptateur HTTP | Source GPL si distribution/modification |
| WAStream | MIT | Oui, avec notice | Moteur/adaptateur optionnel | Copyright + licence MIT |
| LooStream | MIT | Oui, avec notice | Moteur/adaptateur optionnel | Copyright + licence MIT |
| AIOStreams | MIT | Oui, mais inutile | Référence de conception | Copyright + licence MIT si copie |
| Stremio Web (fork) | Voir son dépôt | Déjà distribué séparément | Client | Vérifier sa licence avant redistribution |

**Conclusion :** l'Option A (Comet séparé) est la seule qui permet de livrer
DowFlow Extension en Apache-2.0 tout en conservant Comet. Un fork GPL complet
est techniquement possible, mais il change la licence du produit et doit être
un choix explicite, pas un effet de bord.

---

## 5. Matrice de préservation des fonctions

| Fonction | Décision | Où | Remarque |
|---|---|---|---|
| Comet scrapers | Conserver | Comet | Activation individuelle via config Comet |
| Comet ranking TPR | Conserver | Comet | Le Core peut surclasser ensuite sans le remplacer |
| Comet cache | Conserver | Comet | Ne pas dupliquer le cache moteur |
| Comet débrid | Conserver | Comet | Clés fournies par l'utilisateur |
| Comet bandwidth/limites IP | Conserver | Comet | Monitoring exposé dans DowFlow Config |
| Comet proxy débrid | Conserver, auditer | Comet + Delivery | Compatibilité uniquement, pas de contournement |
| Comet background scraper | Conserver, optionnel | Comet | Désactivé par défaut |
| CometNet | Optionnel | Comet | Expérimental, désactivé par défaut |
| WAStream DDL | Conserver | WAStream | Optionnel, sources utilisateur |
| WAStream connecteurs | Conserver | WAStream | Source Manager |
| WAStream cache/dédup | Conserver | WAStream | Dédup globale aussi dans le Core |
| WAStream admin | Ne pas intégrer | DowFlow Config | Exposer seulement l'état |
| LooStream sources | Conserver | LooStream | Optionnel, aucune source livrée |
| LooStream Direct | Conserver | LooStream | Natif seulement ; Web → proxy |
| LooStream proxy HLS | Conserver/porter | Delivery | Whitelist, SSRF, réécriture |
| LooStream MediaFlow | Conserver | Delivery | Optionnel, désactivé par défaut |
| LooStream whitelist/SSRF | Conserver | Delivery | Tests obligatoires |
| LooStream config à chaud | Conserver | Source Manager | Journalisation et rollback |
| AIOStreams agrégation | S'inspirer | Core | Réimplémentation native |
| AIOStreams filtres/format | S'inspirer | Core | Réimplémentation native |
| AIOStreams dédup | S'inspirer | Core | Clé normalisée + priorité |
| AIOStreams proxy bypass IP | **Écarter** | — | Hors périmètre |
| Catalogue local | **Ajouter** | Core + Delivery | Nouveau, indépendant des moteurs |

---

## 6. Architecture cible

### 6.1 Vue d'ensemble

```text
                         Stremio Web / Desktop
                                  │
                     manifest.json + ressources
                                  │
                    ┌─────────────▼─────────────┐
                    │     DowFlow Extension    │
                    │      (Apache-2.0)        │
                    │                          │
                    │  Addon API               │
                    │  ├─ /manifest.json       │
                    │  ├─ /catalog/...         │
                    │  ├─ /meta/...            │
                    │  ├─ /stream/...          │
                    │  └─ /subtitles/...       │
                    │                          │
                    │  DowFlow Core            │
                    │  ├─ Orchestrator         │
                    │  ├─ Request Manager      │
                    │  ├─ Normalization        │
                    │  ├─ Deduplication        │
                    │  ├─ Ranking              │
                    │  ├─ Filtering            │
                    │  ├─ Cache                │
                    │  ├─ Health               │
                    │  └─ Source Manager       │
                    │                          │
                    │  Local Catalog           │
                    │  ├─ Downloads reader     │
                    │  ├─ Filename parser      │
                    │  └─ Local file server    │
                    │                          │
                    │  Delivery Engine         │
                    │  ├─ Direct               │
                    │  ├─ HTTP proxy           │
                    │  ├─ HLS proxy            │
                    │  ├─ MediaFlow adapter    │
                    │  └─ Security/tokens      │
                    └───────┬─────────┬────────┘
                            │         │
             ┌──────────────▼──┐  ┌───▼────────────────┐
             │ Comet (GPL)     │  │ WAStream / LooStream│
             │ processus séparé│  │ optionnels          │
             │ 127.0.0.1:8000  │  │ 7000 / 7002         │
             └─────────────────┘  └─────────────────────┘
                            │
                  Streaming Server 11470
                  (torrents → HLS)
```

### 6.2 Responsabilités du Core

Le Core ne contient **aucun scraper** et **aucun fournisseur**. Il :

1. reçoit une requête Stremio (`catalog`, `meta`, `stream`, `subtitles`) ;
2. normalise le type, l'identifiant, la saison, l'épisode et la langue ;
3. interroge en parallèle les moteurs activés, avec timeout et annulation ;
4. convertit chaque réponse dans un **format interne** ;
5. déduplique, filtre, classe ;
6. sélectionne le mode de livraison ;
7. construit la réponse Stremio ;
8. enregistre les métriques et les erreurs.

### 6.3 Contrat de résultat interne

Champs minimaux :

```text
id, title, source, engine, resolution, codec, hdr, audio, languages,
subtitles, size, delivery_type, url, info_hash, quality, fetched_at,
seeders, provider, cached, warnings
```

Règles :

- une donnée inconnue reste `null` ; elle n'est jamais inventée ;
- un résultat sans URL lisible ni hash autorisé est écarté ;
- le nom affiché ne promet pas une qualité non vérifiée ;
- les secrets ne traversent jamais ce contrat.

### 6.4 Isolation et pannes

- Chaque moteur est un processus séparé avec un port local.
- Timeout par moteur, timeout global, retry borné, circuit breaker.
- Un moteur arrêté renvoie un état `unavailable`, pas une erreur fatale.
- Les résultats partiels sont préférés à une requête vide.
- Le Core démarre même si tous les moteurs sont arrêtés (catalogue local
  disponible).

### 6.5 Delivery Engine

Modes :

1. **Direct** : le client peut lire la source ; aucune bande passante locale.
2. **Proxy HTTP local** : relais par chunks, Range, backpressure, annulation,
   connexions persistantes, limites.
3. **Proxy HLS local** : master/variantes/segments, réécriture des URLs
   relatives, pistes audio, sous-titres, clés autorisées, erreurs de segment.
4. **MediaFlow** : adaptateur optionnel, détection, test, identifiants,
   désactivation sans casser les autres modes.

Règles :

- pas de téléchargement intégral en mémoire ;
- pas de proxy ouvert ;
- allowlist de domaines, blocage des IP privées pour les destinations non
  autorisées, validation des redirections, jetons signés et expirants ;
- TLS vérifié ;
- limites de connexions, de buffers, de bande passante ;
- métriques par flux ;
- **les torrents restent au Streaming Server**, pas au proxy HTTP.

---

## 7. Catalogue local — spécification

### 7.1 Objectif

Afficher dans Stremio les fichiers que DowFlow a réellement téléchargés, avec
lecture directe, sans passer par un moteur de recherche ni par Internet.

### 7.2 Source de vérité

Table `downloads` de `dowflow.db` :

- `status = 'success'` ;
- `file_path` non vide ;
- fichier existant au moment de la requête ;
- `download_type` vidéo (les audio peuvent être exposés plus tard) ;
- `metadata_json` facultatif ;
- `duration_ms`, `file_size_bytes` facultatifs.

Ne pas modifier le schéma en Phase 2. Le catalogue est une **vue en lecture**
sur les données existantes.

### 7.3 Identifiants et types

- ID stable : `dowflow:local:<download_id>`.
- Type : `movie` par défaut ; `series` si `metadata_json` contient
  saison/épisode ou si le nom de fichier le permet.
- Un fichier dont le chemin a disparu est exclu et journalisé.
- Les doublons de chemin sont fusionnés.

### 7.4 Parsing des noms de fichiers

Ordre de priorité :

1. `metadata_json` (titre, année, saison, épisode, affiche) ;
2. nom de fichier nettoyé (résolution, année, `S01E02`, `1080p`, etc.) ;
3. nom brut sans extension.

Le parsing ne doit jamais inventer une année ou un épisode. En cas de doute, le
titre brut est conservé.

### 7.5 Endpoints Stremio

```text
GET /manifest.json
GET /catalog/movie/dowflow-local-movies.json
GET /catalog/series/dowflow-local-series.json
GET /meta/movie/dowflow:local:<id>.json
GET /meta/series/dowflow:local:<id>.json
GET /stream/movie/dowflow:local:<id>.json
GET /stream/series/dowflow:local:<id>.json
```

Le manifest ne déclare que les ressources réellement servies.

### 7.6 Lecture des fichiers

- Serveur local lié à `127.0.0.1` uniquement.
- `HEAD`, `GET`, `Range`, `206`, `Content-Length`, `Content-Range`.
- MIME déduit de l'extension ; fallback `application/octet-stream`.
- Protection contre la traversée de chemin : le fichier résolu doit rester sous
  les racines autorisées (dossier de téléchargement, dossiers choisis).
- Refus des liens symboliques et des fichiers hors racine.
- Jeton signé, court, propre à un identifiant ; pas de chemin brut dans l'URL.
- CORS limité à l'origine Stremio locale.
- Aucun secret dans l'URL.

### 7.7 Interface

- Une rangée **« Téléchargements DowFlow »** sur le Board.
- Une page de réglages : activer/désactiver, choisir les racines, masquer les
  fichiers manquants, rafraîchir.
- État vide explicite : « Aucun fichier téléchargé ».
- Les fichiers sont triés par date de téléchargement décroissante.

### 7.8 Tests

- base vide ;
- un fichier, plusieurs fichiers ;
- fichier manquant ;
- caractères Unicode et espaces ;
- Range au milieu et en fin de fichier ;
- HEAD ;
- jeton expiré ;
- tentative de traversée de chemin ;
- fichier non vidéo ;
- série avec épisode ;
- redémarrage de DowFlow.

### 7.9 Ce que le catalogue local n'est pas

- Ce n'est pas un index de toute la bibliothèque Stremio.
- Ce n'est pas un scraper.
- Ce n'est pas un serveur exposé au LAN par défaut.
- Ce n'est pas une fonction qui dépend de Comet.

---

## 8. Configuration et API

### 8.1 Page locale

URL cible : `http://127.0.0.1:<port>/dowflow`.

Langue : français par défaut, anglais disponible. Les identifiants techniques
(manifest, IDs, routes) restent en anglais.

Mode simple :

- état, version, moteurs, proxy, cache ;
- catalogue local ;
- qualité et langue ;
- installation dans Stremio.

Mode expert :

- moteurs et priorités ;
- sources et endpoints ;
- proxy et sécurité ;
- performance et mémoire ;
- diagnostics et export.

### 8.2 Persistance

SQLite, dans le dossier de données DowFlow. Aucune donnée sensible dans le
navigateur. Les mots de passe et clés sont chiffrés ou délégués au stockage
système ; jamais réaffichés en clair.

### 8.3 Routes administratives

```text
/dowflow
/dowflow/settings
/dowflow/engines
/dowflow/sources
/dowflow/proxy
/dowflow/performance
/dowflow/diagnostics
/dowflow/install
```

Protection locale : jeton d'administration, sessions courtes, vérification
d'origine, rate limiting. Pas d'administration exposée sur `0.0.0.0` par défaut.

---

## 9. Sécurité, légal et vie privée

- Aucun proxy ouvert : allowlist, validation de destination, ports autorisés,
  refus des IP privées non explicitement autorisées, redirections contrôlées.
- Jetons signés et expirants pour les URLs de livraison.
- Pas de secrets dans les URLs de manifest ni dans les logs.
- Pas de contournement de DRM, de restrictions géographiques ou de limites
  contractuelles.
- Les sources de contenu ne sont pas fournies ; l'utilisateur est responsable
  de leur légalité et des conditions d'utilisation.
- Les moteurs qui scrapent des sites peuvent cesser de fonctionner ou être
  bloqués ; le Core doit le montrer clairement.
- Les journaux sont locaux, rotatifs et expurgés.
- Télémétrie : aucune par défaut ; export manuel uniquement.

---

## 10. Plan de livraison

### Phase 1 — Audit (terminée)

Livrable : ce document. Aucun code remplacé.

### Phase 2 — Socle + catalogue local (premier jalon livré)

- contrats internes et manifest Stremio ;
- serveur addon local (port dédié) ;
- catalogue local v1 à partir de `downloads` ;
- serveur de fichiers avec Range et sécurité ;
- page de réglages minimale ;
- tests unitaires et test d'installation dans Stremio Web.

**Critère de sortie :** un fichier téléchargé apparaît dans Stremio, se lit via
Range, et le catalogue reste disponible avec Comet arrêté.

### Phase 3 — Delivery Engine (prochaine)

- proxy HTTP local ;
- proxy HLS local ;
- allowlist/SSRF/jetons ;
- tests de coupure, Range, mémoire, concurrence ;
- diagnostics.

**Critère de sortie :** un flux HLS de test passe par le proxy, sans buffering
intégral, et une destination non autorisée est refusée.

### Phase 4 — Adaptateur Comet (livré en avance)

- client HTTP local vers Comet ;
- normalisation des streams ;
- activation/désactivation, timeout, santé ;
- conservation du démarrage/arrêt actuel ;
- tests avec Comet réel.

**Critère de sortie :** les résultats Comet apparaissent dans DowFlow Extension
sans régression de lecture.

### Phase 5 — Core résultats

- déduplication ;
- classement multicritère ;
- filtres ;
- cache commun ;
- profils équilibré/qualité/français/rapidité/personnalisé.

**Critère de sortie :** mêmes résultats qu'aujourd'hui, sans doublon, avec un
classement explicable.

### Phase 6 — Configuration (partielle : page `/dowflow` en lecture seule)

- mode simple/expert ;
- moteurs, sources, proxy, qualité, performance ;
- export/import ;
- tests d'interface.

### Phase 7 — WAStream

- adaptateur optionnel ;
- import des sources configurées ;
- désactivation propre ;
- tests de panne.

### Phase 8 — LooStream / MediaFlow

- adaptateur Node optionnel ;
- proxy HLS ;
- MediaFlow optionnel ;
- whitelist ;
- tests Stremio Web.

### Phase 9 — Fiabilité et monitoring

- circuit breakers, backoff, redémarrages contrôlés ;
- métriques P50/P95/P99, erreurs, cache, mémoire, bande passante ;
- mode dégradé.

### Phase 10 — Windows

- scripts BAT start/stop/update/backup ;
- dossier de données ;
- mise à jour sans casser la config ;
- documentation.

### Phase 11 — Audit final

- sécurité ;
- performance ;
- licences ;
- tests de non-régression ;
- rapport honnête.

---

## 11. Tests obligatoires

### Moteurs

- actif, désactivé, indisponible, timeout, réponse malformée, doublons ;
- démarrage/arrêt/redémarrage ;
- un moteur en panne ne bloque pas les autres.

### Delivery

- HTTP/HTTPS, redirections, Range, HEAD, interruption, reprise ;
- HLS master/variantes/segments/audio/sous-titres ;
- mémoire bornée, concurrence, annulation ;
- refus des destinations non autorisées et des redirections privées ;
- expiration des jetons.

### Stremio

- manifest valide ;
- installation/désinstallation ;
- catalogue film/série, méta, stream, sous-titres ;
- réponse vide, résultats multiples ;
- persistance de configuration ;
- comportement avec Comet arrêté.

### Windows

- premier lancement, redémarrage, arrêt, mise à jour, restauration ;
- plusieurs instances ;
- absence de Docker ;
- chemins avec espaces et Unicode.

### Catalogue local

- voir section 7.8.

---

## 12. Décisions

| ID | Décision | Statut | Impact |
|---|---|---|---|
| D1 | Comet local séparé (A) ou fork GPL complet (B) | **Tranché : A** — ton Comet local reste tel quel | Licence, maintenance |
| D2 | Core Python/FastAPI ou Node/TS/Fastify | **Tranché : Python/FastAPI** | Réutilisation, dépendances |
| D3 | Catalogue local : téléchargements ou bibliothèque entière | **Tranché : téléchargements v1** | Périmètre, métadonnées |
| D4 | Proxy Comet : compatibilité seule ou fonctions actuelles | Recommandé : compatibilité seule | Conformité |
| D5 | MediaFlow | Recommandé : optionnel, désactivé | Complexité |
| D6 | Tauri 2 | Recommandé : après la v1 web | Packaging |

---

## 13. Rapport honnête — Phase 1 et premier jalon

### Réellement intégré

- `dowflow_extension/` : addon FastAPI, manifest, catalogue local, meta, stream,
  santé et page de statut ;
- catalogue local alimenté par `downloads`, avec 2 fichiers réels au moment du
test (dont un fichier sans métadonnées) ;
- serveur de fichiers local avec jetons signés, `HEAD`, `Range`/206, CORS et
  contrôle des racines autorisées ;
- adaptateur Comet HTTP local, déduplication et limite de flux ;
- démarrage et arrêt de l'extension via `film_service` ;
- remplacement de l'entrée Comet dans le profil Stremio ;
- mise à jour de la dépendance du fork Stremio et migration des anciens profils.

### Adapté

- Comet reste un processus séparé, non copié, appelé par HTTP ;
- le fork Stremio protège et réinstalle DowFlow Extension à la place de Comet ;
- le catalogue local traite les métadonnées absentes par le nom de fichier.

### Simulé

- Rien. Aucun moteur factice n'est présenté comme terminé.

### Indisponible à ce stade

- proxy HTTP/HLS générique et MediaFlow ;
- adaptateurs WAStream et LooStream ;
- classement multicritère, filtres avancés et cache commun du Core ;
- page de configuration simple/expert avec écriture des réglages ;
- monitoring P50/P95/P99 et bande passante ;
- scripts BAT, Tauri et packaging Windows.

### Vérifications effectuées

- `pytest test/test_dowflow_extension.py test/test_film_service.py` : 21 tests
  réussis ;
- manifest, catalogue et `meta` réels via HTTP ;
- 2 fichiers locaux listés ;
- `Range: bytes=0-99` → HTTP 206, 100 octets, `Content-Range` correct ;
- CORS `*` sur manifest, catalogue et fichier local ;
- 16 flux Comet réels pour `tt1254207` via l'adaptateur ;
- build webpack de production réussi (2 avertissements de taille préexistants) ;
- page Addons de Stremio : DowFlow Extension visible, Comet absent ;
- Board Stremio : rangée « Téléchargements DowFlow » visible ;
- démarrage automatique testé après arrêt manuel du service.

### Tests non exécutés

- lecture complète d'un fichier local dans le lecteur Stremio (le contrat HTTP
  Range a été testé, pas le décodeur) ;
- lecture d'un flux Comet via le Streaming Server après la migration ;
- charge, concurrence, coupure réseau et mémoire ;
- WAStream, LooStream, proxy HLS et MediaFlow ;
- redémarrage Windows complet et packaging.

---

## 14. Annexes

### A. Arborescence proposée

```text
apps/
  addon/          # API Stremio (manifest, catalog, meta, stream)
  web/            # configuration locale
core/
  orchestrator/
  request_manager/
  normalization/
  deduplication/
  ranking/
  filtering/
  cache/
  health/
  source_manager/
  local_catalog/
delivery/
  manager/
  direct/
  http_proxy/
  hls_proxy/
  mediaflow/
  security/
engines/
  comet_adapter/
  wastream_adapter/
  loostream_adapter/
integrations/
  stremio/
  torznab/
tests/
scripts/
docs/
```

### B. Manifest minimal du catalogue local

```json
{
  "id": "org.dowflow.extension",
  "version": "1.0.0",
  "name": "DowFlow Extension",
  "description": "Local catalog and unified streaming",
  "resources": ["catalog", "meta", "stream"],
  "types": ["movie", "series"],
  "catalogs": [
    { "type": "movie", "id": "dowflow-local-movies", "name": "DowFlow Downloads" },
    { "type": "series", "id": "dowflow-local-series", "name": "DowFlow Downloads" }
  ],
  "idPrefixes": ["tt", "dowflow:local:"]
}
```

### C. Exemple de flux local

```json
{
  "name": "DowFlow · Local",
  "description": "1080p · 269 MB",
  "url": "http://127.0.0.1:PORT/local/<signed-token>/3",
  "behaviorHints": {
    "notWebReady": false,
    "bingeGroup": "dowflow-local"
  }
}
```

### D. Règles de nommage

- `dowflow-local-movies` / `dowflow-local-series` ;
- IDs : `dowflow:local:<download_id>` ;
- jamais de chemin absolu dans un ID ou une URL publique ;
- jamais de clé API dans un manifest.

---

## 15. Conclusion

DowFlow Extension est réalisable, mais pas comme une fusion de trois bases de
code. La voie la plus sûre est un **addon local Apache-2.0**, un **Core
indépendant**, des **moteurs séparés** (Comet GPL conservé, WAStream et
LooStream optionnels), un **Delivery Engine** sécurisé et un **catalogue local**
de première classe.

Le premier jalon est livré : l'addon, le catalogue local et l'adaptateur Comet
fonctionnent, et Stremio n'affiche plus qu'une seule entrée DowFlow Extension.
Le **Delivery Engine v1** est également livré : Direct, proxy HTTP avec Range,
proxy HLS avec réécriture, jetons signés, allowlist, anti-SSRF, redirections
revalidées, limites et métriques. La suite immédiate est la validation réelle
des moteurs optionnels WAStream/LooStream, l'adaptateur MediaFlow contre une
instance locale, puis les préférences qualité/langues/cache et le
classement/filtrage du Core.
