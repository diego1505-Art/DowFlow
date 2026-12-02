# Audit MediaFusion

## 1. Identité

| Champ | Valeur |
|---|---|
| Dépôt | `https://github.com/mhdzumair/MediaFusion.git` |
| Commit | `f01aba8bfbfe0c31ead9463e05f0a361ddc651fc` |
| Date | 2026-10-24 |
| Version | 6.2.0 |
| Licence | MIT |
| Taille du code Rust | 330 fichiers, 160 729 lignes dans `backend/src` |
| Migrations | 45 paires `*.up.sql` / `*.down.sql` |
| Dépendances Rust verrouillées | 681 paquets dans `Cargo.lock` |
| Fichiers suivis | 1 518 |

## 2. Architecture réelle

MediaFusion n'est plus un serveur Python. Le dépôt actuel est organisé autour de deux binaires Rust :

- `mediafusion-api` : serveur HTTP Axum, manifest Stremio, catalogues, métadonnées, flux, configuration, routes admin.
- `mediafusion-worker` : scraping, imports, indexation, tâches planifiées, maintenance.

Le stockage principal est **PostgreSQL** ; **Redis** sert au cache et à la coordination. Le frontend React est séparé et peut être embarqué dans le binaire via la feature `embed-frontend`.

### Composants principaux

| Domaine | Emplacement | Rôle |
|---|---|---|
| API HTTP | `backend/src/routes/` | Manifest, catalog, meta, stream, playback, watchlist, admin |
| Scrapers | `backend/src/scrapers/` | Prowlarr, Jackett, Zilean, RSS, Torrentio, Easynews, indexeurs publics, Telegram |
| Orchestration | `backend/src/scrapers/orchestrator.rs` | Agrégation, limites, santé des sources |
| Parseurs | `backend/src/parser/` | Résolution, épisodes, langues, tri, filtres |
| Providers | `backend/src/providers/` | Sélection de fichiers torrent et usenet |
| Tâches | `backend/src/jobs/` | Scheduler, runner, handlers, métriques |
| Base | `backend/src/db/` | Modèles et requêtes SQLx |
| Cache | `backend/src/cache/` | Cache Redis et cache mémoire |
| Configuration | `backend/src/models/user_data.rs` | Préférences utilisateur, fournisseurs, tri |

### Contrat Stremio exposé

Les routes vérifiées comprennent notamment :

- `GET /manifest.json`
- `GET /catalog/{type}/{id}.json`
- `GET /meta/{type}/{id}.json`
- `GET /stream/{type}/{id}.json`
- routes de playback, de watchlist, de profils et d'administration.

Le modèle de flux contient déjà les dimensions utiles à DowFlow : nom, source, résolution, codec, qualité, release group, langues, HDR, audio, canaux, indicateurs proper/repack/extended, uploader, visibilité.

## 3. Base de données

Le schéma de base est volumineux et couvre bien plus que les flux :

- médias, titres alternatifs, genres, mots-clés, cast, crew, images, notes, bandes-annonces ;
- séries, saisons, épisodes ;
- flux, fichiers, liens audio/langue/HDR/canaux, liens média ;
- contributions, votes, suggestions, modération ;
- profils, intégrations, credentials fournisseurs ;
- catalogues, RSS, sources IPTV, Telegram ;
- files de tâches, métriques, historique de lecture.

**Décision : conserver PostgreSQL et les migrations MediaFusion.** Une copie de ces tables dans SQLite serait une régression fonctionnelle et une source de divergence. Le sidecar doit posséder sa base, avec un volume de données séparé.

## 4. Flux de recherche et de lecture

1. Le client demande un flux pour un film ou un épisode.
2. MediaFusion résout le média et interroge ses sources configurées.
3. Les résultats sont parsés, dédupliqués, filtrés et triés selon le profil.
4. Les liens sont mis en cache et, si un fournisseur Debrid est configuré, résolus en URL de lecture.
5. La réponse est rendue au format Stremio.

Points importants pour DowFlow :

