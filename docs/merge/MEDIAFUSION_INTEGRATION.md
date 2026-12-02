# MediaFusion — intégration DowFlow

> État au 2 décembre 2026 : moteur enregistré et testé sur le protocole
> Stremio ; stack local préparé ; **runtime réel non exécuté** faute de Docker,
> PostgreSQL et Redis sur cette machine.

## 1. Décision d'architecture

MediaFusion reste un **sidecar indépendant**. DowFlow ne charge pas son code
Rust dans le processus Python, ne partage ni sa base PostgreSQL ni son Redis,
et ne lui transmet pas la bibliothèque Stremio.

Le sidecar contient :

- l'API Rust `mediafusion-api` ;
- le worker Rust `mediafusion-worker` ;
- PostgreSQL 18 ;
- Redis 7.

L'image upstream est épinglée à `mhdzumair/mediafusion:6.2.0` (commit d'audit
`f01aba8bfbfe0c31ead9463e05f0a361ddc651fc`). Aucun fichier source MediaFusion
n'est recopié dans DowFlow ; la notice MIT est dans
`services/mediafusion/NOTICE`.

## 2. Fichiers ajoutés ou modifiés

| Fichier | Rôle |
|---|---|
| `dowflow_extension/engines/adapters.py` | `MediaFusionEngine`, URL avec préfixe secret conservée |
| `dowflow_extension/engines/__init__.py` | Export du moteur |
| `dowflow_extension/delivery/config.py` | `engines.mediafusion`, désactivé par défaut, port 8010 |
| `dowflow_extension/app.py` | Ligne d'état, formulaire et sauvegarde MediaFusion |
| `dowflow_extension/service_manager.py` | `ServiceSpec` opt-in qui lance Docker Compose |
| `services/mediafusion/docker-compose.yml` | API + worker + PostgreSQL + Redis, loopback 8010 |
| `services/mediafusion/.env.example` | Variables locales, sans secret réel |
| `services/mediafusion/README.md` | Démarrage, arrêt, vérification |
| `services/mediafusion/NOTICE` | Attribution MIT et version upstream |
| `scripts/check_mediafusion.py` | Sonde réelle `/health`, manifest et flux |
| `test/test_engine_integration.py` | Moteur MediaFusion dans la recherche unifiée |

## 3. Contrat réseau

| Route MediaFusion | Usage DowFlow |
|---|---|
| `GET /health` | Diagnostic du sidecar |
| `GET /manifest.json` | Manifest public, sans profil |
| `GET /{secret}/manifest.json` | Manifest d'un profil utilisateur |
| `GET /stream/movie/{imdb}.json` | Flux film |
| `GET /stream/series/{imdb}:{saison}:{épisode}.json` | Flux série |

DowFlow accepte soit `http://127.0.0.1:8010`, soit l'URL complète du manifeste
`http://127.0.0.1:8010/<secret>/manifest.json`. Le préfixe secret est conservé
pour les appels `/stream/...` ; il n'est pas journalisé et n'entre pas dans la
base DowFlow.

Ports :

- MediaFusion : **8010** (conteneur 8000, publié uniquement sur 127.0.0.1) ;
- Comet : 8000, inchangé ;
- DowFlow Extension : 8090 ;
- PostgreSQL et Redis : réseau Compose interne, non publiés sur l'hôte.

## 4. Tests exécutés

| Test | Résultat |
|---|---|
| `test_mediafusion_is_an_independent_unified_source` | Passé : 3 flux, dont 1 MediaFusion, avec WAStream cassé |
| Suite ciblée `test_engine_integration`, `test_ultimate_stability`, `test_ux_performance` | 30 passés |
| Suite Python complète après MediaFusion + Source Manager | **269 passés, 1 warning, 11 subtests** |
| Page `/configure` | 200, section MediaFusion rendue avec l'URL 8010 |
| `/api/config` | `engines.mediafusion` présent, désactivé par défaut |
| YAML Compose | Parsé : 4 services, port `127.0.0.1:8010:8000`, 2 volumes |
| `scripts/check_mediafusion.py` | **Exécuté, échec attendu** : `WinError 10061`, connexion refusée sur 8010 (sidecar non démarré) |

Le test d'intégration utilise un serveur Stremio local. Il vérifie le contrat,
pas le comportement des scrapers ou des comptes Debrid de MediaFusion.

## 5. Blocage runtime

Sur cette machine :

```text
docker      : absent
psql        : absent
redis-server: absent
```

Le stack peut donc être préparé mais pas démarré. Pour lever le blocage :

1. installer Docker Desktop avec Compose v2 ;
2. `cd services/mediafusion && cp .env.example .env` ;
3. remplacer `MEDIAFUSION_SECRET_KEY` par `openssl rand -hex 16` ;
4. `docker compose up -d` ;
5. `python scripts/check_mediafusion.py` ;
6. activer MediaFusion dans `/configure` avec `http://127.0.0.1:8010`.

Tant que ces étapes ne sont pas exécutées, l'intégration reste **préparée et
testée sur contrat**, pas validée sur flux réels.

## 6. Licence

MediaFusion est MIT. DowFlow est AGPL-3.0-only. Le sidecar est un processus
séparé ; la notice MIT et le copyright sont conservés. Voir
`third_party/licenses/MediaFusion-MIT.txt`, `docs/THIRD_PARTY_LOCK.md` et
`services/mediafusion/NOTICE`.
