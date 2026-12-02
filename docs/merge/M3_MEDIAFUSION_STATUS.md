# M3 — État MediaFusion au 2 décembre 2026

## 1. Résultat de la tentative d’installation

| Vérification | Résultat réel |
|---|---|
| `wsl --status` | code **50**, « Le Sous-système Windows pour Linux n’est pas installé » |
| `wsl --list --verbose` | code 1, aucune distribution |
| `docker` | introuvable |
| `HypervisorPresent` | `False` |
| `VirtualizationFirmwareEnabled` | `True` |
| `http://127.0.0.1:8010/health` | connexion refusée |
| Élévation pour `wsl.exe --install --no-distribution` | **refusée par l’utilisateur** |
| Installation WSL2 | **non exécutée** |
| Redémarrage Windows | non effectué |
| Docker Desktop | **non installé** |
| `docker compose up -d` | **non exécuté** |
| PostgreSQL / Redis MediaFusion | **non démarrés** |
| API / worker MediaFusion | **non démarrés** |
| migrations PostgreSQL | **non exécutées** |
| manifeste, recherche, films, séries, flux réels | **non testés** |

Aucun résultat MediaFusion n’est déclaré réussi. Le port 8010 fermé prouve
seulement que le sidecar ne tourne pas.

## 2. Ce qui est prêt mais non validé

Le dépôt contient déjà, sans modification pendant cette tentative :

- `services/mediafusion/docker-compose.yml` : API + worker + PostgreSQL 18 +
  Redis 7, API liée à `127.0.0.1:8010`, healthcheck avec démarrage lent ;
- `dowflow_extension/engines/adapters.py` : `MediaFusionEngine` derrière le
  contrat Stremio ;
- `scripts/check_mediafusion.py` : sonde HTTP réelle `/health`, manifeste,
  recherche catalogue et flux ;
- `docs/merge/DOCKER_WINDOWS.md` : procédure d’installation et de démarrage.

Ces éléments sont **statiquement prêts**, pas validés en runtime.

## 3. Déblocage nécessaire

1. Autoriser une élévation administrateur pour :
   ```powershell
   wsl.exe --install --no-distribution
   ```
2. Redémarrer Windows, puis :
   ```powershell
   wsl --update
   winget install --id Docker.DockerDesktop -e --accept-package-agreements --accept-source-agreements
   ```
3. Démarrer Docker Desktop et accepter les conteneurs Linux.
4. Depuis `services/mediafusion`, créer `.env` avec un `MEDIAFUSION_SECRET_KEY`
   généré localement, puis :
   ```powershell
   docker compose pull
   docker compose up -d
   docker compose ps
   ```
5. Exécuter :
   ```powershell
   curl.exe -fsS http://127.0.0.1:8010/health
   .venv\Scripts\python.exe scripts\check_mediafusion.py
   ```
6. Ne déclarer M3 terminé que si `/health`, le manifeste, la recherche
   catalogue et une réponse de flux sont réellement obtenus, puis tester un
   film, une série et un flux lisible.

## 4. Décision

M3 reste **bloqué par l’environnement**, pas par le code DowFlow. Aucun
contournement (conteneur distant, faux serveur, réponse simulée) n’a été
utilisé.
