# Docker Desktop sur Windows — préparation MediaFusion

> État au 2 décembre 2026. **Cette procédure n'a pas été exécutée** : elle
> nécessite une élévation administrateur et un redémarrage de Windows. Le
> sidecar MediaFusion n'a donc pas été démarré sur cette machine.

## 1. Constat machine

| Élément | Valeur constatée |
|---|---|
| Windows | Windows 11 Home 10.0.26300, 64 bits |
| Virtualisation dans le BIOS | activée (`VirtualizationFirmwareEnabled: True`) |
| Hyperviseur Windows actif | **non** (`HypervisorPresent: False`) |
| WSL | **non installé** (`wsl --status` → composant absent) |
| Docker / Docker Compose | **absents** (`docker` introuvable) |
| Paquet winget disponible | `Docker.DockerDesktop` 4.101.0 |
| SHA-256 du paquet winget | `f9b01d280c9000c0a2417d3da1aec5c40bb0d1cb43039d08d8de477807aac79f` |

La virtualisation matérielle est disponible, mais la fonctionnalité Windows
« Plateforme d'ordinateur virtuel » / « Sous-système Windows pour Linux » n'est
pas active. Docker Desktop avec conteneurs Linux ne peut donc pas démarrer.

## 2. Installation préparée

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
Le paquet winget ci-dessus est la référence vérifiée sur cette machine.

### Pourquoi une élévation est nécessaire

`wsl --install` active des fonctionnalités Windows optionnelles, écrit dans
`C:\Windows` et nécessite un redémarrage. Ce n'est pas une opération que la
validation peut faire sans accord explicite de l'utilisateur. Aucun contournement
n'a été tenté.

## 3. Démarrer MediaFusion après installation

```powershell
cd services/mediafusion
Copy-Item .env.example .env
# Générer un secret, puis le reporter dans SECRET_KEY du fichier .env :
python -c "import secrets; print(secrets.token_hex(16))"

docker compose pull
docker compose up -d
docker compose ps
docker compose logs --tail 100 mediafusion-api mediafusion-worker
```

Vérifications attendues :

```powershell
curl.exe -fsS http://127.0.0.1:8010/health
curl.exe -fsS http://127.0.0.1:8010/manifest.json
.venv\Scripts\python.exe scripts\check_mediafusion.py
```

Le Compose DowFlow :

- publie uniquement l'API sur `127.0.0.1:8010` ; PostgreSQL et Redis restent
  sur le réseau interne ;
- attend `pg_isready` et `redis-cli ping` avant de lancer l'API et le worker ;
- lance `mediafusion-api` et `mediafusion-worker` depuis l'image épinglée
  `mhdzumair/mediafusion:6.2.0` ;
- laisse Comet sur `127.0.0.1:8000` intact ;
- applique les migrations sqlx automatiquement au démarrage de l'API et du
  worker (comportement upstream documenté). Le premier démarrage peut être long.

## 4. Preuve attendue, non obtenue ici

| Test | Statut |
|---|---|
| `wsl --status` | non exécutable : WSL absent |
| `docker version` | non exécutable : Docker absent |
| `docker compose config` | non exécutable : Docker absent |
| `docker compose up -d` | **non exécuté** |
| migrations PostgreSQL réelles | **non vérifiées** |
| Redis réel | **non vérifié** |
| API `/health` sur 8010 | **non vérifiée** (connexion refusée) |
| worker réel | **non vérifié** |
| manifeste / recherche / flux MediaFusion réels | **non vérifiés** |
| Comet 8000 + MediaFusion 8010 simultanés | **non vérifiés** |

Le seul test réalisé contre le port 8010 est
`scripts/check_mediafusion.py`, qui a reçu `WinError 10061` (connexion
refusée) et a retourné `ok: false`. Ce n'est pas un test MediaFusion réussi :
c'est la preuve que le sidecar n'est pas démarré.
