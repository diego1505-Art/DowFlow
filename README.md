# DowFlow V16

DowFlow is a Windows desktop application for downloading, organizing and playing videos and music locally. It also runs a complete local Stremio stack: a bundled Stremio Web build, the Comet torrent engine, and a single local addon named **DowFlow Ultimate** that merges five stream engines with the catalog of files DowFlow has downloaded.

Use DowFlow only for personal purposes and with content you have the right to download, play and keep.

> **Music edition distribution notice (2 December 2026):** DowFlow Music is
> built on Liner, whose source-available licence forbids public redistribution
> of modified binaries without written permission. The
> `DowFlow-Music-Setup.exe` installer and the whole-menu installer that bundles
> it are **not published** until that permission is granted or the shell is
> replaced. The local build (`start.bat music`) remains available for personal,
> non-commercial use. See `docs/merge/BLOCKERS_RESOLUTION_REPORT.md` §2.

## What DowFlow does

- Downloads video and audio through one persistent queue (`download_core.py`): `yt-dlp` with `aria2c` multi-connection transfers, VTT subtitles, adaptive quality and resumable transfers.
- Falls back to a Playwright browser extractor for sites that do not expose a direct stream.
- Keeps a SQLite history and exposes it to Stremio: downloaded movies and episodes appear in a **DowFlow downloads** catalog with direct playback.
- Opens **Movies / Series** in the native window: the bundled Stremio Web fork, its Streaming Server, Comet and the DowFlow addon are started together.
- Publishes one Stremio addon, **DowFlow Ultimate**, which aggregates Comet, WAStream, LooStream, Keyless local and MediaFusion, deduplicates and ranks their streams, and remains usable when one engine is down.
- Provides an optional native **Source Manager** (DMM-compatible concepts): magnet/hash import, infohash deduplication, collections and Debrid resolution through Real-Debrid, AllDebrid or TorBox.
- Delivers streams through Direct, a local HTTP proxy (Range), a local HLS proxy, or an optional MediaFlow adapter.
- Runs **DowFlow Music** (Liner) from the same menu; the installer is suspended until the Liner distribution permission is granted (see the notice above).
- Ships a Windows launcher and per-edition installers.

## Download engine (video and music)

The whole application uses one download engine, `download_core.py`. Video and Music describe what to download; the engine decides when, and keeps the work when a window closes.

| Part | What it does |
|---|---|
| Queue | Jobs and items are stored in SQLite (`download_jobs`, `download_items`). A page reload keeps the list. A full restart keeps the finished lists as history and closes the lists that were still running; their files stay on disk. |
| Speed | `yt-dlp` extracts the media; `aria2c` splits one file across up to 16 connections when the server throttles one. If `aria2c` fails, the item continues with the native `yt-dlp` downloader. |
| Parallel files | Each job runs several items at once, bounded by one global limit. The option panel sets it from 1 to 6. |
| Retries | A failed item is retried with a growing wait; the other items of the list keep going. |
| Playlist view | A list of links appears under the player as a playlist with cover, state and progress. Finished items are listed first, then the running one, then the waiting ones. |
| Leaving early | The queue lives in the server, not in the page. Closing the page or another menu does not stop the downloads, and every job can be paused, resumed, canceled or retried. |
| Music | Music sends its tracks to the same queue with `kind="music"`. Its interface and its `/jobs/<id>` protocol did not change. |
| Films | Movies / Series download through the torrent stack (Streaming Server and Comet), which is the correct engine for a torrent. |

The option panel of the Video page exposes parallel files, retries, speed limit and "start paused". The download engine is covered by `test/test_download_core.py`, `test/test_download_core_e2e.py`, `test/test_download_queue_api.py` and `test/test_download_playlist_ui.py` (the last one renders the page in a real browser).

## Local stack and ports

Everything binds to loopback only. No DowFlow service is exposed on the LAN by default.

