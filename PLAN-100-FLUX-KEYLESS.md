# Plan complet — 100 flux keyless, 100 % local

> **Note (décembre 2026)** : le plafond de résultats est passé à **200** (migration de configuration `schema_version=2`). Les mesures ci-dessous ont été relevées avec l'ancien plafond de 120 ; elles restent la référence pour la découverte keyless, pas pour le plafond actuel.

## 0. Objectif et contrainte

- **WAStream** et **LooStream** doivent viser ~100 flux chacun, **sans clé externe**.
- **Tout tourne sur le PC** : services bindés sur `127.0.0.1`, Docker Desktop/WSL2 local, aucune instance publique, aucun addon hébergé tiers.
- **Aucun compte externe** : pas de TMDB, pas de débrideur, pas de clé API cloud. Seules les clés API **locales** de Prowlarr/Jackett sont admises.
- **Sortant inévitable** : les scrapers interrogent les sites sources (trackers, DHT, sites directs) pour découvrir des liens. « Local » signifie aucun serveur tiers qui héberge le service ; le trafic de découverte vers les sources reste nécessaire. Sans aucun sortant, seuls les fichiers déjà sur le disque peuvent produire des flux — donc pas 100.
- **Métadonnées** : Cinemeta (`v3-cinemeta.strem.io`) est un service externe. Pour un local strict, utiliser un cache IMDb local (SQLite). CinePro est **exclu** du mode strict car il exige une clé TMDB ; Internet Archive est exclu car externe.
- **Sources directes** : un scraper local peut interroger VixSrc/VidSrc/2Embed, mais le flux est lu depuis un hôte externe. Elles complètent les torrents ; elles ne constituent pas la base des 100 flux.

## 1. Mesure du plafond actuel

Configuration mesurée : plafond global **120**, plafond par moteur **120**, LooStream keyless sur `:7002`, WAStream non configuré sur `:7000`, aucune clé TMDB/débrideur.

| Film | Total DowFlow | Comet | LooStream (unifié) | WAStream | LooStream brut | ≥ 100 |
|---|---:|---:|---:|---:|---:|:---:|
| Shawshank | 120 | 120 | 0 | 0 | 4 | oui |
| Le Parrain | 120 | 120 | 0 | 0 | 4 | oui |
| Dark Knight | 120 | 120 | 0 | 0 | 4 | oui |
| Inception | 120 | 120 | 0 | 0 | 4 | oui |
| Matrix | 120 | 119 | 1 | 0 | 5 | oui |
| Forrest Gump | 120 | 119 | 1 | 0 | 4 | oui |
| LOTR Fellowship | 120 | 120 | 0 | 0 | 4 | oui |
| LOTR Return | 120 | 120 | 0 | 0 | 4 | oui |
| Amélie | 114 | 114 | 0 | 0 | 4 | oui |
| Oppenheimer | 120 | 120 | 0 | 0 | 4 | oui |
| The Kid (1921) | 49 | 49 | 0 | 0 | 4 | non |
| Wizard of Oz (1939) | 120 | 120 | 0 | 0 | 4 | oui |
| 12 Angry Men (1957) | 120 | 120 | 0 | 0 | 4 | oui |
| Blade Runner (1982) | 120 | 120 | 0 | 0 | 4 | oui |
| Léon (1994) | 120 | 120 | 0 | 0 | 4 | oui |

**14/15 films atteignent 100 flux ; 10/10 sur les blockbusters, 4/5 sur les plus anciens.** The Kid plafonne à 49 : même Comet n’a pas 100 sources pour ce titre.

### Lecture

- Les 100+ viennent **presque exclusivement de Comet** (torrents keyless).
- LooStream keyless rend **4-5 flux bruts** ; dans la liste unifiée il contribue 0-1, car Comet remplit le plafond de 120 et la grâce de 2 s coupe parfois ses sources lentes.
- WAStream rend **0** : sans débrideur, sans source DDL et sans jeton TMDB, son `get_streams()` s’arrête avant tout résultat.
- Le plafond de 120 n’est pas le blocage : **le nombre de sources l’est**.

## 2. Pourquoi « 100 par moteur » n’est pas un réglage

Un flux Stremio est un **lien lisible** : `url` direct/HLS ou `infoHash` torrent. Pour 100 flux, un moteur doit trouver 100 liens distincts pour le titre.

