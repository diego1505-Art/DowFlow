# A4 — Intégration DMM Hashlist

> État au 3 décembre 2026. A4 est terminé techniquement et l'audit A4.1 a été
> exécuté. Aucune donnée utilisateur n'a été modifiée, aucun commit ni push n'a
> été effectué et A5 n'a pas été commencé.

## 1. Audit fonctionnel de DMM Hashlist

Source auditée : `debridmediamanager/debrid-media-manager`, commit
`8175e547adbc79b1915bbc26120213640ac78346`, version 4.0.1.

### 1.1 Ce qu'est une hash list DMM

Une hash list n'est **pas un index serveur**. C'est un document JSON :

```json
{
  "title": "Ma liste",
  "torrents": [
    {"filename": "Film.2024.1080p.mkv", "hash": "<40 hex>", "bytes": 123456}
  ]
}
```

Le document public est encodé avec `compressToEncodedURIComponent` (lz-string
URI-safe) et placé après `#` dans une URL `/hashlist#...`. DMM peut aussi
stocker une liste sous `#id=<uuid>`, dont les données sont alors servies par
`https://hashlists.debridmediamanager.com/lists/<uuid>.txt`.

Le filtrage et la recherche de la liste se font **côté client** dans DMM. Le
serveur DMM n'expose pas un endpoint « cherche ce hash dans toutes les listes ».
Les modèles Prisma `Hashlist` et `HashlistTorrent` restent internes à DMM.

### 1.2 Fonctions réellement disponibles

| Fonction DMM | Mécanisme observé | Valeur pour DowFlow |
|---|---|---|
| Lire une hash list | JSON + lz-string, fragment d'URL, page HTML, fichier stocké | Import local |
| Chercher un hash | filtrage du tableau côté client | Recherche SQLite |
| Afficher les métadonnées | titre de liste + `filename` + `bytes` | Nom, taille, titre de liste |
| Hash → IMDb | `POST /api/torrents/identify`, clé sponsor | Enrichissement optionnel |
| Hash → IMDb en masse | tables internes / service `hashImdb` | Non réutilisable publiquement |
| Hash ↔ fichiers | la hash list ne contient **qu'un filename par hash** | Un seul fichier synthétique |
| Déduplication | par infohash dans la liste et la base DMM | contrainte SQLite unique |

Fichiers DMM examinés : `src/services/hashlists.ts`,
`src/pages/api/hashlists.ts`, `src/pages/api/hashlists/names.ts`,
`src/services/mediasearch.ts`, `src/pages/hashlist.tsx`,
`src/utils/hashlistSource.ts`, `src/services/database/hashSearch.ts`,
`src/services/database/hashImdb.ts`, `src/pages/api/torrents/identify.ts`,
`src/services/mediainfo.ts`, `src/services/hash-imdb.ts`, `src/services/index.ts`,
`src/pages/api/zug/hashes-by-imdb.ts`, ainsi que les routes
`movie.ts`, `tv.ts` et `tv-seasons.ts`.

### 1.3 Différences avec DowFlow avant A4

DowFlow savait déjà importer des magnets, des hashes SHA-1 et des fichiers
`.torrent` dans son Source Manager SQLite, dédupliquer par infohash, débrider et
conserver des collections. Il ne savait pas :

- lire le format de hash list DMM (lz-string URI-safe + JSON) ;
- conserver un grand index local hash → nom/taille/titre de liste ;
- chercher un flux par hash dans `UnifiedSearch` ;
- rattacher une hash list à un identifiant IMDb sans compte DMM.

## 2. Analyse de licence

| Élément | Licence | Conclusion |
|---|---|---|
| DMM (commit audité) | **AGPL-3.0-only** | Compatible avec DowFlow AGPL-3.0-only |
| DowFlow | **AGPL-3.0-only** | Conserve sa licence, aucune relicence |
| `lz-string` (format) | Format public ; aucune dépendance ajoutée | Décodeur réécrit en Python, aucun code JS copié |
| `rusqlite` 0.32 | MIT | Compatible ; ajouté au worker Rust |
| SQLite | Domaine public | Compatible |