| Service | Port | Started by | Role |
|---|---:|---|---|
| DowFlow (Flask + pywebview) | 5001 | `start.bat` / `launcher.py` | Main interface, downloads, catalog, native window |
| Stremio Web (DowFlow fork) | 8080 | `film_service` | Movies / Series interface |
| Stremio Streaming Server | 11470 | `film_service` | Torrent to HLS playback |
| **DowFlow Ultimate addon** | 8090 | `film_service` or the service manager | Stremio manifest, catalogs, streams, configuration |
| Keyless local core | 7010 | The addon, when enabled | Keyless public index, optional extra providers |
| Comet | 8000 | `film_service` or the service manager | Main torrent engine (separate GPL process) |
| WAStream (optional) | 7000 | The addon / service manager | External DDL engine |
| LooStream (optional) | 7002 | The addon / service manager | External streaming engine (Node.js) |
| MediaFusion (optional) | 8010 | The user / service manager | Rust API + worker, PostgreSQL + Redis sidecar |
| MediaFlow (optional) | 8888 | The user | Optional delivery adapter |

The Movies / Series stack needs the local `films/stremio-web` checkout. Playing Movies / Series torrents also uses the Stremio Streaming Server folder, which is optional. `films/` is ignored by Git; set `DOWFLOW_STREMIO_WEB_DIR` to use another checkout. Without them, the Movies window shows an explicit boot error instead of a black page.

## Requirements

- Windows 10 or later.
- Python 3.10 or later in `PATH`.
- Microsoft Edge WebView2 Runtime for the native window (the installer ships it when missing).
- Git — downloads and updates the Movies / Series projects (Stremio, Comet) and applies project updates; ZIP installs use the GitHub API.
- Node.js 22 or newer and pnpm — build and run the Stremio player. Node.js 20+ is also needed for LooStream and to run DowFlow Music from a source checkout; the first Music click installs and builds it once.
- uv — installs Comet's Python environment.
- FFmpeg — merges video and audio and converts audio files (WinGet build `Gyan.FFmpeg`).
- Stremio Streaming Server (Stremio Service, optional) — plays Movies / Series torrents. DowFlow does not install it; see below to install it yourself.
- Internet connection for updates, metadata and the engines.

On a fresh Windows profile, `launcher.py` checks these tools before the Movies / Series setup. For each missing tool, it asks in the console (answer `O` to install). It uses WinGet when available, otherwise it downloads the official archive (MinGit, Node.js LTS, uv, FFmpeg; pnpm 11 is installed with npm). Downloads show a coloured progress bar (percent, size, speed, ETA), and long first-launch steps (pip, Playwright Chromium, Comet, Stremio build) show a coloured animated line with the elapsed time. Colours turn off on their own when the console does not support them or when `NO_COLOR` is set. On Windows, QuickEdit is disabled for the console so a click in the window cannot pause the spinner and the setup. When a tool is still missing after that, it prints the exact `winget install` command and download link, and DowFlow continues. `launcher.py` also installs the Python requirements and Playwright Chromium when they are missing. A ZIP download has no `.git` folder, so the launcher checks the latest `main` commit through the GitHub API and can replace project files while preserving `.venv`, `bin`, `downloads`, `logs`, `films`, `data`, `film-library.json`, `config.json`, `dowflow.db`, the other local databases and `webview-data`. A Git checkout whose Git is missing in PATH uses the same GitHub download, so the commit check still works without Git.

### Optional: Stremio Streaming Server

DowFlow does not install the Stremio Streaming Server automatically. Install it only if you want to play Movies / Series torrents:

1. In PowerShell, run:

   ```powershell
   winget install --id Stremio.StremioService -e --accept-package-agreements --accept-source-agreements
   ```

2. If WinGet is not available, download and install Stremio Service from <https://www.stremio.com/download-service>.
3. Launch DowFlow again: it finds the service automatically, wherever WinGet or the installer put it. Without it, torrents end on the player's "Video is not supported" screen, so the Movies page shows a warning with that install command; the other Movies / Series features keep working.

The WinGet package is a zip of Stremio Service that ships `ffmpeg.exe` and `ffprobe.exe` without the DLLs they import; the manual installer installs them. When no Stremio Desktop (which carries a working FFmpeg) is found, DowFlow downloads the eight matching libraries once (about 62 MB) into its data folder (`stremio-ffmpeg`) on the first Movies / Series launch and restarts the Streaming Server with them; the page shows the download progress. The libraries come from Stremio's pinned `v0.1.22` release and are checked by size before use.

## Getting started

From the project root:

```powershell
.\start.bat
```

The launcher checks for updates, creates `.venv`, installs dependencies, checks Playwright/FFmpeg, starts the central local server and streams its logs in the same console. The native window opens on the DowFlow interface at <http://127.0.0.1:8765>. Closing the console (or Ctrl+C) stops DowFlow cleanly. The first click on the Music card installs its Node dependencies and builds its sources once; later clicks open it directly. `DOWFLOW_LOCAL_SERVER=0` is the explicit legacy rollback on port 5001.

