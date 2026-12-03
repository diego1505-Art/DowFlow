# A3 — Intégration Prowlarr et Jackett

## 1. Résumé

Prowlarr et Jackett sont maintenant utilisables comme **indexeurs Torznab
multiples** dans DowFlow. Ils passent par le moteur existant :

`UnifiedSearch` → `LocalSourceEngine` → `SourceBroker` → worker Rust →
connecteur Torznab.

Aucun second moteur de recherche, aucun port public supplémentaire et aucun
démarrage automatique de Prowlarr ou Jackett n'ont été ajoutés.

## 2. Architecture avant / après

### Avant A3

```text
LocalSourcesConfig
  torznab_enabled / torznab_url / torznab_name / torznab_categories
                    │
                    ▼
LocalSourceEngine._payload()
  un seul {"endpoint": {...}}
                    │
                    ▼
worker Rust : torznab::scrape(&[endpoint])
                    │
                    ▼
une seule source "torznab" dans source_statuses
```

- Un seul endpoint Torznab par configuration.
- Le worker savait scraper plusieurs endpoints, mais le protocole Python ne lui
  en envoyait qu'un.
- Recherche des sources séquentielle côté Python.
- Aucune route API ni interface dédiée aux indexeurs.
- L'URL publique `/api/config` pouvait réexposer une clé présente dans
  `torznab_url`.

### Après A3

```text
LocalSourcesConfig
  torznab_indexers : tuple[TorznabIndexerConfig, ...]
    id, name, provider (prowlarr/jackett/torznab), url, api_key,
    enabled, categories, timeout
                    │
                    ▼
LocalSourceEngine
  une requête "torznab" avec {"endpoints": [...]}
                    │
                    ▼
SourceBroker (processus Rust existant, stdin/stdout)
                    │
                    ▼
torznab::scrape_report()
  tokio::spawn par endpoint, timeout par endpoint
  → flux agrégés + un résultat par indexeur
                    │
                    ▼
normalize_streams + UnifiedSearch (déduplication A2.2, ranking inchangé)
```

- Chaque indexeur possède son identifiant stable, son activation, son URL, sa
  clé, ses catégories et son timeout.
- Les endpoints sont interrogés **en parallèle** par le worker Rust.
- Un indexeur en erreur ne supprime pas les résultats des autres.
- Les statuts sont visibles par indexeur (`torznab:<id>`) et le statut agrégé
  `torznab` reste disponible pour la compatibilité A2.2.
- La compatibilité avec l'ancienne configuration mono-indexeur est conservée :
  les champs `torznab_enabled`, `torznab_url`, `torznab_name` et
  `torznab_categories` sont encore lus et migrés à la première écriture API.
- Aucun processus Prowlarr/Jackett n'est lancé : seuls leurs endpoints HTTP
  configurés sont appelés depuis le worker local.

## 3. Fichiers

### Créés

- `test/test_a3_torznab_indexers.py` — configuration, moteur, pipeline,
  API, persistance et secrets.
- `test/test_a3_torznab_integration.py` — worker Rust réel contre deux serveurs
  Torznab HTTP simulés (Prowlarr et Jackett).
- `docs/A3-PROWLARR-JACKETT.md` — ce rapport.

### Modifiés

- `dowflow_extension/delivery/config.py`
  - `TorznabIndexerConfig`.
  - `LocalSourcesConfig.torznab_indexers` et
    `effective_torznab_indexers`.
  - séparation URL/clé API, `redact_url`, `split_torznab_url`.
  - conservation des champs historiques.
- `dowflow_extension/delivery/__init__.py` — exports.
- `dowflow_extension/engines/local_sources.py`
  - un seul moteur, mais plusieurs jobs/indexeurs ;
  - payload `endpoints` et compatibilité `endpoint` ;
  - statuts par indexeur, agrégation, `probe_indexer()` ;
  - timeouts par indexeur et messages expurgés.
- `dowflow_extension/app.py`
  - routes `/api/indexers` (CRUD, activation, test, diagnostic) ;
  - section « Indexeurs Torznab — Prowlarr et Jackett » dans `/configure` ;
  - sauvegarde atomique et backup existants réutilisés.
- `dowflow_extension/worker/broker.py`
  - `redact()` couvre aussi les secrets JSON, pas seulement les query strings.
- `tools/mediafusion_worker/src/models.rs` — timeout par endpoint.
- `tools/mediafusion_worker/src/protocol.rs`
  - `endpoints` multiple, `indexers` dans la réponse ;
  - conservation du champ `endpoint` seul.
- `tools/mediafusion_worker/src/scrapers/mod.rs`
  - `ScrapeIndexer`, résultats par endpoint.
- `tools/mediafusion_worker/src/scrapers/torznab.rs`
  - `scrape_report()` concurrent, timeout par endpoint, `scrape()` conservé.

Aucun fichier de données utilisateur (`film-library.json`, bases SQLite,
configuration réelle) n'a été modifié par les tests : tous utilisent `tmp_path`.

## 4. API

Routes ajoutées sur le serveur central existant uniquement :

