# MediaFusion + DMM — audit d’extraction et plan M5

> Date : 2 décembre 2026. Audit **lecture seule** : aucun code runtime, aucune
> base, aucune donnée utilisateur et aucun service 8765 n’a été modifié.
> Dépôt DowFlow audité : `c601a3d`, arbre Git propre.
> Sources amont examinées aux SHA verrouillés :
> MediaFusion `f01aba8bfbfe0c31ead9463e05f0a361ddc651fc` (6.2.0),
> DMM `8175e547adbc79b1915bbc26120213640ac78346` (4.0.1).

## 1. Conclusion exécutive

MediaFusion n’est pas un ensemble de modules Python importables : c’est un
serveur Rust Axum avec un worker, SQLx/PostgreSQL, Redis, 45 paires de
migrations et des modules couplés à `AppState`. Une extraction « fichier par
fichier » dans le serveur Python produirait une copie non maintenable.

La voie recommandée est un **worker Rust local optionnel**, sans PostgreSQL,
sans Redis et sans port réseau, qui réutilise les modules de scraping et de
parsing de MediaFusion derrière une entrée JSON. Le serveur central 8765 reste
le seul processus public et le seul orchestrateur de recherche. Si le worker
Rust ne peut pas être découplé proprement, la solution de repli est un portage
Python ciblé des connecteurs les plus simples (Torrentio, Zilean, Torznab).

DMM ne doit pas être « fusionné » non plus : le Source Manager actuel reprend
déjà les magnets, `.torrent`, la déduplication, les collections et trois
providers. La suite utile est ciblée : recherche, listes de fichiers réelles,
cache Debrid, suppression/redémarrage, rafraîchissement de tokens.

## 2. État local réel

| Élément | Constat |
|---|---|
| Serveur central 8765 | Intégré et testé en P2.1 ; **ne pas refaire**. |
| MediaFusion local | Uniquement l’image Docker 6.2.0 et le Compose. Pas de source Rust dans DowFlow. |
| Runtime MediaFusion | Jamais démarré : Docker, PostgreSQL et Redis absents ; 8010 refusé. |
| `MediaFusionEngine` | Adaptateur HTTP Stremio générique, désactivé par défaut, testé sur stub uniquement. |
| `UnifiedSearch` | Recherche parallèle, timeouts par moteur, premier résultat, déduplication, classement, cache et fiabilité déjà présents. |
| Moteurs actuels | Comet, WAStream, LooStream, Keyless, MediaFusion. Tous parlent Stremio via HTTP. |
| Keyless | Agrégateur local existant : torrents-api, Prowlarr, Bitmagnet optionnel, API Stremio sur 7010. |
| Source Manager | SQLite séparé, 3 providers, magnets, `.torrent` (hash/nom/trackers), déduplication, fichiers après résolution, collections simples. |
| Bibliothèque | `film-library.json` contient `library_recent` et `profile` ; le fork Stremio garde aussi son état local. |
| Lecteur | Stremio Web + un seul Streaming Server 11470 ; ne pas ajouter de second serveur. |
| `start.bat` | Lance encore Flask 5001 par défaut ; le mode central 8765 est opt-in. C’est un écart de compatibilité à traiter en phase 4, sans refaire P2.1. |

### 2.1 Écarts dans les documents antérieurs

- `MEDIAFUSION_AUDIT.md` annonce 160 729 lignes Rust. Le checkout complet de
  `backend/src` au SHA verrouillé contient **330 fichiers `.rs` et 46 477
  lignes**. Le chiffre antérieur n’est pas reproductible ; il ne doit pas servir
  de base à une estimation.
- Le même document parle de 45 migrations ; il s’agit de **45 paires**, soit
  90 fichiers `.up.sql`/`.down.sql`.
- `MEDIAFUSION_INTEGRATION.md` présente le sidecar comme l’architecture cible.
  La nouvelle décision la remplace : le sidecar complet devient une option de
  comparaison, pas la cible de `start.bat`.

## 3. Audit MediaFusion

### 3.1 Dépendances structurantes