Manual installation:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m playwright install chromium
python launcher.py
```

Downloads default to `%USERPROFILE%\Downloads\dowflow-download`; the folder control changes the root folder and saves it in `config.json`. DowFlow creates the `dowflow-download` subfolder again if it is deleted, and ignores other files in the root. Installed editions keep configuration, database, logs and native tools in `%LOCALAPPDATA%\DowFlow\data\`, shared by every edition. A source checkout keeps them in the project.

## DowFlow Ultimate (Stremio addon)

The addon is the only Stremio entry DowFlow needs. DowFlow seeds nothing else next to Stremio's three core addons (Cinemeta, OpenSubtitles v3, Local Files), and any third-party addon you install yourself keeps an Uninstall button; the Torrentio, AnimES, My Lists, Hyper, Stravo II and TorrentClaw entries seeded by older versions are removed from the profile on launch. It is served by the central server at:

```text
http://127.0.0.1:8765/manifest.json
http://127.0.0.1:8765/addon/manifest.json
```

Stremio's Configure button opens the local page directly:

```text
http://127.0.0.1:8765/configure
```

`/` is the DowFlow menu; `/configure` is the addon administration page. It has collapsed sections for the Delivery Engine, the central debrid account, Torznab indexers, search quality/languages and integrations. Per-engine URL panels and service restart controls are no longer shown: a central debrid or TMDB credential fills the compatible engines, and `/sources` manages magnets, collections and local debrid jobs. **Fermer** returns to Stremio's addons page with the local `dowflowApi` and `streamingServerUrl` parameters, so the DowFlow addon is installed in that Stremio profile; a tab opened by Stremio is simply closed when the browser allows it.

### Engines

| Engine | Default | Requirements |
|---|---|---|
| **Comet** | Enabled | Local Comet on `127.0.0.1:8000`; DowFlow only relays its streams. When Comet's `.env` has no scraper enabled (the `.env-sample` default), DowFlow enables the public Torrentio, Zilean and StremThru scrapers with a 15 s live timeout |
| **WAStream** | Optional | Source domain, debrid API key and a TMDB token |
| **LooStream** | Optional | Nickname; a TMDB key unlocks identifier-based sources |
| **Keyless local** | Enabled | Nothing: public `apibay` index, no key and no Docker |
| **MediaFusion** | Optional | Local MediaFusion 6.2.0 on `127.0.0.1:8010`, PostgreSQL and Redis |

Every engine is independent. A slow or stopped engine never blocks the others: responses are partial, ranked and deduplicated. The default result cap is 200 streams for the aggregate and every engine; configs written before the cap change (no `schema_version`) are raised from the old 120 default once, on first load. A global timeout, per-engine timeouts, a first-result grace period and a small TTL cache apply as before.

**Keyless local** is implemented in Python's standard library (`keyless_core/`) and speaks the Stremio protocol, so it is also a normal engine on `127.0.0.1:7010`. It resolves titles through Cinemeta, filters the public index by title and `SxxEyy`, and can use optional local bricks when they are started:

| Variable | Default | Purpose |
|---|---|---|
| `KEYLESS_APIBay_URL` | `https://apibay.org` | Public JSON index, no key |
| `KEYLESS_PROWLARR_URL` / `KEYLESS_PROWLARR_API_KEY` | empty | Local Prowlarr |
| `KEYLESS_TORRENTS_API_URL` | empty | Local `torrents-api` container |
| `KEYLESS_BITMAGNET_URL` | empty | Local Bitmagnet |
| `KEYLESS_PORT` / `KEYLESS_LIMIT` / `KEYLESS_CACHE_TTL` | `7010` / `120` / `600` | Bind, result cap, cache seconds |

Start it directly with `python -m keyless_core`; diagnose it on `http://127.0.0.1:7010/health`.

### Source Manager (optional)

