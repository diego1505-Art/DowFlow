# MediaFusion sidecar

MediaFusion runs as an **independent Stremio addon** for DowFlow. It is not
loaded into the Python process and it does not receive DowFlow's database or
Stremio library.

## What is included

- `mediafusion-api` and `mediafusion-worker` from the pinned upstream image
  `mhdzumair/mediafusion:6.2.0` (Rust API + worker);
- PostgreSQL 18 and Redis 7 with named volumes;
- API bound to `127.0.0.1:8010`, leaving Comet on `8000` untouched;
- a loopback-only API binding and an internal Compose network for PostgreSQL
  and Redis;

The upstream source is MIT-licensed. See `NOTICE`,
`third_party/licenses/MediaFusion-MIT.txt` and
`docs/merge/MEDIAFUSION_AUDIT.md`.

## Start

Requirements: Docker Desktop (or Docker Engine + Compose v2) and about 2 GB of
free RAM. PostgreSQL and Redis are **not** required on the host.

```bash
cd services/mediafusion
cp .env.example .env
# edit .env: replace change-me with: openssl rand -hex 16
docker compose up -d
curl -fsS http://127.0.0.1:8010/health
```

The first start pulls the image and runs the database migrations. The API
health endpoint is `http://127.0.0.1:8010/health`; the public manifest is
`http://127.0.0.1:8010/manifest.json`.

Then enable **MediaFusion** in the DowFlow configuration page, with:

```text
http://127.0.0.1:8010
```

For a configured MediaFusion profile, paste the full manifest URL instead:

```text
http://127.0.0.1:8010/<encrypted-profile>/manifest.json
```

DowFlow strips `/manifest.json` only for stream calls and keeps the secret
prefix intact. It never logs or stores the MediaFusion profile secret in the
DowFlow database.

## Stop

```bash
cd services/mediafusion
docker compose down
```

`down` keeps the named PostgreSQL and Redis volumes. Use `down -v` only when
you intentionally want to delete MediaFusion's own database.

## Optional DowFlow service manager

`ServiceManager` exposes `mediafusion` as an opt-in service. It starts the
Compose stack only when Docker is installed and the user explicitly requests:

```bash
python -m dowflow_extension.service_manager start mediafusion
```

It does not include MediaFusion in the default `start` list and refuses to stop
a stack it did not start.

## Verification

A stub protocol test runs in the normal test suite. A real MediaFusion probe
requires Docker and is intentionally not simulated:

```bash
python scripts/check_mediafusion.py
```

Without Docker, DowFlow still starts and MediaFusion simply remains disabled.