- Rust edition 2024, Axum 0.8, Tokio, SQLx PostgreSQL, Fred/Redis, Reqwest.
- `mainline` pour la découverte DHT et `demagnetize.rs` pour BEP-9/BEP-10.
- `scraper`, `quick-xml`, `regex`, `serde`, `governor`, `backon`.
- 23 indexeurs publics déclarés dans `public_indexer_registry.rs`.
- Aucun module Python dans le serveur actuel ; les anciens scrapers Python ne
  sont plus la source de vérité.
- Les scrapers individuels n’utilisent ni SQLx ni Redis, **sauf** le cache, les
  verrous et la santé des sources dans `orchestrator.rs` et `source_health.rs`.

### 3.2 Tableau fonctionnel

| Fonctionnalité | Code original | Dépendances | Extraction possible | Adaptations |
|---|---|---|---|---|
| Orchestration multi-scrapers | `scrapers/orchestrator.rs` (1 123 l.) | Rust, Tokio `JoinSet`, Redis (verrous, TTL, cache, santé), modèles `UserData` | **Partielle** : logique de course et timeouts réutilisable | Séparer la recherche pure de `AppState`, Redis et la persistance SQLx ; remplacer les verrous par `asyncio`/mutex locaux |
| Prowlarr | `scrapers/prowlarr.rs` (781 l.) | Reqwest, parser, métadonnées torrent | **Bonne** dans un worker Rust | Config locale, pas de Redis ; conserver les indexeurs et le health check |
| Jackett | `scrapers/jackett.rs` (584 l.) | Reqwest, QuickXML, parser | **Bonne** | Même adaptation que Prowlarr |
| Torznab | `scrapers/torznab.rs` (363 l.) | Reqwest, `TorrentType`, `KeywordFilterCache` | **Bonne** | Fournir des shims légers pour les types et filtres |
| Indexeurs publics | `public_indexers.rs` (1 039 l.) + registre (746 l., 23 sites) | Reqwest, `scraper`, TRAWL optionnel, Redis pour la santé | **Bonne mais fragile** | Supprimer le health gate Redis ou le remplacer par un cache SQLite ; garder TRAWL optionnel |
| Torrentio | `scrapers/torrentio.rs` (183 l.) | Reqwest, parser | **Excellente** | Quasi autonome ; parsing de réponse à isoler |
| Recherche parallèle | `orchestrator.rs` + `JoinSet` | Tokio, Redis, SQLx | **Conceptuelle** | Réutiliser la politique de deadlines et de collecte partielle dans `UnifiedSearch` |
| Zilean | `scrapers/zilean.rs` (254 l.) | Reqwest | **Excellente** | POST `/dmm/search`, GET `/dmm/filtered`, timeout 10 s |
| DMM Hashlist | `jobs/handlers/dmm_hashlist.rs` (1 045 l.) | GitHub API, LZString, PostgreSQL, Redis | **Algorithmique seulement** | Extraire le parseur de hashlist et l’indexer dans SQLite ; pas de job distribué |
| Filtres qualité | `parser/filter.rs` (368 l.) | `UserData`, `TorrentType`, regex | **Bonne** | Réutiliser les règles ; les brancher sur le modèle DowFlow |
| Classement | `parser/sort.rs` (190 l.) | `UserData`, `SortingOption` | **Bonne** | Comparer avec `core/ranking.py`, sans dupliquer les deux systèmes |
| Disponibilité Debrid | `providers/torrents/cache.rs` (271 l.), `cache_federation.rs` | Redis, APIs providers | **Partielle** | Cache local SQLite/TTL ; pas de fédération obligatoire |
| Providers Debrid | `providers/torrents/*` (RD 1 249, AD 828, TB 767, Premiumize 926 l.) | Reqwest, modèles provider, certains tokens OAuth | **Bonne** | Réutiliser les flux vérifiés ; isoler derrière l’interface `DebridProvider` DowFlow |
| IPTV / Xtream | `routes/content/iptv_import.rs` (857 l.), `iptv_sources.rs` (435 l.), `m3u_import.rs` (1 144 l.), `xtream_import.rs` (617 l.) | PostgreSQL, credentials chiffrés, jobs, SQLx | **Faible** | Réécriture locale SQLite ; module facultatif, pas dans le premier lot |
| Sports / événements | `parser/sports_parser.rs` (2 039 l.), `jobs/handlers/spiders/sport_video.rs` | Regex pur pour le parseur ; PG/Redis/TRAWL pour les événements | **Parseur : bonne ; flux : faible** | Porter le parseur ; garder les événements IPTV/acestream en module séparé |
| Acestream | `routes/content/acestream_import.rs` (519 l.), `jobs/handlers/acestream_bg.rs` | PostgreSQL, SQLx, lecture acestream | **Faible** | Optionnel ; ACE Stream externe si activé |
| Métadonnées techniques | `scrapers/torrent_metadata.rs` (362 l.), `demagnetize.rs`, `providers/file_selection.rs` | Rust, `mainline`, DHT, Reqwest | **Excellente pour un worker** | Résolution DHT/BEP-9 et sélection de fichier sans base |
| Cache | `cache/mod.rs`, `cache/stream_cache.rs` | Redis/Fred | **Remplaçable** | Cache TTL en mémoire + SQLite pour les données persistantes ; pas de pub/sub nécessaire |
| Workers / tâches | `jobs/` (scheduler, runner, handlers) | PostgreSQL, Redis | **Faible comme infra** | Remplacer par tâches `asyncio` du serveur central, état dans SQLite |
| Erreurs et timeouts | `scrapers/fetcher.rs` (254 l.), `backon`, Reqwest | Rust HTTP | **Excellente** | Conserver les timeouts par source et le mode dégradé |
| Métadonnées externes | `scrapers/metadata/*` | SQLx, TMDB/TVDB/Trakt/IMDb | **Non prioritaire** | DowFlow a déjà ses métadonnées ; éviter un second fournisseur |
| Contrat Stremio | `routes/stream.rs`, `routes/manifest.rs` | Axum, modèles | **Déjà couvert** | Garder `StremioEngine` de DowFlow |