| Méthode | Route | Rôle |
|---|---|---|
| GET | `/api/indexers` | liste, activation, dernier statut/diagnostic |
| GET | `/api/indexers/{id}` | détail d'un indexeur |
| POST | `/api/indexers` | ajout |
| POST | `/api/indexers/{id}` | modification |
| POST | `/api/indexers/{id}/enabled` | activation/désactivation |
| POST | `/api/indexers/{id}/test` | test de connexion réel via le worker |
| DELETE | `/api/indexers/{id}` | suppression |

Les écritures vérifient l'origine comme les routes existantes. Chaque écriture
utilise `save_extension_config()` : écriture atomique, permissions `0600` et
backup horodaté.

L'interface existante `/configure` a été étendue avec une table et un
formulaire d'indexeur. Elle permet d'ajouter, modifier, activer/désactiver,
tester et supprimer un indexeur, et affiche son dernier statut et son dernier
diagnostic.

## 5. Sécurité des clés API

- Une URL Prowlarr/Jackett de la forme `.../api?apikey=secret` est découpée :
  la clé est stockée dans `api_key`, l'URL stockée ne la contient plus.
- `endpoint_url()` ne reconstruit la clé qu'au moment de l'appel au worker.
- Les réponses publiques (`/api/config`, `/api/indexers`, `/health`) n'exposent
  que `api_key_configured` et une URL expurgée.
- Les messages d'erreur, les statuts et les queues stderr du worker passent par
  `redact()` (`apikey=***`, `"api_key":"***"`).
- Les tests vérifient l'absence des clés dans les réponses API, les statuts,
  `/health`, `/api/config` et les logs capturés.
- Limite assumée : le fichier de configuration local stocke encore les secrets
  en clair, comme les clés WAStream/LooStream/Debrid existantes, mais avec
  permissions `0600`. Aucun keychain OS ni chiffrement au repos n'a été ajouté
  dans A3.

## 6. Tests

### Résultats

```text
Python : 400 passed, 1 skipped, 2 warnings, 11 subtests passed
Rust   : 38 passed (binaire) + 6 passed (intégration)
Build  : cargo build --release réussi
```

### A3 dédié (21 tests)

`test/test_a3_torznab_indexers.py` (15 tests) :

1. persistance de plusieurs indexeurs et découpage des clés ;
2. extraction d'une clé intégrée à l'URL ;
3. Prowlarr simulé avec une requête multi-endpoints ;
4. Jackett simulé et déduplication du même infohash ;
5. panne d'un indexeur, conservation des résultats de l'autre ;
6. HTTP 404 et 500 par indexeur ;
7. timeout isolé ;
8. mauvaise clé API (401) isolée et non divulguée ;
9. XML malformé isolé ;
10. indexeur désactivé non interrogé ;
11. passage par `UnifiedSearch` et statuts par indexeur ;
12. CRUD API, activation, redémarrage de l'application et persistance ;
13. test de connexion API et absence de fuite dans les logs ;
14. dernier statut/diagnostic exposé par l'API après une recherche ;
15. présence de la gestion des indexeurs dans `/configure`.

`test/test_a3_torznab_integration.py` (6 tests, worker Rust réel) :

1. Prowlarr + Jackett réels simulés, deux endpoints interrogés, déduplication ;
2. un indexeur 500, l'autre sain ;
3. mauvaise clé 401 sur un seul indexeur ;
4. timeout d'un indexeur lent ;
5. endpoint inaccessible (connexion coupée) ;
6. XML malformé sans perte des résultats sains.

Les tests Rust existants couvrent aussi les réponses HTTP 404/500 et le parseur
XML Torznab (CDATA, hash invalide, XML tronqué).

### Portée des tests « réels »

Aucune instance Prowlarr (port 9696) ni Jackett (port 9117) n'était disponible
sur cette machine : les deux ports étaient fermés. Les tests d'intégration
utilisent donc de vrais serveurs HTTP locaux qui servent le format Torznab et
le **vrai binaire Rust**. Ce n'est pas un test contre une installation réelle
de Prowlarr/Jackett ; c'est la limite restante explicite d'A3.

## 7. Limites restantes

- Validation contre une vraie instance Prowlarr/Jackett non effectuée (absente
  de la machine).
- Les derniers statuts/diagnostics sont conservés en mémoire : après
  redémarrage, la configuration est rechargée mais un indexeur doit être
  testé/recherché de nouveau pour afficher son dernier statut. La persistance
  demandée porte sur la configuration, qui est bien persistante.
- Le fichier de configuration local contient les clés en clair avec permissions
  `0600` (voir section 5).
- Le worker Rust sérialise les requêtes entre sources (`torrentio`, `zilean`,
  Torznab), mais les indexeurs Torznab d'une même requête sont bien exécutés en
  parallèle.
- Aucun test de charge avec un très grand nombre d'indexeurs n'a été ajouté.

## 8. Décision A4

**GO pour A4.**

Les critères A3 sont couverts : configuration multi-indexeurs persistante,
activation/désactivation, test et diagnostic individuels, erreurs et timeouts
isolés, résultats dans le pipeline existant, déduplication A2.2, aucun nouveau
port, tests existants verts et données utilisateur intactes.

La seule réserve est l'absence de Prowlarr/Jackett réellement installé sur cette
machine ; elle devra être levée lors d'une validation manuelle si une instance
est disponible.
