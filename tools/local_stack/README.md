# Stack keyless **légère** — Prowlarr + torrents-api

Version réduite du plan `PLAN-100-FLUX-KEYLESS.md` : **aucun** service lourd.

| Brique | Rôle | Port | Image / poids |
|---|---|---|---|
| `torrents_api` | 17 trackers publics, keyless, sans base de données | 3010 | `node:20-alpine` + npm, ~150-250 Mo |
| `prowlarr` | Torznab sur 87 indexeurs publics, clé API locale | 9696 | ~250-350 Mo |

Volontairement **absents** (c'étaient eux les +2 Go) :

- **Bitmagnet** : Postgres + crawl DHT = ~2 Go de RAM et un disque qui grossit
  (~80 Go / 10 M torrents). Il reste supporté par `keyless_core` via
  `KEYLESS_BITMAGNET_URL` mais n'est jamais démarré par ce fichier.
- **MediaFusion / Magnetio / AIOStreams** : agrégateurs self-hosted, plusieurs
  centaines de Mo à eux trois, et redondants avec Prowlarr + torrents-api.
- **Jackett** : doublon de Prowlarr.

Sans Docker du tout, la seule brique vraiment utile est `torrents-api` : elle
tient dans un petit conteneur. Si Docker Desktop (~1-1,5 Go sur disque) est trop
lourd pour la machine, `keyless_core` accepte **n'importe quel** endpoint
compatible : `KEYLESS_TORRENTS_API_URL` / `KEYLESS_PROWLARR_URL` peuvent pointer
vers un service lancé autrement (Node local, instance distante sur le LAN, etc.).

## Démarrage

```bash
cd tools/local_stack

# 1. La brique minimale (recommandé)
docker compose --profile minimal up -d torrents_api

# 2. Prowlarr en plus, si tu veux les indexeurs Torznab
docker compose --profile full up -d

# 3. Le service DowFlow (aucune dépendance Python supplémentaire)
cd ../..
python -m keyless_core
```

Prowlarr : ouvrir <http://127.0.0.1:9696>, ajouter 8-12 indexeurs publics, puis
copier la clé API dans `KEYLESS_PROWLARR_API_KEY`.

## Branchement DowFlow

`keyless_core` parle le protocole Stremio (`/manifest.json`, `/stream/...`) : il
apparaît comme 4ᵉ moteur dans DowFlow Extension, désactivé par défaut.

```bash
set KEYLESS_TORRENTS_API_URL=http://127.0.0.1:3010
set KEYLESS_PROWLARR_URL=http://127.0.0.1:9696
set KEYLESS_PROWLARR_API_KEY=...
python -m keyless_core            # http://127.0.0.1:7010
```

Puis dans DowFlow : `python -m dowflow_extension.service_manager start keyless`, et
activer « Keyless local » dans `/dowflow/config` (URL `http://127.0.0.1:7010`).

## Endpoints

| Route | Rôle |
|---|---|
| `GET /health` | briques actives, cache, réglages, ports |
| `GET /manifest.json` | manifeste Stremio |
| `GET /stream/{movie\|series}/{ttID}.json?pool=wa\|loo&limit=120&title=...` | flux dédupliqués |

`pool=wa` = Prowlarr + torrents-api + Bitmagnet ; `pool=loo` = torrents-api (les
briques MediaFusion/Magnetio/AIOStreams ne sont pas incluses dans la version
légère) ; `pool=all` (défaut) = union. Le plafond est `KEYLESS_LIMIT` (120) et le
cache `KEYLESS_CACHE_TTL` (600 s).

## Limites assumées

- Ce n'est pas « 100 % local » au sens réseau : les briques interrogent des
  trackers publics pour découvrir les liens. Rien n'est hébergé chez un tiers.
- Le playback reste du P2P torrent, comme Comet.
- `torrents-api` casse quand un site source change : un échec de brique est
  isolé et visible dans `meta.errors`, il ne vide pas la liste.
- Aucun contournement de restriction d'IP, aucun débrideur, aucune clé.