**Aucun fichier DMM n'a été copié.** Le décodeur lz-string et le parseur de hash
list sont des implémentations indépendantes du format. Les noms de champs
(`title`, `torrents`, `filename`, `hash`, `bytes`) sont conservés pour
l'interopérabilité. La notice DMM existante (`dowflow_extension/sources/NOTICE`)
et le texte AGPL de DowFlow restent en place ; `docs/THIRD_PARTY_LOCK.md` a été
mis à jour.

Une intégration directe du code DMM n'était pas nécessaire : elle aurait ajouté
Next.js, Prisma/MySQL et un second modèle de bibliothèque, sans apporter la
recherche serveur qui n'existe pas dans DMM.

## 3. Architecture retenue

```text
Import UI/API
  POST /api/sources/hashlist
        │
        ▼
SourceManager.parse_hashlist()          lz-string + JSON, limites, déduplication
        │
        ▼
SourceStore.import_hashlist_items()     dowflow-sources.db
  sources + source_files + dmm_hashlist (infohash unique)
  + dmm_hashlist_memberships (list_key, infohash)
        │
        │  (optionnel, clé DMM)
        ▼
POST debridmediamanager.com/api/torrents/identify
  hash → imdbId / title / year, écrit dans dmm_hashlist.imdb_id

Recherche
UnifiedSearch ──► LocalSourceEngine ──► SourceBroker ──► worker Rust
                                                           │
                                                           ▼
                                              dmm_hashlist.rs (lecture seule)
                                              SELECT ... WHERE infohash/imdb_id
```

- `UnifiedSearch`, `SourceBroker`, le protocole worker et la bibliothèque
  Stremio Core ne sont pas remplacés.
- La hash list est importée dans la base **additive** `dowflow-sources.db`,
  jamais dans `dowflow.db`, `film-library.json` ou la base de fiabilité.
- Le worker Rust ouvre SQLite en `SQLITE_OPEN_READ_ONLY`.
- Aucun PostgreSQL, Redis, Docker ou nouveau port public.
- DMM est une source optionnelle : si elle est désactivée, absente ou en erreur,
  Torrentio, Zilean et Torznab continuent normalement.

## 4. Fonctionnalités réellement intégrées

1. **Import** d'un fragment lz-string, d'un JSON, d'une URL `/hashlist#...` ou
   d'une page HTML dont l'iframe contient le fragment.
2. **Validation** : SHA-1 40 hexadécimaux, hash dégénérés rejetés, noms vides
   rejetés, doublons fusionnés, 50 000 torrents et 12 Mio de payload maximum.
3. **Persistance SQLite** : table `dmm_hashlist` (infohash, filename, bytes,
   list_title, source_url, imdb_id, title, year, season, episode, dates) +
   lignes dans `sources` et `source_files` pour réutiliser collections et
   débridage. Déduplication par clé primaire infohash.
4. **Recherche par hash** : `hash:<40 hex>` dans `UnifiedSearch`, lue par le
   vrai worker Rust.
5. **Recherche par IMDb** : après enrichissement optionnel, `tt...` est résolu
   par le worker dans `dmm_hashlist.imdb_id`.
6. **Métadonnées** : le worker réutilise le parseur de titres existant
   (`parser::parse_title`) pour le nom, la résolution, la qualité, le codec, les
   langues, les saisons/épisodes ; la taille vient de `bytes`.
7. **Hash ↔ fichier** : un fichier synthétique d'index `0`, nommé comme la hash
   list. C'est la limite du format DMM, qui ne fournit pas la liste des fichiers.
8. **Déduplication** avec les autres sources par infohash dans
   `normalize_streams` / `UnifiedSearch`.
9. **Enrichissement IMDb optionnel** : `POST /api/torrents/identify` par lots de
   500, avec timeout, erreurs distinctes (`auth`, `rate_limit`, `timeout`,
   `network_error`, `http_error`, `invalid_response`) et sans perdre les hashes
   déjà importés si l'appel échoue.