### 3.3 Ce qui ne doit pas être repris tel quel

- Le schéma PostgreSQL MediaFusion : 45 paires de migrations, des dizaines de
  tables, des types et transactions propres à SQLx. SQLite ne le remplace pas
  sans une étude dédiée.
- Redis : verrous distribués, cache, files et santé. DowFlow est mono-processus ;
  des verrous locaux et un cache TTL suffisent pour les modules extraits.
- Les jobs dépendant de la base : scheduler, backfills, imports IPTV, Telegram,
  RSS et contributions. Aucun n’est nécessaire au premier lot.
- Les routes admin, l’authentification multi-utilisateur, le bot et le frontend
  React.

## 4. Audit DMM / Source Manager

| Fonction DMM | État DowFlow | Détail |
|---|---|---|
| Import magnets | **Intégré** | Regex magnet, BTIH hex/base32, conservation `dn`/`tr`, déduplication. |
| Import `.torrent` | **Partiel** | Le fichier est parsé, le hash v1 est exact, mais seuls nom/trackers sont conservés ; les fichiers ne sont pas listés avant résolution. |
| Calcul infohash | **Intégré** | SHA-1 sur les octets exacts du dictionnaire `info`. |
| Déduplication | **Intégré** | `sources.infohash UNIQUE`, fichiers `(source_id, file_index)`. |
| Recherche de torrents | **Absent** | Le Source Manager ne cherche que dans ses imports locaux ; aucun accès à un index global. |
| Recherche nom/hash/chemin | **Partiel** | API locale `q` sur nom, hash et chemins de fichiers ; pas d’UI de recherche textuelle, pas de recherche provider. |
| Collections | **Partiel** | Création, ajout, retrait, suppression ; pas de renommage, description éditable ni déplacement. |
| Gestion des fichiers | **Partiel** | Fichiers vidéo/non-vidéo seulement après résolution Debrid ; pas de liste issue du `.torrent` ni de sélection manuelle. |
| Liens Debrid | **Intégré** | Trois providers, liens temporaires stockés, pas de token dans l’API. |
| Comptes/authentification | **Partiel** | Tokens statiques dans la configuration ; aucune validation de compte, OAuth, PIN ou multi-compte. |
| Rafraîchissement des tokens | **Absent** | Real-Debrid, Premiumize et TorBox ont des flux OAuth/refresh dans DMM, non repris. |
| Gestion torrents provider | **Absent** | Pas de liste, suppression, redémarrage ni contrôle de torrent côté provider. |
| Disponibilité Debrid | **Absent** | Aucun `checkcached` avant résolution. |
| Synchronisation | **Absent** | Pas de synchronisation DMM/Cast ni de reprise multi-appareils. |
| Historique | **Absent** | Pas d’historique des résolutions ou des lectures Debrid. |
| Hash lists | **Absent** | Aucun import DMM Hashlist, aucune recherche dans un index de hashes. |
| Erreurs et limites | **Partiel** | 401/403/429, `Retry-After`, timeout ; pas de budgets par endpoint ni de reprise complète. |
| Providers | **Partiel** | Real-Debrid, AllDebrid, TorBox. Premiumize, Offcloud, Debrid-Link, Put.io, Easynews absents. |
| Addons Cast / UI Next.js | **Absent / rejeté** | Non repris ; l’UI DowFlow `/sources` reste la surface locale. |

