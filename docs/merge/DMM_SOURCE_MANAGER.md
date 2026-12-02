# DMM — Source Manager natif DowFlow

> État au 2 décembre 2026 : import, déduplication, collections, stockage SQLite
> et trois providers Debrid sont **exécutés et testés sur réponses simulées**.
> Aucun compte Debrid réel n'est disponible sur cette machine, donc aucun appel
> réel à Real-Debrid, AllDebrid ou TorBox n'a été effectué.

## 1. Décision d'architecture

DowFlow n'embarque pas le serveur Next.js DMM ni son schéma Prisma/MySQL. Il
reprend les comportements utiles dans un module Python léger, activable, et
conserve son propre stockage :

```text
dowflow_extension/sources/
├── torrents.py   parsing magnets/hashes (adapté de DMM)
├── store.py      SQLite additif : sources, fichiers, collections, liens
├── providers.py  Real-Debrid / AllDebrid / TorBox (adapté de DMM)
├── manager.py    orchestration, déduplication, résolution
└── page.py       interface locale /sources
```

Le Source Manager est désactivé par défaut. Il ne crée sa base et n'appelle un
provider qu'après activation et import/résolution explicites. Aucun compte DMM,
aucun MySQL et aucun processus supplémentaire ne sont requis.

## 2. Provenance du code

Source auditée : `https://github.com/debridmediamanager/debrid-media-manager`,
commit `8175e547adbc79b1915bbc26120213640ac78346`, version 4.0.1,
**AGPL-3.0-only**.

| Code DMM | Adaptation DowFlow | Nature |
|---|---|---|
| `src/utils/extractHashes.ts` | `sources/torrents.py` | Traduction Python : regex magnet, BTIH hex/base32, conservation de `dn`/`tr`, déduplication |
| `src/services/realDebrid.ts` | `sources/providers.py` | Flux minimal addMagnet → selectFiles → info → unrestrict |
| `src/services/allDebrid.ts` | `sources/providers.py` | Flux v4.1 upload → status → flatten des fichiers → unlock |
| `src/services/torbox.ts` | `sources/providers.py` | Flux createtorrent → mylist → requestdl |

Les couches DMM non reprises : UI Next.js, Prisma/MySQL, service worker, proxy
d'observabilité, limites de débit complètes, addons Cast, import de bibliothèques
externes, comptes multi-utilisateurs.

La notice `dowflow_extension/sources/NOTICE` conserve l'URL, le commit, la
version, la licence et le copyright des contributeurs DMM. DowFlow est
AGPL-3.0-only ; le texte de licence est dans `LICENSE`.

## 3. Stockage

Base par défaut : `dowflow-sources.db`, à côté de `dowflow.db` (ou
`$DOWFLOW_SOURCES_DB`). Elle est distincte de `dowflow.db`, de
`dowflow-reliability.db` et de `film-library.json` ; aucune migration de ces
fichiers n'est exécutée.

| Table | Rôle | Clé de déduplication |
|---|---|---|
| `sources` | magnet, nom, taille, provider, dates | `infohash` unique |
| `source_files` | fichiers vidéo/non-vidéo et tailles | `(source_id, file_index)` |
| `collections` | nom et description | nom insensible à la casse |
| `collection_sources` | appartenance d'une source | `(collection_id, source_id)` |
| `debrid_links` | URL débridées temporaires | `(source_id, provider, file_index)` |

Un import qui répète un hash existant renvoie `created: false` et ne crée pas de
seconde source. Les métadonnées déjà présentes ne sont pas écrasées.

## 4. API locale

Toutes les routes sont servies par l'addon loopback existant (8090).

| Méthode | Route | Rôle |
|---|---|---|
| GET | `/api/sources/status` | état, provider, statistiques |
| GET | `/api/sources?q=&collection_id=` | liste filtrée |
| POST | `/api/sources` | import `{"text": "...magnet/hash...", "provider": "..."}` |
| POST | `/api/sources/torrent` | import binaire `.torrent` (`application/x-bittorrent`) |
| GET | `/api/sources/{id}` | fichiers et liens |
| DELETE | `/api/sources/{id}` | suppression en cascade |
| POST | `/api/sources/{id}/resolve` | débridage, écrit fichiers et liens |
| GET | `/api/sources/{id}/links` | liens débridés locaux |
| GET/POST | `/api/collections` | liste/création |
| POST | `/api/collections/{id}/sources` | ajout d'une source |
| DELETE | `/api/collections/{id}/sources/{sid}` | retrait |
| DELETE | `/api/collections/{id}` | suppression de la collection |
| GET | `/sources` | interface locale |

Les mutations vérifient l'origine (`Origin`) ; les lectures sensibles aussi, pour
qu'une page web tierce ne puisse pas lire les URL débridées via CORS. Les clés
sont stockées dans la configuration locale et ne figurent jamais dans les
réponses publiques (`*_configured` seulement).

## 5. Activation

1. Ouvrir `http://127.0.0.1:8090/configure`.
2. Dans **Source Manager DMM**, choisir le provider et coller une clé.
3. Activer **Source Manager local**, enregistrer.
4. Ouvrir `http://127.0.0.1:8090/sources`.
5. Importer un magnet/hash, puis **Débrider** pour obtenir les liens.

Une clé peut aussi être fournie par le fichier de configuration local, mais
l'interface est la voie normale. Aucun secret n'est journalisé.

## 6. Vérifications exécutées

| Vérification | Résultat |
|---|---|
| `test/test_source_manager.py` | **11 passés, 1 warning, 5 subtests** |
| Suite Python complète | **269 passés, 1 warning, 11 subtests** |
| Parsing hex/base32, conservation `dn`/`tr`, doublons | Passé |
| Déduplication SQLite, collections, suppression en cascade | Passé |
| Real-Debrid simulé : add/select/info/unrestrict | Passé |
| AllDebrid simulé : upload/status/flatten/unlock | Passé |
| TorBox simulé : create/mylist/requestdl | Passé |
| API : activation, import idempotent, redémarrage, origine refusée | Passé |
| `dowflow.db` existant après opérations | Inchangé (test explicite) |
| Page `/sources` et JavaScript inline | Page 200, `node --check` passé |
| Appels réels aux providers | **Non exécutés** (aucune clé/compte) |
| Interface `/sources` dans un navigateur | **Non testée visuellement** |

## 7. Limites et suite

- Import `.torrent` v1 pris en charge : le fichier est parsé et converti en magnet ; aucun binaire n'est envoyé au provider.
- Recherche dans les chemins de fichiers, pas seulement dans le nom de source.
- Pas de Premiumize, Debrid-Link, Offcloud, Easynews, Put.io.
- Pas de synchronisation de la bibliothèque DMM ni des addons Cast.
- Pas de reprise automatique après `409` (le client peut réessayer ; l'API
  renvoie `Retry-After`).
- Les limiteurs de débit complets de DMM ne sont pas reproduits ; DowFlow renvoie
  les erreurs `429` avec un délai.
- Aucun test avec un vrai compte : l'intégration est **prête côté code et
  contrats**, pas certifiée contre les services réels.