10. **API locale** : `POST /api/sources/hashlist`,
    `POST /api/sources/hashlist/identify`,
    `GET /api/sources/hashlist/search?hash=...&imdb_id=...`.
11. **UI** : carte « Hash lists DMM » dans `/sources` (import, clé optionnelle,
    activation, identification IMDb) et statistiques dans l'état.
12. **Robustesse** : désactivation explicite, statut `disabled`, `empty`
    distinct d'une erreur, timeout worker, base absente (`missing_config`),
    base corrompue (`invalid_response`), isolation des erreurs par source.

## 4.1 Audit A4.1 et corrections

L'audit A4.1 a vérifié les quatre points avant A5. Deux défauts réels ont été
corrigés sans reconstruire l'architecture :

- **cycle de vie** : un réimport modifié ne retirait pas les hashes disparus et
  la suppression d'une source laissait son hash dans `dmm_hashlist`. Le schéma
  additif v3 ajoute `dmm_hashlist_memberships` ; une liste est identifiée par
  son URL sans fragment, sinon par son titre. Une suppression ne retire un hash
  que lorsque plus aucune liste ne le possède. Une migration depuis le schéma
  A4 crée une sauvegarde SQLite vérifiée (`sources.db.bak-a41-…`) avant d'ajouter
  la table ; un dossier sans ancienne table n'est pas copié inutilement.
- **permissions** : les permissions du fichier de configuration sont limitées
  au propriétaire avant remplacement, et la sauvegarde horodatée est limitée de
  la même manière. Sur Windows, `chmod` ne protège pas les ACL : `icacls` retire
  l'héritage et accorde le contrôle au compte courant. Sur POSIX, le mode reste
  `0600`.

L'import reste **strictement local** : `POST /api/sources/hashlist` ne fait
aucune résolution DNS ni requête HTTP, y compris pour une URL `localhost`,
privée, link-local, une redirection ou une page HTML. Les listes `#id=<uuid>`
ne sont pas téléchargées : l'API renvoie l'URL à récupérer. Seul
`/api/sources/hashlist/identify` est un appel réseau, explicite et opt-in, avec
la clé DMM en en-tête, sans redirection ni proxy d'environnement.

Les limites sont appliquées avant le décodage : corps JSON de l'import borné à
16 Mio (12 Mio de texte utile), payload décodé à 64 Mio, 50 000 torrents et
8 Mio de noms. Le worker Rust ouvre SQLite en lecture seule, avec
`PRAGMA query_only=ON` et un `busy_timeout` de 5 s ; WAL permet la lecture
pendant une transaction d'écriture Python.

## 5. Fichiers

### Créés

- `dowflow_extension/sources/lzstring.py` — décodeur lz-string URI-safe
  indépendant, limites de taille.
- `dowflow_extension/sources/hashlists.py` — modèles `Hashlist` /
  `HashlistTorrent`, parseur, extraction URL/HTML/JSON, URL de liste stockée,
  limites et déduplication.
- `tools/mediafusion_worker/src/scrapers/dmm_hashlist.rs` — lecture SQLite en
  lecture seule, validation, conversion en flux, tests unitaires.
- `test/test_a4_dmm_hashlist.py` — 33 tests A4/A4.1.
- `docs/A4-DMM-HASHLIST.md` — ce rapport.

### Modifiés

- `dowflow_extension/sources/store.py` — schéma v3, tables `dmm_hashlist` et
  `dmm_hashlist_memberships`, import atomique/idempotent, remplacement et
  suppression de listes, recherche hash/IMDb, identité IMDb, statistiques,
  sauvegarde vérifiée avant migration.
- `dowflow_extension/sources/manager.py` — cache TTL, import, identification
  optionnelle, recherche, erreurs dédiées.
- `dowflow_extension/sources/__init__.py` — exports.
- `dowflow_extension/delivery/config.py` — `dmm_api_key`, `dmm_api_url`,
  `dmm_timeout`, `dmm_hashlist_enabled`, `dmm_hashlist_db`.
- `dowflow_extension/engines/local_sources.py` — source `dmm_hashlist`,
  identifiants `hash:`, payload `db_path`/`info_hash`, statuts, health.