The Source Manager is local and disabled by default. Enable it in
`/configure`, choose a Debrid provider and add its key, then open
`http://127.0.0.1:8765/sources` to paste magnets, SHA-1 hashes or upload
`.torrent` files; DMM hash lists can be imported from the same page. Sources are
deduplicated by infohash and stored in the separate
`dowflow-sources.db` (next to `dowflow.db`); `dowflow.db` and the Stremio library are never
migrated. The page can search by name, infohash or file path, filter by
collection, show local files and trackers, remove a source from a collection,
and request BEP-9 metadata explicitly. Collections, file lists and unlocked
links are local. BEP-9 still needs reachable peers; Premiumize and the DMM Cast
addons are not implemented yet.

### Local catalog

The addon reads the `downloads` table in `dowflow.db` and exposes only files that still exist. Movies and parsed episodes are listed in the **DowFlow downloads** catalogs; stream URLs use short signed tokens, support `HEAD` and `Range`/206, and never contain a filesystem path. Missing files are excluded. The catalog works even when every engine is stopped.

### Delivery Engine

- **Direct** lets the player read the original URL without relaying bytes.
- **HTTP proxy** relays with `Range`, backpressure, connection limits and revalidated redirects.
- **HLS proxy** rewrites master playlists, variants, segments, audio tracks and subtitles.
- **MediaFlow** is optional and can be disabled without affecting the other modes.

Delivery uses signed expiring tokens, a domain allowlist (a domain also authorizes its subdomains), blocked private destinations, verified TLS and per-stream metrics. Torrents are still played by the Stremio Streaming Server, not by the HTTP proxy.

### Configuration and secrets

The configuration lives in `data/dowflow-extension.json` (or `DOWFLOW_EXTENSION_CONFIG`). Saved secrets are never shown again in the page; leaving a password field empty keeps the current value. Each save writes a timestamped backup. The addon refuses mutations from a foreign origin and binds to `127.0.0.1` by default.

Useful variables:

| Variable | Default | Purpose |
|---|---|---|
| `DOWFLOW_EXTENSION_HOST` / `DOWFLOW_EXTENSION_PORT` | `127.0.0.1` / `8090` | Standalone addon bind (central uses `/addon` on `8765`) |
| `DOWFLOW_EXTENSION_CONFIG` | `data/dowflow-extension.json` | Configuration file |
| `DOWFLOW_EXTENSION_SECRET` / `DOWFLOW_EXTENSION_SECRET_FILE` | generated in `data/dowflow-extension.secret` | Local token secret |
| `DOWFLOW_PROFILE` | `film-library.json` | Stremio profile used by the installer |
| `DOWFLOW_COMET_URL` | `http://127.0.0.1:8000` | Comet base URL |
| `DOWFLOW_DB` | `dowflow.db` | SQLite database used by the local catalog |
| `DOWFLOW_TOKEN_TTL` / `DOWFLOW_MAX_STREAMS` | `43200` / `60` | Local URL lifetime / direct stream cap |
| `DOWFLOW_LOCAL_ROOTS` | empty | Extra allowed roots for local files (`os.pathsep` separated) |

### Service manager

The addon and its optional engines can be driven from one console:

```powershell
.\.venv\Scripts\python.exe -m dowflow_extension.service_manager status
.\.venv\Scripts\python.exe -m dowflow_extension.service_manager start
.\.venv\Scripts\python.exe -m dowflow_extension.service_manager restart dowflow_extension keyless
.\.venv\Scripts\python.exe -m dowflow_extension.service_manager stop loostream
```

The manager owns the processes it starts, refuses to stop an external process it did not start, applies health checks in parallel and writes logs to `logs/engines/`. The addon also auto-starts the engines that are enabled and configured.

## Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

The suite covers the Flask app, the addon boundaries, local catalog and signed URLs, delivery proxies, engine setup, Keyless parsing and real HTTP scenarios. It currently reports **590 passed, 1 skipped**. The Liner shell keeps its own Vitest suite: `cd desktop/liner && pnpm test` (**1086 passed, 1 skipped**). Real measurements against the local engines are kept in `docs/ENGINES-REAL-TESTS.md` and can be reproduced with `tools/probe_engines.py`.

## Windows build and installers

DowFlow is built as a one-directory application (`DowFlow.exe` plus `_internal/`) and shipped through per-edition Inno Setup installers. Nothing is extracted to `%TEMP%` at launch.

