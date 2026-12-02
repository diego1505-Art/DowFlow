# Docker Desktop sur Windows — procédure MediaFusion

> État au 2 décembre 2026. **Le sidecar n'a toujours pas été démarré sur cette
> machine** : WSL2 et Docker Desktop ne sont pas installés. Les faits marqués
> « vérifié » ci-dessous viennent du registre Docker Hub et du dépôt upstream
> épinglé, pas d'un runtime local. La tentative d'installation du 2 décembre
> 2026 a été refusée à l'étape d'élévation administrateur ; voir
> `M3_MEDIAFUSION_STATUS.md`.

## 1. Constat machine

| Élément | Valeur constatée |
|---|---|
| Windows | Windows 11 Home 10.0.26300, 64 bits |
| Virtualisation dans le BIOS | activée (`VirtualizationFirmwareEnabled: True`) |
| Hyperviseur Windows actif | **non** (`HypervisorPresent: False`) |
| WSL | **non installé** (`wsl --status` → « Le Sous-système Windows pour Linux n'est pas installé ») |
| Docker / Docker Compose | **absents** (`docker` introuvable) |
| Port 8010 | **refusé** (`WinError 10061`) au 2 décembre 2026 |
| Droits du processus | pas d'élévation administrateur |

La virtualisation matérielle est disponible, mais la fonctionnalité Windows
« Plateforme d'ordinateur virtuel » / « Sous-système Windows pour Linux » n'est
pas active. Docker Desktop avec conteneurs Linux ne peut donc pas démarrer.

## 2. Ce qui a été vérifié sans Docker

| Élément | Preuve |
|---|---|
| Image épinglée | `mhdzumair/mediafusion:6.2.0` existe sur Docker Hub (index OCI multi-arch) |
| Architecture `linux/amd64` | digest `sha256:b3a411f70c9237fc683a4655eb75f6cb6c05787dc0433bf4c0ed28d9bb214b01` |
| Architecture `linux/arm64` | digest `sha256:ad5420e974343b4e6e4e975a4123f88fedf284552128cc061a79b328a0656fda` |
| Commande par défaut | `/usr/local/bin/mediafusion-api` (config de l'image) |
| Port exposé | `8000/tcp` |
| Binaire worker | présent dans l'image : le Dockerfile upstream copie `mediafusion-api` **et** `mediafusion-worker` dans `/usr/local/bin/` |
| Nom du worker | `[[bin]] name = "mediafusion-worker"` dans `backend/Cargo.toml` ; l'image upstream le lance avec `command: ["/usr/local/bin/mediafusion-worker"]` |
| Variables d'environnement | `HOST_URL`, `POSTER_HOST_URL`, `CONTACT_EMAIL`, `SECRET_KEY`, `POSTGRES_URI`, `REDIS_URL`, `STREAM_RS_PORT` (compose et `.env-sample` upstream) |
| Migrations | `backend/src/migrate.rs` : `preflight()` puis `run()` ; l'API (`backend/src/main.rs`) et le worker (`backend/src/bin/worker.rs`) les appellent au démarrage |
| Désactivation possible | `MEDIAFUSION_AUTO_MIGRATE=false` sur l'API ; non utilisé par le Compose DowFlow |
| TRAWL | `TRAWL_URL` est **optionnel** (`Option<String>`). Sans lui, les indexeurs publics protégés par Cloudflare ne sont pas résolus par le pool de navigateurs ; le worker démarre quand même |
| Compose minimale upstream | API + PostgreSQL + Redis seulement ; le worker et TRAWL apparaissent dans le compose complet |
| Healthcheck | l'image contient `curl` (l'upstream l'utilise) |

Le Compose DowFlow suit donc bien le contrat upstream pour l'API et le worker.
Il n'ajoute pas de service TRAWL : c'est une limite fonctionnelle documentée,
pas un blocage de démarrage.

## 3. Installation préparée

Les commandes suivantes doivent être lancées dans un terminal **PowerShell
administrateur**. Elles ne font pas partie de la validation déjà exécutée.

```powershell
# 1) WSL2 sans distribution Linux (Docker Desktop fournit son propre moteur).
wsl --install --no-distribution
# Redémarrer Windows, puis vérifier :
wsl --status
wsl --update

# 2) Docker Desktop (winget doit être disponible).
winget install --id Docker.DockerDesktop -e --accept-package-agreements --accept-source-agreements

# 3) Démarrer Docker Desktop, accepter la licence, choisir les conteneurs Linux.
#    Vérifier depuis un nouveau terminal :
docker version
docker compose version
```

Si `winget` n'est pas disponible, utiliser l'installateur officiel :
<https://desktop.docker.com/win/main/amd64/Docker%20Desktop%20Installer.exe>.
Le paquet winget de référence observé sur cette machine était
`Docker.DockerDesktop` 4.101.0 (SHA-256
`f9b01d280c9000c0a2417d3da1aec5c40bb0d1cb43039d08d8de477807aac79f`).

### Pourquoi une élévation est nécessaire

`wsl --install` active des fonctionnalités Windows optionnelles, écrit dans
`C:\Windows` et nécessite un redémarrage. Ce n'est pas une opération que la
validation peut faire sans accord explicite de l'utilisateur. Aucun contournement
n'a été tenté.

## 4. Démarrer MediaFusion après installation

```powershell
cd services/mediafusion
Copy-Item .env.example .env
# Générer un secret, puis le reporter dans MEDIAFUSION_SECRET_KEY du fichier .env :
python -c "import secrets; print(secrets.token_hex(16))"

docker compose pull
docker compose up -d
docker compose ps

# Attendre que l'API réponde (le premier démarrage applique les migrations) :
curl.exe -fsS http://127.0.0.1:8010/health
docker compose logs --tail 200 mediafusion-api mediafusion-worker
```

Le Compose DowFlow :

- publie uniquement l'API sur `127.0.0.1:8010` ; PostgreSQL et Redis restent
  sur le réseau interne ;
- attend `pg_isready` et `redis-cli ping` avant de lancer l'API et le worker ;
- lance `mediafusion-api` et `mediafusion-worker` depuis l'image épinglée
  `mhdzumair/mediafusion:6.2.0` ;
- laisse Comet sur `127.0.0.1:8000` intact ;
- applique les migrations sqlx au démarrage de l'API **et** du worker
  (comportement upstream). Le premier démarrage peut être long ; le healthcheck
  a un `start_period` de 300 s et 20 tentatives pour ne pas passer « unhealthy »
  pendant une migration lente ;
- n'inclut pas TRAWL. Sans `TRAWL_URL`, les indexeurs publics protégés par
  Cloudflare ne sont pas disponibles ; les autres sources et les indexeurs
  configurés restent utilisables.

### Vérifications attendues

```powershell
curl.exe -fsS http://127.0.0.1:8010/health
curl.exe -fsS http://127.0.0.1:8010/manifest.json
.venv\Scripts\python.exe scripts\check_mediafusion.py
```

Le probe DowFlow vérifie maintenant quatre étapes et affiche leurs temps :

1. `/health` ;
2. `/<profil>/manifest.json` (id, nom, version, types, ressources) ;
3. une recherche catalogue (`catalog/movie/mediafusion_search_movies.json?search=...`,
   ou le catalogue de recherche annoncé par le manifeste) ;
4. un flux réel (`/stream/movie/tt0012349.json`) avec le nombre de flux et le
   nombre de flux contenant une URL, un `externalUrl` ou un `infoHash`.

Il retourne `ok: true` seulement si les quatre étapes répondent avec la forme
attendue. Il ne prouve pas que les URLs sont lisibles par un lecteur : c'est un
test HTTP réel du sidecar, pas un test de lecture.

## 5. Preuve attendue, non obtenue ici

| Test | Statut |
|---|---|
| `wsl --status` | exécuté : WSL absent |
| `docker version` | non exécutable : Docker absent |
| `docker compose config` | non exécutable : Docker absent |
| `docker compose up -d` | **non exécuté** |
| migrations PostgreSQL réelles | **non vérifiées** |
| Redis réel | **non vérifié** |
| API `/health` sur 8010 | **non vérifiée** (connexion refusée) |
| worker réel | **non vérifié** |
| manifeste / recherche / flux MediaFusion réels | **non vérifiés** |
| Comet 8000 + MediaFusion 8010 simultanés | **non vérifiés** |

Le probe a été exécuté le 2 décembre 2026 et a retourné `ok: false` avec
`URLError: [WinError 10061]` : c'est la preuve que le sidecar n'est pas démarré,
pas un test MediaFusion réussi.