- `dowflow_extension/engines/registry.py` — injection du chemin SQLite.
- `dowflow_extension/app.py` — routes hash list (import, recherche, listes,
  suppression, identification), limite de corps, mapping d'erreurs, injection du
  chemin aux deux constructions du registre.
- `dowflow_extension/sources/page.py` — carte d'import, sélection/suppression des
  listes et identification.
- `dowflow_extension/delivery/config.py` — permissions propriétaire du fichier
  de configuration et de sa sauvegarde.
- `tools/mediafusion_worker/src/scrapers/dmm_hashlist.rs` — lecture seule avec
  `query_only` et `busy_timeout`.
- `tools/mediafusion_worker/Cargo.toml` — `rusqlite` 0.32 (`bundled`).
- `tools/mediafusion_worker/Cargo.lock` — résolution des dépendances.
- `tools/mediafusion_worker/src/protocol.rs` — `db_path`, routage
  `dmm_hashlist`.
- `tools/mediafusion_worker/src/scrapers/mod.rs` — module DMM.
- `docs/THIRD_PARTY_LOCK.md` — licence, dépendance et journal A4.

## 6. Tests exécutés

Commandes :

```bash
.venv/Scripts/python.exe -m pytest -q test/test_a4_dmm_hashlist.py
.venv/Scripts/python.exe -m pytest -q
cd tools/mediafusion_worker && cargo test --release
cd tools/mediafusion_worker && cargo build --release
```

Résultats au 3 décembre 2026 :

| Vérification | Résultat |
|---|---|
| A4/A4.1 dédié | **33 passés**, 1 warning |
| Suite Python complète | **445 passés, 1 ignoré**, 2 warnings, 11 subtests |
| Rust unitaire | **42 passés** |
| Rust intégration protocole | **6 passés** |
| Build release | **réussi** |

Les 33 tests A4/A4.1 couvrent : décodage lz-string, JSON/URL/page, doublons et
hash invalides, liste stockée, JSON malformé, import idempotent, persistance
après réouverture, réimport modifié, suppression de liste/source, doublons
inter-listes, migration v2 → v3 avec sauvegarde vérifiée, recherche hash/IMDb,
identification mockée (succès, 401, 429, 500, JSON invalide, timeout),
expiration TTL, worker réel hash trouvé/absent/invalide, lecture pendant une
transaction d'écriture, base absente, base corrompue, DMM désactivé, panne DMM
isolée de Torrentio, déduplication et passage par `UnifiedSearch`, limites de
corps/parseur, absence de réseau à l'import, absence de clé dans l'API/l'UI et
permissions de la configuration/sauvegarde, API et présence de l'UI.

La suite complète couvre A1, A2 et A3 ; aucune régression n'a été observée.

## 7. Limites restantes

- Une hash list DMM ne contient **qu'un filename par hash**, pas la liste des
  fichiers. DowFlow expose donc un fichier d'index `0`. La correspondance
  hash ↔ plusieurs fichiers n'est pas possible avec ce format seul.
- Les listes `#id=<uuid>` ne sont pas téléchargées automatiquement : le parseur
  renvoie l'URL `hashlists.debridmediamanager.com/lists/<uuid>.txt` et l'utilisateur
  importe son contenu. Aucun appel réseau implicite vers DMM n'est fait à
  l'import.
- L'identification IMDb nécessite une clé sponsor DMM. Sans clé, la recherche
  par hash fonctionne, mais la recherche par `tt...` reste vide pour ces hashes.
- Aucun test contre le vrai endpoint DMM n'a été possible sans clé/compte : le
  contrat est testé avec `httpx.MockTransport`. Le vrai worker Rust est utilisé
  pour la partie locale.
- Les réponses DMM et le format de hash list peuvent évoluer ; un changement
  casserait l'import avec une erreur explicite, pas un résultat vide silencieux.
- La recherche par titre n'est pas ajoutée : seuls le hash exact et l'IMDb mappé
  sont indexés.
- Le cache de parsing est en mémoire (2 listes, TTL 300 s) et disparaît au
  redémarrage ; les données importées, elles, persistent dans SQLite.
