# MediaFusion worker — A1 spike

Statut : **intégré à `UnifiedSearch` (A2)**, via `SourceBroker` et
`LocalSourceEngine`, désactivé par défaut. Le serveur central `8765` ne démarre
toujours aucun processus au lancement.

## Architecture

```text
                    stdin : une requête JSON par ligne
DowFlow / test  ────────────────────────────────────────>  mediafusion-worker
                    stdout : une réponse JSON par ligne          │
                    stderr : logs et erreurs techniques          │
                                                                 ▼
                                                    Torrentio / Zilean / Torznab
                                                    via reqwest, sortie seulement
```

Le worker :

- démarre à la demande et reste vivant pour plusieurs requêtes ;
- ne crée aucun listener TCP/UDP ;
- traite les requêtes séquentiellement dans l'ordre de stdin ;
- applique `timeout_ms` autour de chaque requête live ;
- quitte sur `shutdown` ou sur EOF stdin ;
- renvoie toujours du JSON valide sur stdout, y compris pour une ligne JSON
  invalide ou une opération inconnue.

### Protocole

Requête de test déterministe :

```json
{"id":"1","op":"fixture","source":"torrentio","payload":"{\"streams\":[]}"}
```

Recherche live :

```json
{"id":2,"op":"search","source":"torrentio","base_url":"http://127.0.0.1:9999","imdb_id":"tt15239678","title":"Dune: Part Two","media_type":"movie","timeout_ms":15000}
```

Sources acceptées :

- `torrentio` : recherche film/série par IMDb id, puis normalisation.
- `zilean` : `/dmm/search` et `/dmm/filtered` par titre, année, saison et
  épisode.
- `zilean_hash` : même recherche par titre, puis filtre exact sur `info_hash`.
  Zilean n'expose pas de route native de recherche par hash ; fournir un titre
  est obligatoire.
- `torznab` : endpoint `{"url":"...","name":"...","categories":[...]}` et
  parsing XML.

Une réponse live contient `id`, `ok`, `elapsed_ms`, éventuellement `source`,
`streams` et, en cas d'échec, `error.code` / `error.message`. Les erreurs de
transport des scrapers MediaFusion restent non bloquantes et produisent une
liste vide, comme dans l'upstream.

## Audit des imports

| Scraper | Imports upstream problématiques | Résolution A1 |
|---|---|---|
| Torrentio | `crate::parser`, `ScrapedStream`, `SearchMeta`, `crate::db::TorrentType`, `util::http` | types locaux et petit enum sans SQLx |
| Zilean | tout Torrentio + `crate::state::KeywordFilterCache` | cache de mots-clés copié sans champs Fred/SQLx |
| Torznab | tout Zilean + `models::user_data::TorznabEndpoint` + `prowlarr::build_series_files` | endpoint serde local + helper copié dans `scrapers/common.rs` |
| Normalisation | `parser::parse_title` → `crate::ptt` → `parser::series_identity` → `resources/json/countries.json` | parser/PTT réduits, sans filtre DB |

Aucun fichier copié n'importe `AppState`, SQLx, Fred, Axum ou un modèle
PostgreSQL. `SOURCE.md` donne le commit, les fichiers et les adaptations.

## Dépendances

Directes : `reqwest`, `tokio`, `serde`, `serde_json`, `quick-xml`, `regex`,
`fancy-regex`, `once_cell`, `urlencoding`, `tracing`,
`tracing-subscriber`.

Supprimées par rapport à MediaFusion : `sqlx`, `fred`, `axum`,
`tower-http`, les modèles `user_data`, `AppState`, les workers de fond, les
migrations PostgreSQL et le scheduler.

Vérification :

```bash
cargo tree -e normal | grep -Ei 'sqlx|fred|redis|postgres|axum|diesel|sea-orm|tokio-postgres'
# aucune sortie
```

Le graphe release contient 127 crates. Les chaînes `fred`, `redis` et
`listen` trouvées dans le binaire sont des sous-chaînes de listes de mots du
parseur PTT, pas des imports ; le graphe Cargo est la source de vérité.

## Fonctionnalités démontrées

- Torrentio : construction des URLs film/série, extraction IMDb, parsing des
  champs `name`, `title`, `infoHash`, taille, seeders, résolution, HDR et
  rejet des placeholders d'erreur.
- Zilean : parsing `/dmm/search` et `/dmm/filtered` sur fixture, validation des
  hashes, déduplication upstream conservée, filtre exact par hash.