- MediaFusion possède son propre cache et sa propre politique de résolution.
- Les credentials fournisseurs sont chiffrés côté MediaFusion.
- Les résultats peuvent contenir des liens directs, des magnets, des liens usenet et des liens live.
- Le worker est indispensable pour l'indexation ; l'API seule ne suffit pas à un fonctionnement complet.

## 5. Compilation et tests

### Réalisé

- `cargo metadata --no-deps` : structure et features vérifiées.
- `SQLX_OFFLINE=true cargo check --bin mediafusion-api --bin mediafusion-worker` : **succès**, 0 warning, 10 min 37 s, avec le cache SQLx du dépôt.

### Non réalisable sans services

- migrations PostgreSQL ;
- démarrage de l'API et du worker ;
- scraping réel ;
- tests d'intégration `backend/tests/` ;
- validation d'un flux réel avec un fournisseur Debrid.

### Ce que la compilation prouve

Elle prouve que le code Rust et ses dépendances se compilent dans l'environnement présent. Elle **ne prouve pas** que les scrapers fonctionnent, que les migrations s'appliquent, ni qu'un flux est lisible.

## 6. Ce qu'il faut réutiliser

| Élément | Décision | Destination DowFlow |
|---|---|---|
| Binaires `mediafusion-api` / `mediafusion-worker` | **Réutiliser nativement** | `services/mediafusion/` |
| Schéma PostgreSQL et migrations | **Réutiliser tel quel** | Base dédiée MediaFusion |
| Scrapers, parseurs, tri, filtres | **Réutiliser via l'API** | Aucun portage Python |
| Contrat Stremio | **Réutiliser** | Adaptateur `engines/mediafusion/` |
| Cache Redis | **Conserver** | Sidecar MediaFusion |
| Frontend React | **Ne pas intégrer au premier lot** | Optionnel, interface autonome |
| Routes admin | **Ne pas exposer** | Réseau local uniquement |

## 7. Frontière d'intégration recommandée

```text
DowFlow Unified Search
        │
        ▼
EngineRegistry
        │
        ▼
MediaFusionEngine (adaptateur Python)
        │  HTTP loopback, contrat Stremio
        ▼
mediafusion-api : 8010
        │
        ├── PostgreSQL dédié
        └── Redis dédié
```

L'adaptateur doit :

- vérifier `/health` avant d'ajouter le moteur à la recherche ;
- appeler le manifest et les routes Stremio avec des timeouts courts ;
- normaliser les réponses vers le modèle de flux DowFlow ;
- ne jamais exposer le port MediaFusion au réseau ;
- ne pas dupliquer les credentials : ils restent dans la configuration MediaFusion ;
- remonter un état `degraded` si le worker est arrêté, sans bloquer les autres moteurs.

### Port

MediaFusion documente `STREAM_RS_PORT=8000`. Ce port est déjà utilisé par Comet dans DowFlow. La configuration du sidecar doit utiliser **8010** (ou un port libre choisi au démarrage), et non 8000/8001.

## 8. Risques

| Risque | Description | Mesure |
|---|---|---|
| Poids mémoire | PostgreSQL + Redis + worker + API | Démarrage à la demande, profil « streaming » |
| Dépendances système | TLS, ONNX optionnel, ffmpeg selon fonctions | Compiler sans `nsfw-classifier` au premier lot |
| Scrapers fragiles | Sites et indexeurs changeants | Health checks, timeouts, mode dégradé |
| Migrations | 45 migrations, schéma complexe | Sauvegarde et migration via les binaires, jamais à la main |
| Sécurité | Routes admin et credentials | Loopback, auth locale, pas d'exposition publique |
| Licence | MIT | Conserver la notice et documenter les modifications |

## 9. Verdict

MediaFusion est **le composant le plus réutilisable des trois**. Il ne faut pas le fusionner fichier par fichier dans le code Python : il faut l'intégrer comme moteur natif derrière le contrat `SearchEngine` existant, avec sa base et son worker. C'est la voie qui apporte le plus de valeur tout en gardant une frontière maintenable.
