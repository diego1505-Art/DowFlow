# A5 — Métadonnées torrent, BEP-9 et sélection de fichiers

> Date : 3 décembre 2026
> Périmètre : audit et intégration locale des métadonnées techniques MediaFusion
> dans DowFlow. Aucun commit, aucun push, aucune donnée utilisateur modifiée.
> Les phases A1 à A4, P2.5 et P2.6 restent acquises.

## 1. Verdict

**A5 est intégré localement et testé.** Le worker Rust existant sait maintenant
récupérer le dictionnaire `info` d'un torrent par BEP-9, avec découverte DHT
Mainline ou pairs explicites pour les tests. DowFlow sait parser un `.torrent`
complet (infohash, nom, trackers, fichiers, tailles, chemins, index), sélectionner
un fichier vidéo et persister la liste dans la base additive du Source Manager.
Le Streaming Server peut consommer l'index BEP-3 original comme `fileIdx`.

**Décision B1 : GO conditionnel pour le Source Manager local ; NO-GO pour
l'activation automatique de la résolution BEP-9 en production.** B1 peut
continuer sur ses fonctions locales (recherche, collections, fichiers `.torrent`,
suppression/relance) sans dépendre d'un swarm public. La résolution BEP-9 doit
rester une action explicite et ne doit pas devenir un prérequis de recherche
ou de lecture tant qu'elle n'a pas été validée sur de vrais torrents et de vrais
pairs.

## 2. Audit

### 2.1 Ce que DowFlow possédait déjà

| Zone | Fichier | Constat |
|---|---|---|
| Bencode / `.torrent` | `dowflow_extension/sources/torrents.py` | Décodeur bencode minimal, SHA-1 sur les octets exacts de `info`, extraction du nom et des trackers. Aucun fichier, aucune taille totale, aucune sélection. |
| Worker Rust | `tools/mediafusion_worker/src/` | Scrapers Torrentio, Zilean, Torznab et DMM Hashlist ; `ScrapedStream.torrent_file` existait mais n'était alimenté par aucun scraper ; aucun BEP-9. |
| SourceBroker | `dowflow_extension/worker/broker.py` | Transport JSON-lines, timeout, redémarrage et limite de ligne à 8 Mio. Aucun op de métadonnées. |
| LocalSourceEngine | `dowflow_extension/engines/local_sources.py` | Recherche uniquement ; `fileIdx` provenait de `files[].file_index` fourni par un scraper ou valait 0. |
| Stockage | `dowflow_extension/sources/store.py` | La table `source_files` et `replace_files` existaient déjà, mais l'import `.torrent` ne les utilisait pas. |
| API / UI | `app.py`, `sources/page.py` | Import magnet/hash/`.torrent`, collections, débridage, liens. Aucun bouton ni route de métadonnées. |
| Streaming Server | `http://127.0.0.1:11470/<infohash>/<fileIdx>` | Déjà compatible avec un index de fichier ; il manquait seulement une source fiable pour cet index. |

### 2.2 Ce que MediaFusion apporte réellement

Référence auditée : `mhdzumair/MediaFusion`, commit
`f01aba8bfbfe0c31ead9463e05f0a361ddc651fc`, licence MIT.

| Fichier upstream | Capacité | Décision |
|---|---|---|
| `backend/src/demagnetize.rs` (~1 042 lignes) | DHT Mainline, handshake BEP-10, pièces BEP-9 de 16 Kio, plafond metadata 16 Mio | **Idée reprise, code réduit et réécrit** dans `metadata.rs` ; pas de copie de l'état DHT/proxy upstream |
| `backend/src/scrapers/torrent_metadata.rs` | Parse `info`, fichiers `path`/`size` ; utilise `lava_torrent` et stocke en PostgreSQL | **Parsing adapté**, sans `lava_torrent` ni PostgreSQL ; plafond local plus généreux que les 2 Mio upstream |
| `backend/src/providers/file_selection.rs` | Sélection PTT saison/épisode, vidéo, plus gros fichier en secours | **Règles reprises**, avec le parseur PTT déjà présent dans le worker |
| `backend/src/db.rs`, `state.rs`, providers | SQLx, Redis, état applicatif, proxy | **Écartés** : inutiles au worker stdio local |