- **WAStream** est un pipeline DDL → débrideur. Ses scrapers (Wawacity, Free-Télécharger, Darki, Movix, Zone-Téléchargement…) produisent des liens d’hébergeurs non lisibles sans AllDebrid/TorBox/Premiumize/1fichier. En plus, `_get_metadata()` exige un jeton TMDB avant la recherche.
- **LooStream** a des sources par titre (MovieBox, Coflix, Kordoz, ZT, NetMirror…). Sur un titre donné elles rendent 0-5 liens, pas 100. La clé TMDB débloque des sources par identifiant, mais ne crée pas 100 liens.
- **Comet** agrège des indexeurs torrents publics : 114 à 411 flux sur les blockbusters, sans clé.
- Des **services self-hosted** existent déjà pour les indexeurs, le DHT et l’agrégation. Le travail consiste à les brancher **en local**, pas à écrire des dizaines de scrapers ni à dépendre d’un service hébergé.

## 3. Trois options

| Option | Résultat | Effort | Limite |
|---|---|---|---|
| **A. Garder l’existant** | 100+ flux uniques dans DowFlow, via Comet | 0 | LooStream/WAStream restent marginaux |
| **B. Pool keyless partagé** | Chaque moteur rend 100+ dans **son** endpoint ; DowFlow déduplique | 4-5 jours | Les flux se recoupent fortement ; pas 100 % local (Comet local, mais un seul pool) |
| **C. 100 par moteur, tout en local** | Chaque moteur interroge sa propre pile self-hosted (Prowlarr/torrents-api/Bitmagnet côté WAStream, MediaFusion/Magnetio/AIOStreams côté LooStream) | 6-9 jours | Recoupement, Docker/ressources, P2P/ToS |

**Recommandation :** A si l’objectif est « une centaine de flux dans Stremio » (déjà atteint). C si tu veux 100 par moteur avec des sources indépendantes et **aucun service hébergé**. B est un compromis rapide mais ne répond pas à la contrainte local-only aussi proprement que C.

## 4. Catalogue des briques locales

### 4.1 Services à installer sur le PC