Prerequisites: Python 3.10+, PyInstaller (installed by `build.bat`) and [Inno Setup 6](https://jrsoftware.org/isdl.php) (`ISCC.exe` in its default folder or in `PATH`).

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-build.txt
python -m pip install setuptools==42.0.1
python -m build_export all DowFlow --installer
```

The windowed build uses `pywebview` and WebView2 instead of a browser window; Tkinter is included for the native folder picker. `build.bat` offers five choices:

| Choice | Installer |
|---|---|
| Whole menu | `DowFlow-Setup.exe` |
| Video | `DowFlow-Video-Setup.exe` |
| Music | `DowFlow-Music-Setup.exe` |
| Movies / Series | `DowFlow-Films-Setup.exe` |
| Anime | `DowFlow-Anime-Setup.exe` |

A build only produces the edition you picked. Each installer copies its edition to `%LOCALAPPDATA%\DowFlow\menu\` or `submenus\<edition>\`, while `%LOCALAPPDATA%\DowFlow\data\` stays shared. The whole-menu setup also installs DowFlow Music (Liner). Build tools (FFmpeg, Node, Chromium) are cached in `build/tools/` and copied to `data\tools`; the Whole menu, Video and Movies / Series setups ship them (the Movies / Series player's Download button uses the same download engine). Music and Anime ship no media tools. Every edition stays a one-directory application: the heavy files sit in `_internal/` and `data\tools`, never in the executable itself.

**Release policy:** until the Liner permission is granted, do not publish the
Music installer or the whole-menu installer that embeds it. The `music` and
`all` build scopes still exist for local, non-commercial builds.

Close DowFlow before building. Installer builds never embed the developer's `dowflow.db`, `config.json` or cookie exports. An installed edition updates itself from the matching GitHub release setup; a source checkout keeps using the launcher's Git/ZIP update.

## Cookies and local data

Some sites require a signed-in session. DowFlow can use Netscape-format cookie exports instead of reading Chrome's locked cookie database, and each download uses the file matching its site.

1. Sign in to the site in Chrome.
2. Export its cookies in **Netscape** format with a trusted extension.
3. Import the file from **DowFlow Music → Settings → Cookies**, or drop it in the project root.
4. Name it `youtube_cookies.txt`, `instagram_cookies.txt`, `tiktok_cookies.txt`, or `<domain>_cookies.txt`; a single `cookies.txt` can contain several sites.

Imported files are copied to `%APPDATA%\DowFlow\cookies\`; files in `%APPDATA%\DowFlow Music\cookies\` and the project root are also read. Set `DOWFLOW_COOKIES_DIR` to use another folder, or `DOWFLOW_YOUTUBE_COOKIES`, `DOWFLOW_INSTAGRAM_COOKIES`, `DOWFLOW_TIKTOK_COOKIES` and `DOWFLOW_COOKIES` to point at exact files.

Cookie files contain account credentials. They are ignored by Git (`*_cookies.txt`, `cookies.txt`); never commit or share them.

## Project structure

| File or folder | Role |
|---|---|
| `launcher.py` | Single-console launcher, updates, native window |
| `app.py` | Flask server, downloads, catalog and Movies page |
| `download_core.py` | Unified download queue: SQLite jobs, parallel items, retries, pause/resume/cancel |
| `playlist.py` | One download, from `yt-dlp` extraction to the final file (`aria2c` when it helps) |
| `film_service.py` | Stremio stack: Streaming Server, Comet, addon, Stremio Web |
| `dowflow_extension/` | DowFlow Ultimate addon: API, catalog, delivery, engines, configuration |
| `dowflow_extension/install.py` | Writes the addon into the Stremio profile |
| `keyless_core/` | Keyless Stremio engine on port 7010 |
| `templates/`, `static/` | Web interface |
| `desktop/liner/` | DowFlow Music (Liner) desktop app |
| `tools/` | Probes, benchmarks, audits, local stack |
| `test/` | Pytest suite |
| `docs/` | Audits and real engine measurements |
| `data/` | Extension configuration and secret (ignored) |
| `film-library.json` | Stremio profile (ignored) |
| `dowflow.db` | Download history (ignored) |
| `logs/` | Runtime logs and engine logs |

## License

DowFlow is distributed under the GNU Affero General Public License v3.0 (**AGPL-3.0-only**). See [LICENSE](LICENSE).

This means that if you run a modified version of DowFlow as a network service, users interacting with it must be able to obtain the corresponding source code.

Comet remains a separate GPL-3.0 process and is not copied into DowFlow. WAStream and LooStream are MIT projects used as optional engines. No content source, debrid account or API key is shipped with DowFlow.