Capacités jugées non pertinentes pour DowFlow à ce stade : BEP-52/v2,
téléchargement du contenu, écriture disque, webseeds, proxy MediaFusion,
interface Axum, PostgreSQL, Redis. Elles n'apportent rien au besoin « associer
un infohash à une liste de fichiers et un `fileIdx` ».

### 2.3 Manques et doublons

Manques réels : liste physique des fichiers, tailles, chemins, index original,
sélection déterministe, récupération BEP-9, persistance atomique, API/UI de
résolution.

Doublons évités : le parseur bencode Python existant a été étendu, pas remplacé ;
le worker Rust existant a reçu une op supplémentaire, pas un second binaire ; le
`SourceBroker`, `LocalSourceEngine`, `SourceStore` et `UnifiedSearch` existants
sont réutilisés. Aucun second moteur de recherche ni bibliothèque Stremio n'a été
créé.

### 2.4 Licences

- MediaFusion : MIT, copyright 2023 TamilBlaster Stremio Add-on. Le texte est
  conservé dans `tools/mediafusion_worker/LICENSE-MediaFusion.txt` ; `NOTICE`,
  `SOURCE.md` et `docs/THIRD_PARTY_LOCK.md` ont été actualisés.
- Nouvelles dépendances Rust : `mainline` 7 (MIT), `futures` 0.3
  (MIT/Apache-2.0), `sha1` 0.11 (MIT/Apache-2.0).
- DowFlow reste AGPL-3.0-only. Aucun code DMM supplémentaire n'a été copié.
- Aucune notice de copyright n'a été supprimée.

## 3. Architecture retenue

```text
UnifiedSearch
  └─ LocalSourceEngine
       ├─ fetch_streams() ──> SourceBroker ──> worker Rust (scrapers A1–A4)
       └─ resolve_metadata() ─> SourceBroker ─> worker Rust (op "metadata")
                                                   └─ BEP-9 / DHT
SourceManager
  ├─ add_torrent() ──> parse_torrent_metadata() ──> SourceStore.apply_metadata()
  └─ apply_metadata() ──> validation ─────────────> SourceStore.apply_metadata()
API locale
  └─ POST /api/sources/{id}/metadata
       └─ LocalSourceEngine.resolve_metadata()
            └─ SourceManager.apply_metadata() (validation avant écriture)
```

Le flux de recherche A1–A4 n'est pas modifié. La résolution de métadonnées est
indépendante de Torrentio, Zilean, Torznab et DMM : elle ne consulte aucun de ces
connecteurs et ne fait aucun appel HTTP à un indexeur. Aucun nouveau port
d'écoute n'est créé ; le worker reste un processus stdio.

## 4. Fonctionnalités ajoutées

### 4.1 Worker Rust — `op: "metadata"`

Requête :

```json
{
  "id": "a5-1",
  "op": "metadata",
  "info_hash": "0123456789abcdef0123456789abcdef01234567",
  "season": 1,
  "episode": 2,
  "filename": "Show.S01E02.mkv",
  "file_index": 1,
  "timeout_ms": 20000
}
```

`season`, `episode`, `filename` et `file_index` sont optionnels. `peers` est
réservé aux tests locaux ; sans ce champ, le worker utilise la DHT Mainline
publique. Réponse :

```json
{
  "ok": true,
  "source": "torrent_metadata",
  "metadata": {
    "info_hash": "…",
    "name": "Show.S01.1080p",
    "total_size": 350,
    "files": [
      {"file_index": 0, "path": "Show.S01E01.mkv", "size": 100, "is_video": true}
    ],
    "selected": {
      "file_index": 0,
      "path": "Show.S01E01.mkv",
      "size": 100,
      "is_video": true,
      "reason": "season_episode"
    }
  }
}
```