| Brique | Rôle | Port local | Clé | Potentiel | Effort |
|---|---|---|---:|---|---|
| [Prowlarr](https://github.com/Prowlarr/Prowlarr) | Torznab sur 600+ définitions, 87 indexeurs publics | 9696 | API locale | 100+ sur blockbusters | 0,5-1 j |
| [Jackett](https://github.com/Jackett/Jackett) | 400+ trackers, alternative à Prowlarr | 9117 | API locale | 100+ | 0,5 j |
| [torrents-api](https://github.com/joybiswas007/torrents-api) | API Node qui scrape 17 trackers publics (1337x, TPB, Knaben, LimeTorrents, Nyaa…) | 3010 | Non | 50-150 | 0,5 j |
| [Bitmagnet](https://bitmagnet.io/) | Crawler DHT, GraphQL, classification IMDb/TMDB | 3333/3334 | Non | 100+ après crawl | 0,5-1 j |
| [MediaFusion](https://github.com/mhdzumair/MediaFusion) | Agrégateur self-hosted, indexeurs publics + P2P direct | 8100 | Non (P2P) | 100+ | 0,5-1 j |
| [Magnetio](https://github.com/peterdsp/Magnetio) | 24 providers torrent + Torznab, self-hosted | 8200 | Non (P2P) | 100+ | 0,5-1 j |
| [AIOStreams](https://github.com/Viren070/AIOStreams) | Built-in Knaben/TPB/TheRARBG + agrégation, self-hosted | 8300 | Non (P2P) | 100+ | 1 j |
| Comet (existant) | Indexeurs torrents | 8000 | Non | 114-411 mesuré | 0 |
| LooStream (existant) | Sources directes par titre | 7002 | Non | 4-5 | 0 |
| WAStream (existant) | DDL → débrideur | 7000 | Débrideur | 0 keyless | à bypasser |
| [Jellyfin bridge](https://github.com/dm-imdy/stremio-jellyfin-bridge) | Bibliothèque locale Jellyfin → Stremio | 8096 | Non | 1-2 par fichier | 0,5 j |
| [Stremio local addon](https://github.com/Stremio/stremio-local-addon) | Fichiers/torrents locaux | local | Non | 1 par fichier | 0,5 j |
| [Segment](https://github.com/worph/segment-stremio-addon) | Bibliothèque locale + HLS | local | Non | 1-2 par fichier | 0,5 j |
| **keyless-core** (à créer) | Agrège, dédup, cache, 2 profils `wa`/`loo` | 7010 | Non | plafond 120 | 1-2 j |

### 4.2 Sources amont interrogées par les services locaux

Ce sont des **sites/API externes de découverte**, pas des services hébergés pour DowFlow :

- Indexeurs publics : 1337x, The Pirate Bay, YTS, EZTV, Nyaa, Rutor, LimeTorrents, BT4G, AnimeTosho, TorrentGalaxy, MagnetDL, Knaben, Torrent9, MejorTorrent…
- DHT BitTorrent via Bitmagnet.
- Sites directs déjà branchés dans LooStream : MovieBox, Wiflix, Coflix, Kordoz, Movix, NetMirror, Videasy, StreamFlix, Cinestream, Dulourd, Wavewatch, Nabistream, VoirAnime, Animesama, VoirDrama (15 scrapers).
- [Knaben API](https://knaben.org/api/v1) : API keyless, 300 résultats max ; utilisable **via Prowlarr/MediaFusion/AIOStreams**, pas comme service local autonome.

### 4.3 Exclus du mode strict local-only

| Brique | Pourquoi exclue | Alternative locale |
|---|---|---|
| Torrentio public | Service hébergé tiers ; le développeur demande de ne pas agréger | MediaFusion/Magnetio/AIOStreams self-hosted |
| Peerflix | Addon hébergé ; 15-30 flux | Magnetio/MediaFusion |
| Jackettio | Self-hosted mais résolution via débrideur | Prowlarr/torrents-api + P2P |
| CinePro Core | Self-hosted mais **TMDB_API_KEY obligatoire** ; 50+ sources | Sources directes LooStream + agrégateurs locaux |
| TMDB-Embed-API / x8rr/movies | Self-hosted mais **TMDB_API_KEY obligatoire** ; 10-30 sources | Sources directes LooStream sans clé |
| Internet Archive | Service externe ; quelques flux | Bibliothèque locale/Jellyfin |
| Instances publiques MediaFusion/AIOStreams/Magnetio | Serveurs tiers | Tes conteneurs Docker locaux |

### 4.4 Backlog de sources directes (complément, pas les 100)

Les sources directes ne produisent pas 100 liens : chacune rend 0-5 flux. Elles servent aux titres absents des indexeurs et aux langues/régions. Le scraper tourne en local, mais **la lecture reste sur un hôte externe** : ce n'est pas du 100 % local au sens playback. À activer seulement si tu acceptes ce trafic.

#### Déjà branché dans LooStream

| Source | Format | Clé | Flux | Fichier |
|---|---|---|---:|---|
| NetMirror | HLS/MP4 | Non | 0-5 | `netmirror.ts` |
| Wiflix | HLS/MP4 | Non | 0-5 | `wiflix.ts` |
| VoirDrama | HLS | Non | 0-5 | `voirdrama.ts` |
| MovieBox | MP4/HLS | Non | 0-5 | `moviebox.ts` |
| VoirAnime | HLS | Non | 0-5 | `voiranime.ts` |
| Animesama | HLS | Non | 0-5 | `animesama.ts` |
| Nabistream | HLS | Non | 0-5 | `nabistream.ts` |
| Coflix | HLS/MP4 | Non | 0-5 | `coflix.ts` |
| StreamFlix | HLS | Non | 0-5 | `streamflix.ts` |
| Videasy | HLS | Non | 0-5 | `videasy.ts` |
| Movix | HLS/MP4 | Non | 0-5 | `movix.ts` |
| Wavewatch | HLS | Non | 0-5 | `wavewatch.ts` |
| Kordoz | HLS | Non | 0-5 | `kordoz.ts` |
| Cinestream | HLS | Non | 0-5 | `cinestream.ts` |
| Dulourd | HLS | Non | 0-5 | `dulourd.ts` |

#### À ajouter (keyless)

| Source | Format | Clé | Priorité | Flux | Fichier |
|---|---|---|---|---:|---|
| VixSrc | HLS via `/api/movie/{id}` | Non | P0 | 1-3 | `vixsrc.ts` |
| VidSrc | embed → HLS | Non | P0 | 1-2 | `vidsrc.ts` |
| 2Embed | embed → HLS | Non | P0 | 1-2 | `2embed.ts` |
| VidLink | HLS | Non | P1 | 1-3 | `vidlink.ts` |
| VidFast | HLS | Non | P1 | 1-3 | `vidfast.ts` |
| VidZee | HLS | Non | P1 | 1-3 | `vidzee.ts` |
| Tulnex | HLS/multi (14 upstreams) | Non | P1 | 10-20 | `tulnex.ts` |
| VidApi | HLS/MP4 | Non | P1 | 1-3 | `vidapi.ts` |
| VidNest | HLS | Non | P1 | 1-3 | `vidnest.ts` |

#### Self-hosted mais clé TMDB (hors strict)

| Source | Format | Clé | Flux | Statut |
|---|---|---|---:|---|
| TMDB-Embed-API | HLS/MP4, 13 providers | TMDB | 10-30 | P2, exclu strict |
| x8rr/movies | HLS/MP4, ~15 providers | TMDB | 15-30 | P2, exclu strict |
| CinePro Core | HLS/MP4, 50+ providers | TMDB | 50+ | P2, exclu strict |

**Règles d'implémentation :**

- Une source = un fichier `films/loostream/src/scrapers/<source>.ts` avec `getXStreams(tmdbId, type, season?, episode?)`, timeout 8 s, headers navigateur, `AbortSignal`.
- Ajouter l'import et l'appel dans `sourcePromises` de `src/index.ts`, avec un flag de désactivation.
- Les URLs peuvent être signées/expirantes et exiger `Referer`/`Origin` ; tester chaque source sur un film et une série avant de l'activer.
- Ne pas compter ces flux dans l'objectif 100 : ce sont des compléments.
- Pour WAStream, exposer les mêmes providers via `keyless_core/providers/direct.py` (`pool=direct`), désactivé par défaut.

## 5. Architecture cible

```text
WAStream :7000
  └──> keyless-core :7010?pool=wa
         ├──> Prowlarr :9696        (indexeurs publics, Torznab)
         ├──> torrents-api :3010    (17 trackers publics)
         └──> Bitmagnet :3333       (DHT + GraphQL)

LooStream :7002
  └──> keyless-core :7010?pool=loo
         ├──> MediaFusion :8100     (P2P + indexeurs publics)
         ├──> Magnetio :8200        (24 providers)
         └──> AIOStreams :8300      (built-in Knaben/TPB/TheRARBG)
```

Tout est bindé sur `127.0.0.1`. `keyless-core` normalise en flux Stremio (`infoHash` ou `url`), déduplonne par `infoHash`/`url`, cache 10 min, plafond 120. DowFlow déduplique ensuite la liste finale : ~120 uniques, pas 240.

### Métadonnées

- Prowlarr accepte `imdbid` ; torrents-api et Bitmagnet acceptent une recherche par titre/IMDb.
- LooStream a besoin du titre/année : construire un **cache IMDb local** (`title.basics.tsv.gz` + `title.ratings.tsv.gz` → SQLite, ~1 Go décompressé) ou accepter Cinemeta comme exception externe documentée.
- CinePro est exclu : il exige `TMDB_API_KEY` au démarrage.
- Internet Archive est exclu : service externe.

## 6. Plan d’implémentation

### Phase 1 — Infrastructure locale (1-2 j)

- Docker Desktop/WSL2, réseau local uniquement.
- `tools/local_stack/docker-compose.yml` : Prowlarr, Jackett (optionnel), torrents-api, Bitmagnet, MediaFusion, Magnetio, AIOStreams.
- Ports ci-dessus ; volumes locaux ; `127.0.0.1` uniquement ; healthchecks.
- Prowlarr : 8-12 indexeurs publics (1337x, TPB, YTS, EZTV, Nyaa, Rutor, LimeTorrents, BT4G, AnimeTosho, Knaben).
- Bitmagnet : DHT 3334 TCP/UDP, Postgres local ; prévoir ~2 Go RAM + disque.
- Mesurer sur les 15 films : compter les flux de chaque brique, sans clé.

**Critère de sortie :** chaque service répond sur `127.0.0.1` ; aucune instance publique ; 10 films ont ≥100 flux dans au moins une brique.

### Phase 2 — `keyless-core` (1-2 j)

- `keyless_core/providers/prowlarr.py` : Torznab `search` par `imdbid`/titre, parse `link`/`infoHash`.
- `keyless_core/providers/torrents_api.py` : `/search?q=...`, parse magnets.
- `keyless_core/providers/bitmagnet.py` : GraphQL `torrentContent`, parse `infoHash`.
- `keyless_core/providers/mediafusion.py`, `magnetio.py`, `aiostreams.py` : endpoints Stremio locaux, parse `infoHash`/`url`.
- `keyless_core/providers/direct.py` (optionnel) : VixSrc/VidSrc/2Embed, pool `direct`, désactivé par défaut.
- `keyless_core/pools.py` : `wa` = Prowlarr + torrents-api + Bitmagnet ; `loo` = MediaFusion + Magnetio + AIOStreams.
- `keyless_core/normalize.py` : dédup `infoHash`/`url`, labels, `behaviorHints`.
- `keyless_core/metadata.py` : cache IMDb SQLite (option strict local).
- `keyless_core/cache.py` : TTL 10 min, verrou anti-rafale.
- `keyless_core/main.py` : `GET /health`, `GET /stream/{type}/{id}.json?pool=wa|loo&season=&episode=&limit=120`.

**Critère de sortie :** `:7010/stream/movie/tt0111161.json?pool=wa` et `?pool=loo` rendent ≥100 flux, sans clé.

### Phase 3 — WAStream (1-2 j)

- `films/wastream/wastream/scrapers/keyless/movie.py` et `series.py` : appellent `keyless-core?pool=wa`.
- `films/wastream/wastream/services/stream.py` : dans `get_streams()`, **avant** `_get_metadata()`, si `keyless_enabled`, récupérer les flux keyless et les mettre de côté. Fusionner à la fin, sans passer par `_check_cache_and_enrich()` ni `_format_streams()` : ce sont déjà des flux Stremio natifs.
- `config/settings.py` : `KEYLESS_CORE_URL`, `KEYLESS_ENABLED`, `KEYLESS_POOL=wa`.
- `utils/validators.py` : accepter une config sans `debrid_services`/TMDB quand `keyless_enabled`.
- `templates/index.html` : case « Keyless local (sans débrideur) ».
- `api/routes.py` : route stream accepte cette config, pas de `fatal_error.mp4`.

**Critère de sortie :** `:7000/<uuid>/<password>/stream/movie/tt0111161.json` rend ≥100 flux sans TMDB/débrideur.

### Phase 4 — LooStream (1 j)

- `films/loostream/src/scrapers/keyless.ts` : appelle `keyless-core?pool=loo`, mappe vers le format LooStream.
- `src/index.ts` : ajoute le source dans `sourcePromises`, à côté de MovieBox/Coflix.
- `src/settings.ts` : flag `keyless` activable.
- `.env` : `KEYLESS_CORE_URL=http://127.0.0.1:7010`.
- Build : `node node_modules/typescript/bin/tsc -p tsconfig.json` + copie des HTML.

**Critère de sortie :** endpoint LooStream direct ≥100 sur les 10 blockbusters ; les sources directes existantes restent.

### Phase 4b — Sources directes (optionnel, 1-2 j)

- P0 : VixSrc (`/api/movie/{id}`), VidSrc, 2Embed. Scrapers TypeScript, timeout 8 s, headers navigateur.
- P1 : VidLink, VidFast, VidZee, Tulnex (14 upstreams), VidApi, VidNest. Même interface `getXStreams(tmdbId, type, season, episode)`.
- Ajouter chaque source dans `sourcePromises` de `src/index.ts`, avec un flag pour la désactiver.
- P2 (hors strict) : TMDB-Embed-API, x8rr/movies, CinePro : self-hosted mais clé TMDB obligatoire.
- `keyless_core/providers/direct.py` : option `pool=direct` pour WAStream ; désactivé par défaut.
- Chaque source rend 0-5 flux ; ne compte pas dans les 100. Le playback est externe.
- Tests : un film + une série par source, pas de clé ; skip propre si l'upstream est down.

### Phase 5 — Métadonnées locales (0,5-1 j)

- Télécharger une fois `title.basics.tsv.gz`, `title.ratings.tsv.gz`, éventuellement `title.episode.tsv.gz` depuis IMDb datasets.
- Construire `data/imdb.db` (SQLite) : `tconst`, `title`, `year`, `type`, `rating`.
- `keyless_core/metadata.py` : lookup par IMDb ID ; fallback titre.
- LooStream : remplacer l’appel Cinemeta par ce cache. Si tu acceptes Cinemeta, documenter l’exception et sauter cette phase.

### Phase 6 — Bibliothèque locale (optionnel, 0,5 j)

- Jellyfin bridge (ou Stremio local addon/Segment) pour les fichiers déjà possédés.
- Ce n’est pas la source des 100 flux ; c’est un complément 100 % local, utile pour les titres absents des indexeurs.
- Ne pas compter ces flux dans l’objectif 100 par moteur.

### Phase 7 — Validation et tuning (1 j)

- Matrice des 15 films sur chaque pool et chaque moteur : counts, intersection, latence.
- Vérifier qu’aucun appel ne part vers Torrentio, AIOStreams public, MediaFusion public, CinePro, Internet Archive, Cinemeta (si mode strict).
- `netstat`/logs : uniquement `127.0.0.1` pour les services ; sortant seulement vers les domaines sources.
- Tests : `210` DowFlow + `test_keyless_core.py` + `test_engines_keyless.py` + `test_loostream_direct.py` (sources directes).
- Ressources : RAM/CPU/disque Docker ; Bitmagnet peut être arrêté si trop gourmand.

## 7. Résultats attendus

- **Blockbusters** : 100+ par moteur avec 2-3 briques locales ; recoupement torrents 30-60 % ; la liste unifiée reste ~120.
- **The Kid (1921)** : Comet 49 + Prowlarr/torrents-api/Bitmagnet ; 70-100 peut-être, **pas garanti**. Sans Internet Archive (exclu) et sans bibliothèque locale, 100 n’est pas promis.
- **100 par moteur ≠ 100 exclusifs** : chaque endpoint peut rendre 120, mais les mêmes torrents peuvent apparaître des deux côtés. DowFlow déduplique.
- **Sources directes** : 0-5 flux par source ; 20-40 cumulés au mieux ; complément pour les titres rares, pas la base des 100 ; playback externe.
- **Bibliothèque locale** : 1-2 flux par fichier possédé ; complément, pas objectif.

## 8. Effort et risques

**Effort total : 6-9 jours** pour le noyau torrents (1-2 + 1-2 + 1-2 + 1 + 0,5-1 + 0,5 + 1), **+1-2 jours** pour les sources directes optionnelles (Phase 4b) = **7-11 jours**.

| Risque | Impact | Mitigation |
|---|---|---|
| Docker/WSL2 sur Windows | Consommation RAM/CPU, ports | Docker Desktop, limites, healthchecks, démarrage à la demande |
| Bitmagnet | 2 Go RAM + disque qui croît (80 Go/10M torrents) | Démarrer seulement pour les recherches, ou désactiver |
| Indexeurs publics | Cloudflare, rate limits, sites cassés | Prowlarr + FlareSolverr, 8-12 indexeurs, cache |
| P2P/VPN/ToS | IP exposée, contenu non autorisé | VPN, contenu légal, pas de partage agressif |
| Métadonnées | Cinemeta externe ; CinePro TMDB | Cache IMDb SQLite ; CinePro exclu |
| Sources directes | Upstreams changent, geo-blocking, playback externe | Health checks, flags, fallback torrents ; désactivées en strict |
| Recoupement | Les deux moteurs se ressemblent | Mesurer l’intersection ; assumer « 100 par réponse » |
| Upstream | Patchs perdus à la mise à jour | Patchs idempotents dans l’installateur, tests |
| Performance | 100+ flux, fan-out | Cache 10 min, plafond 120, timeouts |

## 9. Décision

- **Objectif « une centaine de flux dans l’interface »** : option A, déjà en place (114-120 sur 14/15 films testés).
- **Objectif « 100 sur la ligne WAStream et 100 sur la ligne LooStream »** : option C locale, 6-9 jours, avec Prowlarr/torrents-api/Bitmagnet côté WAStream et MediaFusion/Magnetio/AIOStreams côté LooStream.
- **Objectif « 100 flux uniques par moteur sur tous les titres »** : non garanti ; The Kid le prouve avec 49 flux Comet. Il faudrait une bibliothèque locale ou des sources supplémentaires, pas un réglage.
- **Si tu veux aussi les sources directes** : +1-2 jours (Phase 4b), 0-5 flux par source, playback externe ; ne change pas le plafond de 49 sur The Kid.

Je peux commencer par la **Phase 1** : écrire le `docker-compose.yml` local, démarrer Prowlarr + torrents-api + Bitmagnet, et mesurer les 15 films avant de toucher à WAStream/LooStream.

---

## 10. État d'implémentation (version allégée)

Décision : option **C**, mais **sans les briques lourdes** (contrainte « pas +2 Go »).

| élément du plan | état |
|---|---|
| Phase 1 — infrastructure | `tools/local_stack/docker-compose.yml` : **torrents_api** (profil `minimal`, sans base de données) et **prowlarr** (profil `full`). Bitmagnet, MediaFusion, Magnetio, AIOStreams et Jackett sont volontairement absents (voir `tools/local_stack/README.md`). |
| Phase 2 — `keyless-core` | implémenté en **Python stdlib** : `keyless_core/` — providers `prowlarr`, `torrents_api`, `bitmagnet` (opt-in), dédup par `infoHash`, cache TTL 10 min, plafond 120, `GET /health`, `GET /manifest.json`, `GET /stream/{type}/{id}.json?pool=wa\|loo`. |
| Phase 3/4 — WAStream / LooStream | **non patchés** : `films/` est un checkout upstream ignoré par Git. En remplacement, `keyless_core` parle le protocole Stremio et devient un **4ᵉ moteur** de DowFlow Extension (`engines/adapters.py` → `KeylessEngine`, service `keyless` géré par `service_manager`). |
| Phase 5 — métadonnées | pas de cache IMDb : l'`imdbId` de Stremio (`tt…`) est passé tel quel aux briques ; aucun service de métadonnées externe n'est appelé. |
| Phase 7 — validation | `test/test_keyless_core.py` : providers hors ligne, dédup inter-briques, isolation d'une brique morte, cache, plafond, routes HTTP réelles sur un port loopback. |

Ce qui reste de l'écart avec l'objectif initial : sans Bitmagnet ni MediaFusion/Magnetio/AIOStreams, le pool `loo` ne contient que `torrents_api`. Pour approcher 100 flux par moteur, il faut soit activer `KEYLESS_BITMAGNET_URL` (≈2 Go), soit ajouter un agrégateur self-hosted — c'est exactement le compromis que la contrainte「beaucoup moins de 2 Go」interdit.

Coût disque ajouté par la version actuelle : **0** (stdlib, aucun paquet Python, aucun service démarré par défaut).

## 11. Mise à jour après les tests réels (1er décembre 2026)

Le pool `loo` n'est plus vide, et **Docker n'est plus nécessaire** :

| changement | détail |
|---|---|
| Provider `apibay` | index JSON public de The Pirate Bay, sans clé et sans conteneur ; 100 lignes par requête, donc l'objectif « 100 flux » est atteint sur la plupart des titres (95-100 mesurés). C'est la première brique de `build_providers`, avant Prowlarr/torrents-api/Bitmagnet. |
| Résolution de titre | `keyless_core/meta.py` : un id `tt…` seul ne donne aucun mot-clé, donc Cinemeta (lui aussi sans clé) fournit le titre et l'année, avec cache 1 h. Les ids de série Stremio (`tt…:s:e`) sont découpés avant l'appel. |
| Filtre de pertinence | TPB répond avec des titres approximatifs ; les mots du titre doivent apparaître dans l'ordre et le jeton `SxxEyy` est obligatoire pour un épisode. |
| Latence | Handshake TLS préchauffé au démarrage (2 051 ms → 45-100 ms) et cache 10 min : les réponses servies depuis le cache sont à 2-16 ms. |
| 4ᵉ moteur | `keyless` activé par défaut (`enabled=True`), démarré par `python -m dowflow_extension` en même temps que les autres services, avec sa ligne et son bloc de configuration dans la page Engines. |
| `torrents_api` | désactivé par défaut (`KEYLESS_TORRENTS_API_URL` vide) : sans Docker il produisait une erreur de connexion à chaque recherche. |

Résultats mesurés (détail complet dans `docs/ENGINES-REAL-TESTS.md`) : Keyless local rend 48 à 100 flux par titre en 2-200 ms, 4 flux pour un épisode peu partagé ; l'agrégat DowFlow atteint le plafond de 120 flux sur les films testés et 104 sur une série.