- Torznab : parsing `item`, `title`, `link`, `enclosure`, `infohash`,
  `magneturl`, `seeders` et `size` ; filtre de mots-clés.
- PTT : parsing titre, année, saison, épisode, résolution, codec, langues,
  HDR et identité de série.

## Tests exécutés

```bash
cd tools/mediafusion_worker
cargo test
cargo build --release
```

Résultats :

- **31 tests unitaires** (PTT, parser, trois scrapers sur fixtures).
- **6 tests d'intégration processus** :
  - plusieurs requêtes dans une exécution ;
  - JSON invalide → erreur JSON structurée ;
  - timeout d'une recherche live non routable ;
  - hash Zilean sans titre → erreur explicite ;
  - crash observable + redémarrage ;
  - binaire indisponible → erreur de spawn côté hôte.
- `cargo build --release` : succès.

Fixtures : `fixtures/torrentio.json`, `fixtures/zilean.json`,
`fixtures/torznab.xml`. Aucun test automatisé n'appelle Internet.

## Mesures

Mesure Windows, binaire release, `bench.py` :

| Mesure | Valeur |
|---|---:|
| Taille du binaire | 8 001 536 octets (7,6 Mio) |
| Démarrage à chaud jusqu'au `ping` | 13–17 ms |
| Démarrage à froid après build | 494 ms |
| RSS au repos, avant parsing | ~7,17 Mio |
| RSS après le premier parsing PTT | 74,0–74,4 Mo |
| Pic pendant une requête live en timeout | 75,1–75,5 Mo |
| Listeners ouverts | 0 |
| Connexions au repos | 0 |

Le premier appel de parsing Torrentio prend 204–315 ms selon l’état du cache
disque (initialisation paresseuse des regex PTT) ; les appels suivants prennent
1–2 ms. Le coût mémoire de PTT est donc le principal coût du worker.

## Limites

- Zilean n'a pas de endpoint natif « search by info hash ». Le mode
  `zilean_hash` filtre les résultats d'une recherche par titre ; il ne faut pas
  le présenter comme un lookup natif.
- Aucun test réel Torrentio/Zilean/Torznab, aucun compte Debrid, aucun torrent
  et aucun flux IPTV n'a été utilisé. Les appels Internet restent optionnels.
- Le worker n'est pas supervisé par DowFlow et n'est pas intégré à
  `UnifiedSearch` (hors périmètre A1).
- Le parser PTT est une copie réduite de 4 074 lignes ; il doit être mis à jour
  consciemment avec l'upstream. C'est le principal risque de maintenance.
- Le build Windows release nécessite la toolchain Rust MSVC et CMake pour
  `aws-lc-sys` ; l'exécution ne nécessite ni Docker, ni PostgreSQL, ni Redis.
- Aucun installeur, signature de code ou mise à jour automatique n'est fourni.

## Décision A1 : GO

Le prototype est **GO** pour une intégration ultérieure optionnelle :

1. les trois scrapers fonctionnent sans Docker, PostgreSQL, Redis/Fred, SQLx
   ni `AppState` ;
2. aucun listener réseau n'est créé ;
3. le binaire fait 7,6 Mio et démarre en 14 ms à chaud ;
4. le worker gère plusieurs requêtes, les timeouts, l'arrêt propre et les
   erreurs de processus.

La réserve est explicite : le premier parsing charge PTT et fait monter le RSS
à environ 71 Mio. Le worker doit donc rester **lazy et optionnel**, pas
résident en permanence. Si le budget mémoire impose moins de ~40 Mio, il
faudra remplacer PTT par un parseur ciblé, ce qui serait un portage, pas une
réutilisation directe.

## A2 — intégration DowFlow

- `dowflow_extension/worker/broker.py` : superviseur JSON-lines, démarrage lazy,
  une seule instance, timeout, redémarrage borné, arrêt après inactivité,
  stderr assaini, aucun secret dans les logs.
- `dowflow_extension/engines/local_sources.py` : `LocalSourceEngine`, participant
  normal de `UnifiedSearch` ; Torrentio, Zilean (titre + saison/épisode, jamais
  de lookup hash) et Torznab ; erreurs par source ; conversion vers le modèle
  de flux existant.
- `dowflow_extension/delivery/config.py` : section `engines.local_sources`
  persistée, tout désactivé par défaut.
- Le worker ne crée aucun port ; il n'est lancé qu'à la première recherche
  d'une source Rust activée et s'arrête avec DowFlow.