Le hash du dictionnaire `info` reçu est vérifié par SHA-1 avant parsing. Les
pièces BEP-9 sont assemblées puis le hash est comparé à l'infohash demandé.

### 4.2 Parsing `.torrent` Python

`parse_torrent_metadata()` retourne `TorrentMetadata` : infohash, nom, taille
totale, trackers, `TorrentFile(index, path, size_bytes, is_video)` et magnet
reconstruit. L'index est l'index d'origine de la liste BEP-3, y compris quand
certaines entrées sont ignorées. `parse_torrent_bytes()` reste compatible et
réutilise ce parser.

L'import `.torrent` persiste maintenant les fichiers et la taille, en plus du
magnet et de l'infohash. Une réimportation du même torrent reste dédupliquée.

### 4.3 Sélection

Ordre déterministe, appliqué côté Rust et Python :

1. `file_index` explicite, seulement s'il désigne une vidéo ;
2. nom de fichier exact (insensible à la casse, basename) ;
3. `SxxEyy` ou `NxNN` correspondant à `season`/`episode` ;
4. plus grande vidéo, tie-break sur l'ordre d'origine.

Un sous-titre, un `.nfo`, un sample non vidéo ou un fichier de rangement ne peut
pas être sélectionné à la place d'une vidéo. Si aucune vidéo n'existe, la
résolution échoue explicitement.

### 4.4 Persistance et API

`SourceStore.apply_metadata()` effectue une transaction `BEGIN IMMEDIATE` :
mise à jour du nom, de la taille et des métadonnées, remplacement atomique de
`source_files`, puis relecture de la source. Une réponse incomplète, un hash
différent ou une liste vide ne modifie pas la table existante.

`POST /api/sources/{id}/metadata` accepte `season`, `episode`, `filename` et
`file_index`, appelle le worker via `LocalSourceEngine`, valide la réponse via
`SourceManager.apply_metadata`, puis renvoie la source, ses fichiers et le
fichier sélectionné. Le bouton **Fichiers** de `/sources` affiche cette liste.
`metadata` n'est pas résolu automatiquement pour chaque flux de recherche.

## 5. Fichiers créés et modifiés

| Fichier | Nature |
|---|---|
| `tools/mediafusion_worker/src/metadata.rs` | Créé : bencode borné, parse `info`, DHT, BEP-10/BEP-9, sélection, tests |
| `tools/mediafusion_worker/src/protocol.rs` | Modifié : champs `peers`/`filename`/`file_index`, réponse `metadata`, op `metadata` |
| `tools/mediafusion_worker/src/main.rs` | Modifié : module `metadata` |
| `tools/mediafusion_worker/Cargo.toml` | Modifié : `mainline`, `futures`, `sha1`, feature tokio `net` |
| `tools/mediafusion_worker/Cargo.lock` | Modifié par Cargo |
| `tools/mediafusion_worker/tests/protocol.rs` | Modifié : pair BEP-9 loopback réel, erreurs hash/pair |
| `tools/mediafusion_worker/SOURCE.md`, `NOTICE` | Modifiés : provenance et adaptation A5 |
| `dowflow_extension/sources/torrents.py` | Modifié : bencode plus strict, `TorrentMetadata`, `TorrentFile`, parser complet, sélection |
| `dowflow_extension/sources/manager.py` | Modifié : import `.torrent` avec fichiers, `apply_metadata` |
| `dowflow_extension/sources/store.py` | Modifié : `apply_metadata` atomique, factorisation `_save_files` |
| `dowflow_extension/engines/local_sources.py` | Modifié : `resolve_metadata()` indépendant des scrapers |
| `dowflow_extension/app.py` | Modifié : route `POST /api/sources/{id}/metadata` |
| `dowflow_extension/sources/page.py` | Modifié : bouton « Fichiers » et liste des fichiers |
| `dowflow_extension/sources/__init__.py` | Modifié : exports A5 |
| `test/test_a5_torrent_metadata.py` | Créé : 7 tests A5 |
| `docs/A5-TORRENT-METADATA.md` | Créé : ce rapport |
| `docs/THIRD_PARTY_LOCK.md` | Modifié : provenance, dépendances et tests A5 |