- Le worker traite les requêtes de sources de façon sérialisée par le broker ;
  DMM est une lecture SQLite locale rapide, mais elle n'est pas un moteur
  concurrent séparé.
- Le test « plusieurs sources en parallèle » utilise le moteur et un broker
  simulé pour vérifier l'isolation et la déduplication ; aucun test de charge
  réel DMM + Torrentio simultanés n'a été exécuté.
- L'interface `/sources` n'a pas été inspectée visuellement dans un navigateur ;
  sa présence et ses routes sont couvertes par le test API.
- Une liste sans URL et sans titre ne peut pas être identifiée de façon stable
  entre deux versions modifiées : elle est alors identifiée par le hash de son
  contenu, et une nouvelle version devient une nouvelle liste. Une liste dont
  le titre change sans URL stable reste aussi une nouvelle liste.
- Le test de concurrence utilise une transaction SQLite `BEGIN IMMEDIATE`
  représentative du verrou d'import, pas un import de 50 000 lignes en parallèle
  avec une charge DMM réelle.

## 8. Mémoire et stockage

| Élément | Limite / consommation |
|---|---|
| Corps HTTP d'import | 16 Mio maximum (12 Mio de texte utile) |
| Payload lz-string décodé | 64 Mio maximum |
| Torrents par liste | 50 000 maximum |
| Total des noms de fichiers | 8 Mio de caractères maximum |
| Cache de listes parsées | 2 listes, TTL 300 s |
| Cache métadonnées IMDb | 600 s, déjà existant |
| Lot d'identification DMM | 500 hashes par requête |
| Lecture worker | 200 lignes maximum par recherche |
| SQLite | environ 0,5–1 Ko par ligne selon le nom ; 50 000 lignes ≈ 25–50 Mo avec index, WAL inclus |
| Processus supplémentaires | aucun ; le worker Rust existant est réutilisé |
| Ports supplémentaires | aucun |
| Binaire worker release | 9,3 Mio (`mediafusion-worker.exe`, SQLite embarqué) |

Le pic d'import reste borné par le corps HTTP (16 Mio), le payload texte
(12 Mio), le décodage (64 Mio) et le nombre de lignes (50 000). L'import écrit
par lots dans une transaction `BEGIN IMMEDIATE` ; le worker ne charge que les
lignes demandées. La migration v3 fait une sauvegarde SQLite vérifiée de la base
existante avant d'ajouter la table d'appartenance.

## 9. Décision pour A5

**GO technique pour A5.**

A4 et A4.1 sont intégrés dans l'architecture existante, testés avec le vrai
worker Rust, sans nouvelle dépendance serveur obligatoire et sans nouveau port.
La migration additive des données de liste est précédée d'une sauvegarde
vérifiée ; les opérations d'import/suppression restent locales. Les erreurs DMM
sont isolées et la source est désactivable.

Le cycle de vie est couvert : réimport idempotent, remplacement des entrées
obsolètes, suppression de liste ou de source, doublons inter-listes et
redémarrage. La clé DMM n'apparaît pas dans les réponses publiques, les erreurs
ou l'UI ; la configuration et ses sauvegardes sont limitées au propriétaire.

**Limites de validation :** aucun appel au véritable service DMM n'a été
exécuté (pas de clé sponsor) ; les contrats HTTP sont couverts par
`httpx.MockTransport`. L'interface `/sources` a été vérifiée par ses routes et
la syntaxe de son script, pas visuellement. Le test de concurrence utilise une
transaction d'écriture représentative, pas une charge réelle de 50 000 lignes
avec DMM.

**Réserve déjà connue, indépendante d'A4 :** la distribution publique de
l'édition qui embarque `desktop/liner/` reste bloquée par sa licence
non-commerciale (voir `docs/THIRD_PARTY_LOCK.md` §2.4). A5 peut être préparé,
mais un packaging EXE publiquement distribuable nécessite toujours la
clarification Liner ou le remplacement du shell. Cette réserve ne remet pas en
cause l'intégration DMM Hashlist elle-même.