### 4.1 Providers

| Provider | DMM | DowFlow | Contrat / limite connue | Statut réel |
|---|---|---|---|---|
| Real-Debrid | oui | oui | addMagnet, selectFiles, info, unrestrict ; 429 et device OAuth dans DMM | Simulé seulement |
| AllDebrid | oui | oui | v4.1 upload/status/flatten/unlock ; PIN et suppression dans DMM | Simulé seulement |
| TorBox | oui | oui | multipart, mylist, requestdl, refresh token, contrôle torrent | Simulé seulement |
| Premiumize | oui | non | cache/check, transfer, OAuth, upload | Non intégré |
| Offcloud | oui | non | API distincte | Non intégré |
| Debrid-Link | oui | non | OAuth et transferts | Non intégré |
| Put.io | oui | non | OAuth OOB, liens | Non intégré |
| Easynews / Usenet | oui | non | usenet, NZB | Hors périmètre initial |

Aucun provider n’est validé en conditions réelles : aucun compte n’est
disponible sur la machine. Les tests existants sont des tests de contrat avec
réponses simulées, pas des appels API réels.

## 5. Décisions d’architecture proposées

### 5.1 Un seul point d’entrée, aucun nouveau port

```text
127.0.0.1:8765  (serveur central existant, seul port public)
        │
        ├── UnifiedSearch (existant, seul orchestrateur)
        │      ├── StremioEngine : Comet / WAStream / LooStream / MediaFusion
        │      ├── KeylessEngine (existant)
        │      └── LocalSourceEngine (nouveau, adaptateur)
        │                │
        │                └── SourceBroker (in-process)
        │                       ├── connecteurs natifs Python
        │                       └── worker Rust optionnel, stdio, sans listener
        │
        ├── Source Manager SQLite (existant, schéma additif)
        ├── bibliothèque `film-library.json` (inchangée)
        └── Stremio Web + Streaming Server unique (inchangés)
```

- Aucun nouveau port public ou loopback.
- Le worker Rust, s’il est retenu, est lancé à la demande et communique par
  `stdin`/`stdout` en JSON lines. Il n’écoute sur aucun socket et s’arrête après
  inactivité.
- `UnifiedSearch` reste le seul moteur de course, de déduplication et de
  classement. Les modules extraits ne créent pas un second système de recherche.
- Les modules IPTV/sports sont chargés uniquement si activés.

### 5.2 PostgreSQL

**Ne pas porter le schéma MediaFusion vers SQLite.** Les migrations, types,
requêtes et transactions sont trop nombreux. Pour les fonctions extraites :

- les résultats de scraping sont éphémères et normalisés en mémoire ;
- les imports DMM Hashlist vont dans une table SQLite additive dédiée ;
- les états de tâches, caches persistants et files locales vont dans SQLite ;
- MediaFusion complet, s’il est conservé pour comparaison, garde PostgreSQL et
  reste un sidecar optionnel, jamais requis par `start.bat`.

### 5.3 Redis

Remplaçable pour le périmètre extrait :

| Usage Redis | Remplacement local | Condition |
|---|---|---|
| Cache de flux TTL | cache mémoire borné + TTL | Mono-processus, pas de partage multi-instance. |
| Verrou de recherche | `asyncio.Lock` par clé | Un seul serveur central. |
| Santé des sources | compteurs SQLite ou mémoire | Pas besoin de coordination distribuée. |
| Hashlist progression | table SQLite | Reprise après redémarrage. |
| Files de tâches | `asyncio.Queue` + état SQLite | Pas de worker distribué. |
| Pub/sub | aucun besoin | DowFlow n’a pas de clients multi-nœuds. |