## 6. Tests

### 6.1 Résultats exécutés

| Commande | Résultat |
|---|---|
| `cargo test --manifest-path tools/mediafusion_worker/Cargo.toml` | **49 unitaires + 8 tests protocole = 57 passés** |
| `cargo build --release --manifest-path tools/mediafusion_worker/Cargo.toml` | **succès** ; binaire 11 Mio |
| `pytest test/test_a5_torrent_metadata.py -q` | **7 passés** |
| `pytest test/test_dmm_m4.py test/test_source_manager.py -q` | **15 passés, 5 subtests** (non-régression import/store) |
| `.venv/Scripts/python.exe -m pytest -q -rs` | **452 passés, 1 ignoré, 11 subtests, 2 warnings** |

Le seul test ignoré est le test live existant
`test_mediafusion_worker_integration.py:229`, désactivé sans
`DOWFLOW_LIVE_SOURCES=1`. Les warnings sont des dépréciations Starlette
préexistantes, pas des échecs.

La suite complète inclut les tests A1–A4, SourceBroker, LocalSourceEngine,
Torznab, DMM Hashlist, stricte compatibilité de la bibliothèque et API
existantes. Aucun test existant n'a été supprimé ou affaibli.

### 6.2 Couverture A5

- bencode : entiers, chaînes, listes, dictionnaires, profondeur, clés dupliquées,
  octets après la racine, longueurs invalides, entiers `01`/`-0` refusés ;
- `.torrent` : mono-fichier, multi-fichiers, index d'origine, chemins, tailles,
  total, trackers, `announce-list`, hash SHA-1 exact ;
- métadonnées absentes/invalides : `info` absent, `files` non liste, fichier sans
  taille, torrent tronqué, hash différent, aucune vidéo ;
- BEP-9 : handshake BEP-10, `ut_metadata`, pièces locales, hash final, plusieurs
  pièces (le test Python réel du worker transporte un `info` de 5000 fichiers,
  soit 19 pièces de 16 Kio) ;
- timeout/pairs indisponibles : port fermé, hash invalide, délai worker ;
- sélection : index explicite, nom exact, saison/épisode, plus grande vidéo,
  sous-titres exclus, index invalide ;
- persistance : remplacement atomique, réponse incomplète sans perte de la liste
  précédente, import `.torrent` avec fichiers, déduplication ;
- API : route testée avec un faux moteur synchrone, validation du payload et
  relecture de la source ; le bouton UI n'a pas été cliqué ;
- worker réel : `SourceBroker` → binaire release → pair BEP-9 loopback, sans DHT.

### 6.3 Ce qui est simulé et ce qui est réel

| Élément | Niveau |
|---|---|
| Bencode, parsing, sélection | Tests unitaires réels, données synthétiques |
| Pair BEP-9 | **Réel** sur loopback : socket TCP, handshake, messages BEP-10/BEP-9 ; ce n'est pas un swarm public |
| Worker Rust | **Réel** : binaire release lancé par `SourceBroker`, réponses JSON-lines réelles |
| `.torrent` | Fixtures locales synthétiques, pas de torrent public téléchargé |
| DHT Mainline | **Non validée** sur le réseau public dans cette phase |
| Pairs réels | **Non validés** ; aucun torrent public, aucun vrai pair |
| Streaming Server | **Non exercé** ; l'index est compatible mais aucune lecture n'a été lancée |
| UI | Route testée ; **bouton non cliqué, aucune revue visuelle navigateur** |

Aucun test avec un pair local ne doit être présenté comme une validation d'un
torrent public. La DHT et les vrais pairs restent la principale incertitude.

## 7. Mesures