### 5.4 Workers

Les jobs MediaFusion ne sont pas réutilisables comme infrastructure. Le serveur
central possède déjà son cycle de vie et ses services ; les imports lourds
doivent être des tâches `asyncio` annulables, avec état persistant SQLite et
démarrage explicite. Aucun scheduler obligatoire au démarrage.

### 5.5 Cache et métadonnées techniques

Le worker Rust peut reprendre `torrent_metadata.rs`, `demagnetize.rs` et
`file_selection.rs` sans base : parsing bencode, infohash, liste de fichiers,
DHT/BEP-9 et sélection de fichier. Cela apporte une vraie valeur au Source
Manager (liste de fichiers avant Debrid, sélection de l’épisode) sans
PostgreSQL. Le coût est un binaire Rust optionnel et un accès DHT réel.

## 6. Sous-phases proposées

Chaque sous-phase doit être testée et commitée séparément. Aucune ne démarre
avant validation de l’audit.

| Sous-phase | Contenu | Fichiers probables | Dépendances | Risques | Tests / critère de sortie |
|---|---|---|---|---|---|
| **A0 — Audit** | Ce document ; aucune modification runtime | `docs/merge/MEDIAFUSION_DMM_EXTRACTION_AUDIT.md` | Aucune | Confusion avec une validation runtime | Git propre, doc relue, aucun service lancé |
| **A1 — Spike worker Rust** | Extraire Torrentio, Zilean, Torznab dans un binaire stdio minimal | `tools/mediafusion_worker/` (nouveau), `third_party/mediafusion/NOTICE` | Rust/Cargo au build ; pas de PG/Redis | Couplage `AppState`/types ; taille du binaire | Compile sans `sqlx`/`fred` ; 3 scrapers sur fixtures ; aucun port |
| **A2 — SourceBroker** | Adaptateur `LocalSourceEngine` vers `UnifiedSearch` | `dowflow_extension/engines/local_sources.py`, `registry.py`, `config.py`, tests | Worker A1 ou connecteurs Python | Double recherche, doublons, timeouts | Recherche multi-moteurs, panne d’une source, déduplication, classement inchangé |
| **A3 — Indexeurs** | Prowlarr, Jackett, Torznab, indexeurs publics, health local | worker + `source_health` local, settings | Endpoints utilisateur, TRAWL optionnel | Sites fragiles, Cloudflare, charge réseau | Fixtures + tests HTTP locaux ; un indexeur en panne ne bloque pas les autres |
| **A4 — Hashlist + cache** | DMM Hashlist dans SQLite, cache local, disponibilité | `dowflow_extension/sources/hashlist.py`, `store.py` additif, worker/cache | GitHub optionnel, réseau | Volume disque, licence des données, faux positifs | Import incrémental, reprise, recherche par hash, budget disque |
| **A5 — Métadonnées techniques** | Bencode, liste de fichiers, DHT/BEP-9, sélection | worker + `sources/torrents.py` | DHT sortant | Timeouts DHT, pairs absents, vie privée | Parse fixtures, fichier sélectionné, timeout propre, aucune écriture disque |
| **B1 — Source Manager** | Recherche, collections éditables, fichiers `.torrent`, suppression/relance | `sources/manager.py`, `store.py`, `page.py`, `app.py`, tests | SQLite existant | Migration additive, concurrence | Tests API, dédup, fichiers, collections, données existantes intactes |
| **B2 — Providers** | Cache Debrid, suppression/relance, refresh tokens, Premiumize en premier | `sources/providers.py`, `store.py`, `config.py` | Comptes réels pour validation | Secrets, OAuth, rate limits | Contrats simulés ; aucun provider déclaré validé sans compte réel |
| **C1 — M5** | Modèle commun, branchement `UnifiedSearch`, compatibilité lecteur | `engines/normalize.py`, `core/*`, tests | A2/B1 | Rupture bibliothèque/lecteur | Flux normalisés, `film-library.json` inchangé, lecture réelle si possible |
| **D1 — IPTV/sports** | Parseur sports, M3U/Xtream, événements, acestream | modules dédiés, SQLite additive | Fournisseur IPTV, éventuellement ACE Stream | Poids, légalité, credentials, flux instables | Module désactivé par défaut ; n’occupe aucune ressource s’il est off |
| **E1 — Validation** | RAM, CPU, disque, panne, packaging | scripts de mesure, docs | Machine cible | Mesures non comparables | RSS au repos/recherche, espace, modules off, rapport honnête |