Mesures effectuées sur la machine de développement Windows, avec le binaire
release et des fichiers temporaires. `tracemalloc` mesure le pic Python alloué
pendant l'opération ; le RSS est celui du processus worker.

| Scénario | Résultat |
|---|---|
| Parse `.torrent` 100 fichiers (6 233 octets) | 3,29 ms ; pic Python 65,9 Kio |
| Parse `.torrent` 5 000 fichiers (309 134 octets) | 305,0 ms ; pic Python 3 489 Kio |
| Persistance SQLite de 5 000 fichiers | 37,54 ms ; pic Python 947 Kio ; base 471 040 octets |
| Worker release, métadonnées 5 000 fichiers / 19 pièces | 531,6 ms ; RSS 6 916 → 71 040 Kio (+64 124 Kio) |
| Binaire release | 11 Mio |

Le coût de 64 Mio de RSS pour une réponse de 5 000 fichiers est le point le plus
élevé mesuré ; il reste borné par les plafonds (16 Mio de metadata, 5 000
fichiers) mais doit être surveillé si le plafond de fichiers est augmenté. Le
worker est lancé à la demande et libéré après `idle_timeout` (300 s par défaut).

## 8. Limites restantes

1. **DHT réelle non validée** : aucune requête Mainline n'a été exécutée contre
   le réseau public dans cette phase ; le chemin DHT est compilé et revu, mais
   seuls les pairs explicites ont été exercés.
2. **Aucun torrent public réel** : les fixtures sont synthétiques. Les torrents
   privés, sans pairs DHT ou avec trackers privés peuvent échouer.
3. **Pas de trackers** : le worker ne contacte pas `announce` ; il dépend de la
   DHT ou de pairs explicites. Les torrents privés ne sont donc pas couverts.
4. **Pas de BEP-52/v2** : seul le dictionnaire v1 `info` est accepté.
5. **Pas de cache de métadonnées** : chaque appel explicite relance une
   résolution ; le coût réseau n'est pas mutualisé entre sources.
6. **Pas de résolution automatique dans la recherche** : les flux existants
   gardent leur `fileIdx` de scraper tant que l'utilisateur n'a pas demandé les
   métadonnées. C'est volontaire pour ne pas transformer chaque recherche en
   swarm.
7. **Streaming Server non testé** : l'index BEP-3 est compatible, mais aucune
   lecture réelle via `11470` n'a été effectuée.
8. **UI non inspectée visuellement** : le bouton et la route sont testés, pas le
   rendu navigateur.
9. **Sélection par langue/qualité non intégrée** : la sélection est basée sur
   l'index, le nom, saison/épisode et la taille, pas sur les codecs ou langues.
10. **Pas de nouveaux ports, Docker, PostgreSQL ou Redis** : conforme à la
    contrainte, mais le worker doit être distribué comme binaire optionnel.

## 9. Décision pour B1

**GO conditionnel pour B1.**

Justification : les critères B1 du document d'audit (recherche, collections,
fichiers `.torrent`, suppression/relance, tests API, déduplication, données
existantes intactes) ne dépendent pas de la DHT publique. A5 ajoute la liste de
fichiers et la sélection sans modifier `UnifiedSearch`, sans nouveau port et sans
migration destructive. Les tests A1–A4 et la suite complète restent verts.

Conditions avant d'élargir B1 :

- garder la résolution BEP-9 **explicite et optionnelle** ;
- ne pas annoncer la prise en charge des torrents publics/privés avant un test
  réel de DHT et de pairs ;
- valider une lecture réelle avec le Streaming Server sur un torrent de test
  local ;
- conserver le plafond de 16 Mio, 5 000 fichiers, 80 pairs et 8 pairs
  simultanés ;
- ne pas modifier le serveur central P2.6 sans nécessité démontrée.

**NO-GO pour B2 et pour toute activation automatique de BEP-9 en production**
tant que les points 1 à 3 ci-dessus ne sont pas validés. Aucune fonctionnalité
B1/B2 n'a été commencée dans cette phase.