### 6.1 Ordre recommandé

1. **A0** (ce document) — validation humaine.
2. **A1** — spike court, décision Go/No-Go sur le worker Rust.
3. **A2** — branchement dans `UnifiedSearch`, sans toucher au lecteur.
4. **A3** — indexeurs, avec un seul moteur actif à la fois pour mesurer.
5. **A4/A5** — hashlist et métadonnées, seulement si A1 est concluant.
6. **B1/B2** — Source Manager et providers, indépendamment de MediaFusion.
7. **C1** — fusion M5 après stabilisation des flux.
8. **D1** — IPTV/sports seulement si un besoin réel et des credentials existent.

## 7. Risques et mesures

| Risque | Probabilité | Impact | Mesure |
|---|---|---|---|
| Le worker Rust reste couplé à `AppState`/SQLx | Élevée | Élevé | Spike A1 timeboxé ; fallback Python pour Torrentio/Zilean/Torznab |
| Taille et build Rust | Moyenne | Moyen | Binaire précompilé, optionnel ; mesurer avant adoption |
| Scrapers publics cassés | Élevée | Moyen | Health local, timeouts, résultats partiels, désactivation par source |
| Cloudflare / TRAWL | Moyenne | Moyen | TRAWL optionnel ; ne pas l’exiger pour le cœur |
| PostgreSQL remplacé trop vite | Faible si discipline | Critique | Aucune migration du schéma MediaFusion ; SQLite seulement pour l’index DowFlow |
| Redis remplacé sans analyse | Moyenne | Élevé | Remplacer uniquement cache/verrous/files mono-processus ; documenter les limites |
| Fuite de tokens Debrid | Faible | Critique | Tokens hors réponses/logs ; OAuth derrière interface ; tests de redaction |
| Rupture bibliothèque/lecteur | Moyenne | Critique | Modèle additif, `film-library.json` intact, tests de compatibilité Stremio |
| IPTV/sports lourds ou illégaux | Moyenne | Élevé | Module désactivé par défaut, credentials utilisateur, aucun contenu inclus |
| `start.bat` reste sur 5001 | Certaine aujourd’hui | Moyen | Phase 4 : mode central explicite, sans refaire la migration 8765 |

## 8. Ce qui n’a pas été testé

- Aucun runtime MediaFusion : Docker/PostgreSQL/Redis absents, 8010 refusé.
- Aucun appel réel aux providers Debrid : aucun compte.
- Aucun flux IPTV, sports, acestream ou DHT réel.
- Aucune extraction ni compilation du worker Rust.
- Aucune mesure de RAM/CPU/disque du worker (il n’existe pas encore).
- Les clones temporaires d’audit (11 Mo MediaFusion, 21 Mo DMM) sont hors
  dépôt et ne sont pas des dépendances du projet.

## 9. Décision demandée

Valider l’une des deux voies avant A1 :

1. **Voie recommandée — worker Rust optionnel** : réutilisation maximale des
   scrapers, parseurs, DHT et filtres MediaFusion, sans PostgreSQL/Redis/port.
   Coût : toolchain Rust au build et un binaire supplémentaire.
2. **Voie légère — portage Python ciblé** : Torrentio, Zilean et Torznab
   réécrits dans `UnifiedSearch`, indexeurs publics via `keyless_core`/Prowlarr.
   Coût plus faible, mais perte des indexeurs publics MediaFusion, du DHT/BEP-9
   et d’une partie des filtres.

La voie 1 est recommandée si l’objectif « récupérer le maximum de MediaFusion »
primes sur la simplicité de build. La voie 2 est préférable si le projet doit
rester installable avec Python + Node uniquement.

Aucun code runtime ne sera modifié avant cette décision.
