"""DowFlow — unified, persistent download core.

Video and Music download through this module, so both share a single queue, a
single concurrency budget, one retry policy and one history.  Films keep their
own engine: Movies / Series is served by the Stremio torrent stack in
``films/stremio-service``, which never goes through yt-dlp.  Callers only
describe *what* to download; the core owns *when*.

Why it exists
-------------
The previous video batch ran its URLs one after another from the browser: a
50-link list meant 50 sequential extractions, and closing the page lost the
list.  Music started its own thread per click, so a Music download and a video
batch fought for the same line without knowing about each other.  This core:

* stores jobs and their items in SQLite (a page reload never loses the list),
* runs several items at once, bounded by one global semaphore,
* retries an item with backoff instead of failing the whole list,
* keeps finished items visible and ordered before the pending ones,
* survives the UI closing: the queue belongs to the server, not the page.

The queue is intentionally free of yt-dlp imports at module level: the runner
imports ``playlist`` lazily, so importing this module never pulls the whole
extractor stack (tests and the Music-only edition stay light).
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from contextlib import contextmanager
from typing import Any, Callable, Iterator
from urllib.parse import parse_qs, quote, urlparse

from database import _conn
from logger import get_logger

log = get_logger("download-core")

MAX_ITEMS_PER_JOB = 500
_RETRY_BASE_SECONDS = 1.5
_RETRY_MAX_SECONDS = 20.0
_PROGRESS_WRITE_INTERVAL = 0.4
_DISPATCH_INTERVAL = 0.35

_LOCK = threading.RLock()
_READY = False
_DISPATCHER: threading.Thread | None = None
_STOP = threading.Event()
_WAKE = threading.Event()
_ITEM_THREADS: dict[str, threading.Thread] = {}
_LAST_PROGRESS_WRITE: dict[str, float] = {}
# yt-dlp colours its errors; the UI shows plain text.
_ANSI_ESCAPE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_SEMAPHORE: threading.BoundedSemaphore | None = None
_SEMAPHORE_LIMIT = 0
_RECOVERED = False
# A job created before this moment belongs to a previous run of the app.
_BOOT_TIME = time.time()
# The engine offers up to 6 simultaneous downloads; 8 is a hard ceiling for
# anything that asks for more later.
_HARD_MAX_PARALLEL = 8
# A job paused or canceled while a transfer runs must stop that transfer, not
# only stop picking new items: a 50-item list looked "paused" while the two
# transfers in flight kept writing bytes for minutes.
_STOP_REQUESTS: dict[str, str] = {}
# (monotonic time, highest parallel requested by an active job).
_DEMAND_CACHE: tuple[float, int] = (0.0, 0)


# ─────────────────────────────────────────────────────────────────────────────
#  Schema
# ─────────────────────────────────────────────────────────────────────────────

_SCHEMA = """
CREATE TABLE IF NOT EXISTS download_jobs (
    id            TEXT PRIMARY KEY,
    kind          TEXT NOT NULL DEFAULT 'video',
    label         TEXT,
    state         TEXT NOT NULL,
    options_json  TEXT NOT NULL DEFAULT '{}',
    parallel      INTEGER NOT NULL DEFAULT 2,
    retries       INTEGER NOT NULL DEFAULT 2,
    interrupted   INTEGER NOT NULL DEFAULT 0,
    dismissed     INTEGER NOT NULL DEFAULT 0,
    bridge_job_id TEXT,
    origin        TEXT,
    created_at    REAL NOT NULL,
    started_at    REAL,
    finished_at   REAL
);
CREATE INDEX IF NOT EXISTS idx_download_jobs_state   ON download_jobs(state);
CREATE INDEX IF NOT EXISTS idx_download_jobs_created ON download_jobs(created_at);

CREATE TABLE IF NOT EXISTS download_items (
    id            TEXT PRIMARY KEY,
    job_id        TEXT NOT NULL,
    position      INTEGER NOT NULL,
    url           TEXT NOT NULL,
    title         TEXT,
    thumbnail     TEXT,
    duration      REAL,
    state         TEXT NOT NULL DEFAULT 'queued',
    progress      REAL NOT NULL DEFAULT 0,
    speed         REAL,
    eta           REAL,
    attempts      INTEGER NOT NULL DEFAULT 0,
    quality_used  TEXT,
    error         TEXT,
    file_path     TEXT,
    relative_path TEXT,
    is_local      INTEGER NOT NULL DEFAULT 0,
    next_try_at   REAL NOT NULL DEFAULT 0,
    created_at    REAL NOT NULL,
    updated_at    REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_download_items_job    ON download_items(job_id, position);
CREATE INDEX IF NOT EXISTS idx_download_items_state  ON download_items(state);
"""


def _ensure_schema() -> None:
    global _READY
    if _READY:
        return
    with _LOCK:
        if _READY:
            return
        with _conn() as connection:
            connection.executescript(_SCHEMA)
            columns = {
                row["name"]
                for row in connection.execute("PRAGMA table_info(download_jobs)").fetchall()
            }
            if "bridge_job_id" not in columns:
                connection.execute("ALTER TABLE download_jobs ADD COLUMN bridge_job_id TEXT")
            if "dismissed" not in columns:
                connection.execute(
                    "ALTER TABLE download_jobs ADD COLUMN dismissed INTEGER NOT NULL DEFAULT 0"
                )
            item_columns = {
                row["name"]
                for row in connection.execute("PRAGMA table_info(download_items)").fetchall()
            }
            if "is_local" not in item_columns:
                connection.execute(
                    "ALTER TABLE download_items ADD COLUMN is_local INTEGER NOT NULL DEFAULT 0"
                )
        _READY = True


# ─────────────────────────────────────────────────────────────────────────────
#  Concurrency budget
# ─────────────────────────────────────────────────────────────────────────────

def _measured_speed_mbps() -> float:
    """Return the startup speed measurement, or 0 when it is unavailable."""
    try:
        from playlist import get_measured_speed_mbps

        return float(get_measured_speed_mbps() or 0.0)
    except Exception:
        return 0.0


def parallel_limit() -> int:
    """Return the default number of items that transfer at the same time.

    This is only the default of a job that did not choose a number: the
    "Simultaneous downloads" setting always wins (see ``effective_parallel``).
    A slow line gains nothing from more sockets, so the default stays low.
    """
    configured = os.environ.get("DOWFLOW_DOWNLOAD_PARALLEL", "").strip()
    if configured.isdigit() and int(configured) > 0:
        return min(8, int(configured))
    speed = _measured_speed_mbps()
    cores = os.cpu_count() or 2
    if speed <= 0:
        # Unknown link: two transfers at most, so a slow line is never
        # saturated by a queue that cannot know its capacity yet.
        wanted = 2
    elif speed < 5:
        wanted = 2
    elif speed < 25:
        wanted = 2
    elif speed < 80:
        wanted = 3
    else:
        wanted = 4
    return max(1, min(cores, wanted))


def _requested_parallel() -> int:
    """Return how many transfers the active jobs ask for in total.

    Two lists share the machine: a one-file list next to a five-file list
    needs six slots, not five.  A single job still gets exactly its own
    setting.
    """
    global _DEMAND_CACHE
    now = time.monotonic()
    cached_at, cached_value = _DEMAND_CACHE
    if now - cached_at < 0.5:
        return cached_value
    value = 0
    try:
        with _conn() as connection:
            row = connection.execute(
                """SELECT COALESCE(SUM(parallel), 0) AS wanted FROM download_jobs
                    WHERE state IN ('queued', 'running')"""
            ).fetchone()
        value = int((row["wanted"] if row else 0) or 0)
    except Exception as error:  # pragma: no cover - defensive
        log.debug("[core] parallel demand unavailable: %s", error)
    _DEMAND_CACHE = (now, value)
    return value


def effective_parallel() -> int:
    """Return how many transfers the active jobs ask to run at the same time.

    "Simultaneous downloads" is a request, not a hint: a list that asks for 4
    runs 4, and two lists add their counts.  The line's socket budget is shared
    between those transfers by ``utils.split_connection_tier``, so each one
    keeps at least one socket instead of being blocked.
    """
    configured = os.environ.get("DOWFLOW_DOWNLOAD_PARALLEL", "").strip()
    if configured.isdigit() and int(configured) > 0:
        return min(_HARD_MAX_PARALLEL, int(configured))
    return max(parallel_limit(), min(_HARD_MAX_PARALLEL, _requested_parallel()))


def connection_slots() -> int:
    """Return how many transfers may run at once.

    The "Simultaneous downloads" setting is the number of files in parallel,
    so it must be honoured: asking for five files runs five files even when
    the line's socket budget is four.  The budget is shared between them by
    ``utils.split_connection_tier`` (one socket each at worst), so the count
    never multiplies the sockets of one transfer.
    """
    return max(1, effective_parallel())


def _semaphore() -> threading.BoundedSemaphore:
    global _SEMAPHORE, _SEMAPHORE_LIMIT
    limit = connection_slots()
    with _LOCK:
        if _SEMAPHORE is None or limit != _SEMAPHORE_LIMIT:
            _SEMAPHORE = threading.BoundedSemaphore(limit)
            _SEMAPHORE_LIMIT = limit
        return _SEMAPHORE


@contextmanager
def slot(kind: str = "video", timeout: float | None = None) -> Iterator[bool]:
    """Reserve one transfer slot from the shared budget.

    Used by the core's own workers and by ``jobs.start_download_job`` so a
    Music click and a video batch never exceed the same total.  Yields False
    when the budget could not be reserved inside ``timeout`` so a caller can
    fall back instead of blocking forever.
    """
    semaphore = _semaphore()
    acquired = semaphore.acquire(timeout=timeout) if timeout is not None else semaphore.acquire()
    if not acquired:
        yield False
        return
    try:
        yield True
    finally:
        try:
            semaphore.release()
        except ValueError:  # pragma: no cover - defensive: unbalanced release
            log.debug("[core] slot for %s released twice", kind)


# ─────────────────────────────────────────────────────────────────────────────
#  URL helpers
# ─────────────────────────────────────────────────────────────────────────────

def _clean_url(url: str) -> str:
    return (url or "").strip().replace("\n", "").replace("\r", "")


def _is_supported_url(url: str) -> bool:
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def _youtube_id(url: str) -> str | None:
    try:
        parsed = urlparse(url)
    except ValueError:
        return None
    host = (parsed.netloc or "").lower().removeprefix("www.")
    if host == "youtu.be":
        candidate = parsed.path.strip("/").split("/")[0]
        return candidate or None
    if host.endswith("youtube.com"):
        if parsed.path.startswith("/watch"):
            values = parse_qs(parsed.query).get("v")
            return values[0] if values else None
        for marker in ("/shorts/", "/embed/", "/live/", "/v/"):
            if marker in parsed.path:
                return parsed.path.split(marker, 1)[1].split("/")[0] or None
    return None


def item_title_hint(url: str) -> str:
    """Return a readable placeholder title before the extractor knows better."""
    youtube_id = _youtube_id(url)
    if youtube_id:
        return f"YouTube · {youtube_id}"
    parsed = urlparse(url)
    host = (parsed.netloc or "").replace("www.", "")
    tail = parsed.path.rstrip("/").split("/")[-1]
    tail = tail.replace("-", " ").replace("_", " ").strip()
    if tail:
        return f"{host} · {tail[:90]}"
    return host or url[:90]


def item_thumbnail(url: str) -> str | None:
    youtube_id = _youtube_id(url)
    if youtube_id:
        return f"https://i.ytimg.com/vi/{youtube_id}/mqdefault.jpg"
    return None


# ─────────────────────────────────────────────────────────────────────────────
#  Jobs
# ─────────────────────────────────────────────────────────────────────────────

def _new_id() -> str:
    return uuid.uuid4().hex[:12]


def enqueue(
    urls: list[str] | str,
    *,
    kind: str = "video",
    options: dict[str, Any] | None = None,
    label: str | None = None,
    origin: str = "video",
    start_paused: bool = False,
    runner: Callable[..., dict[str, Any]] | None = None,
    bridge_job_id: str | None = None,
) -> dict[str, Any]:
    """Store a job and its items, then let the dispatcher pick them up.

    ``urls`` accepts one URL or a list.  Invalid and duplicate URLs are
    dropped rather than failing the whole job: a pasted list is almost never
    perfectly clean.  Returns a short summary of the stored job.
    """
    _ensure_schema()
    candidates = [urls] if isinstance(urls, str) else list(urls or [])
    cleaned: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        url = _clean_url(str(candidate))
        if not url or not _is_supported_url(url) or url in seen:
            continue
        seen.add(url)
        cleaned.append(url)
    if not cleaned:
        raise ValueError("No valid http(s) URL to download.")
    if len(cleaned) > MAX_ITEMS_PER_JOB:
        cleaned = cleaned[:MAX_ITEMS_PER_JOB]

    payload = dict(options or {})
    parallel = payload.get("parallel")
    try:
        parallel = int(parallel) if parallel is not None else 2
    except (TypeError, ValueError):
        parallel = 2
    parallel = max(1, min(6, parallel))
    retries = payload.get("retries")
    try:
        retries = int(retries) if retries is not None else 2
    except (TypeError, ValueError):
        retries = 2
    retries = max(0, min(5, retries))

    # ``start_paused`` may arrive as a keyword or inside the options payload
    # (the HTTP layer accepts both spellings).
    start_paused = bool(start_paused or payload.get("start_paused"))

    job_id = _new_id()
    now = time.time()
    state = "paused" if start_paused else "queued"
    with _conn() as connection:
        connection.execute(
            """INSERT INTO download_jobs
               (id, kind, label, state, options_json, parallel, retries,
                interrupted, bridge_job_id, origin, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?)""",
            (
                job_id,
                kind,
                label or "",
                state,
                _dump(payload),
                parallel,
                retries,
                bridge_job_id,
                origin,
                now,
            ),
        )
        for position, url in enumerate(cleaned, start=1):
            connection.execute(
                """INSERT INTO download_items
                   (id, job_id, position, url, title, thumbnail, state,
                    created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, 'queued', ?, ?)""",
                (
                    f"{job_id}-{position:04d}",
                    job_id,
                    position,
                    url,
                    item_title_hint(url),
                    item_thumbnail(url),
                    now,
                    now,
                ),
            )
    log.info(
        "[core] queued job=%s kind=%s items=%d parallel=%d%s",
        job_id,
        kind,
        len(cleaned),
        parallel,
        " (paused)" if start_paused else "",
    )
    if runner is not None:
        with _LOCK:
            _RUNNERS[job_id] = runner
    if not start_paused:
        start()
    return job_summary(job_id) or {"id": job_id, "items": len(cleaned), "state": state}


_RUNNERS: dict[str, Callable[..., dict[str, Any]]] = {}


def append_items(job_id: str, urls: list[str] | str) -> dict[str, Any]:
    """Add URLs to an existing playlist and reopen it when it was finished.

    The page keeps one playlist per queue job.  Adding a URL must continue
    that playlist instead of creating a second job: positions continue after
    the current last item, duplicates are skipped, and a finished job becomes
    queued again so the new item can download.  A paused job stays paused.
    """
    _ensure_schema()
    candidates = [urls] if isinstance(urls, str) else list(urls or [])
    cleaned: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        url = _clean_url(str(candidate))
        if not url or not _is_supported_url(url) or url in seen:
            continue
        seen.add(url)
        cleaned.append(url)
    if not cleaned:
        raise ValueError("No valid http(s) URL to add.")

    added = 0
    state = "queued"
    with _LOCK:
        with _conn() as connection:
            job = connection.execute(
                "SELECT state, label FROM download_jobs WHERE id=?", (job_id,)
            ).fetchone()
            if job is None:
                raise KeyError(job_id)

            existing_urls = {
                str(row["url"])
                for row in connection.execute(
                    "SELECT url FROM download_items WHERE job_id=?", (job_id,)
                ).fetchall()
            }
            cleaned = [url for url in cleaned if url not in existing_urls]
            if cleaned:
                total_row = connection.execute(
                    "SELECT COUNT(*) AS total FROM download_items WHERE job_id=?",
                    (job_id,),
                ).fetchone()
                total_before = int((total_row["total"] if total_row else 0) or 0)
                room = MAX_ITEMS_PER_JOB - total_before
                if room <= 0:
                    raise ValueError(
                        f"This playlist is full ({MAX_ITEMS_PER_JOB} videos)."
                    )
                cleaned = cleaned[:room]

                max_row = connection.execute(
                    "SELECT COALESCE(MAX(position), 0) AS position "
                    "FROM download_items WHERE job_id=?",
                    (job_id,),
                ).fetchone()
                max_position = int((max_row["position"] if max_row else 0) or 0)
                now = time.time()
                for offset, url in enumerate(cleaned, start=1):
                    position = max_position + offset
                    connection.execute(
                        """INSERT INTO download_items
                           (id, job_id, position, url, title, thumbnail, state,
                            created_at, updated_at)
                           VALUES (?, ?, ?, ?, ?, ?, 'queued', ?, ?)""",
                        (
                            f"{job_id}-{position:04d}",
                            job_id,
                            position,
                            url,
                            item_title_hint(url),
                            item_thumbnail(url),
                            now,
                            now,
                        ),
                    )
                added = len(cleaned)

                state = str(job["state"] or "queued")
                # Reopen every non-paused job, not only an already-finished
                # one: a job that just finished can still be read as running
                # here, and leaving it closed would strand the new items.
                if state != "paused":
                    connection.execute(
                        """UPDATE download_jobs
                              SET state='queued', finished_at=NULL, dismissed=0
                            WHERE id=?""",
                        (job_id,),
                    )
                _refresh_generated_label(connection, job_id)

    if added:
        # A canceled job keeps its "cancel" stop request. Reopening it must
        # drop that request, or the new items are canceled on their first
        # progress event. A paused job keeps its "pause" request on purpose.
        if state != "paused":
            _clear_stop(job_id)
        log.info("[core] appended items=%d to job=%s", added, job_id)
        start()
        _WAKE.set()
    return {"added": added, "job": job_detail(job_id)}


def _safe_local_path(value: Any) -> str:
    """Return a plain file name from the download root, or an empty string."""
    relative = str(value or "").strip().replace("\\", "/")
    if (
        not relative
        or relative in {".", ".."}
        or "/" in relative
        or "\x00" in relative
        or os.path.basename(relative) != relative
    ):
        return ""
    return relative


def add_local_items(job_id: str, files: list[dict[str, Any]]) -> dict[str, Any]:
    """Add files already in the download folder to an existing playlist.

    A local file is a finished item: it shows in the playlist and plays like a
    downloaded one, but it never becomes a transfer.  It is stored in the job
    itself, so a new browser or a new port reads it from the server instead of
    from the browser's local storage.  Adding it does not resume, reopen or
    settle the job: a paused list stays paused and a finished one stays done.
    """
    _ensure_schema()
    cleaned: list[dict[str, str]] = []
    seen: set[str] = set()
    for entry in files or []:
        if not isinstance(entry, dict):
            continue
        relative = _safe_local_path(
            entry.get("relative_path") or entry.get("path") or ""
        )
        if not relative or relative in seen:
            continue
        seen.add(relative)
        cleaned.append(
            {
                "relative_path": relative,
                "title": str(entry.get("title") or relative),
                "file_path": str(entry.get("file_path") or ""),
            }
        )
    if not cleaned:
        raise ValueError("No downloaded file to add.")

    with _LOCK:
        with _conn() as connection:
            job = connection.execute(
                "SELECT kind FROM download_jobs WHERE id=?", (job_id,)
            ).fetchone()
            if job is None:
                raise KeyError(job_id)
            if str(job["kind"] or "video") != "video":
                raise ValueError("Only a video playlist accepts downloaded videos.")

            existing = {
                str(row["relative_path"])
                for row in connection.execute(
                    "SELECT relative_path FROM download_items WHERE job_id=?",
                    (job_id,),
                ).fetchall()
                if row["relative_path"]
            }
            cleaned = [
                entry for entry in cleaned if entry["relative_path"] not in existing
            ]
            if not cleaned:
                raise ValueError("These files are already in the playlist.")

            total_row = connection.execute(
                "SELECT COUNT(*) AS total FROM download_items WHERE job_id=?",
                (job_id,),
            ).fetchone()
            total_before = int((total_row["total"] if total_row else 0) or 0)
            room = MAX_ITEMS_PER_JOB - total_before
            if room <= 0:
                raise ValueError(
                    f"This playlist is full ({MAX_ITEMS_PER_JOB} videos)."
                )
            cleaned = cleaned[:room]

            max_row = connection.execute(
                "SELECT COALESCE(MAX(position), 0) AS position "
                "FROM download_items WHERE job_id=?",
                (job_id,),
            ).fetchone()
            max_position = int((max_row["position"] if max_row else 0) or 0)
            now = time.time()
            for offset, entry in enumerate(cleaned, start=1):
                position = max_position + offset
                connection.execute(
                    """INSERT INTO download_items
                       (id, job_id, position, url, title, state, progress,
                        file_path, relative_path, is_local, created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, 'done', 100, ?, ?, 1, ?, ?)""",
                    (
                        f"{job_id}-{position:04d}",
                        job_id,
                        position,
                        f"local:{entry['relative_path']}",
                        entry["title"],
                        entry["file_path"] or None,
                        entry["relative_path"],
                        now,
                        now,
                    ),
                )
            _refresh_generated_label(connection, job_id)

    log.info("[core] added %d local file(s) to job=%s", len(cleaned), job_id)
    return {"added": len(cleaned), "job": job_detail(job_id)}


def _refresh_generated_label(connection, job_id: str) -> None:
    """Keep an automatic ``N URL(s)`` label in step with the playlist.

    Local files are not URLs, so they are counted separately.  A label the
    user wrote by hand is never replaced.
    """
    row = connection.execute(
        "SELECT label FROM download_jobs WHERE id=?", (job_id,)
    ).fetchone()
    label = str((row["label"] if row else "") or "")
    if label and not re.fullmatch(r"\d+\s+URL\(s\)(?:\s*\+\s*\d+\s+local)?", label):
        return
    counts = connection.execute(
        """SELECT
               SUM(CASE WHEN is_local=0 THEN 1 ELSE 0 END) AS urls,
               SUM(CASE WHEN is_local=1 THEN 1 ELSE 0 END) AS locals
             FROM download_items WHERE job_id=?""",
        (job_id,),
    ).fetchone()
    urls = int((counts["urls"] if counts else 0) or 0)
    local_count = int((counts["locals"] if counts else 0) or 0)
    text = f"{urls} URL(s)" + (f" + {local_count} local" if local_count else "")
    connection.execute("UPDATE download_jobs SET label=? WHERE id=?", (text, job_id))


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def _load(value: str | None) -> dict[str, Any]:
    if not value:
        return {}
    try:
        parsed = json.loads(value)
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _counts(connection, job_id: str) -> dict[str, int]:
    rows = connection.execute(
        "SELECT state, COUNT(*) AS total FROM download_items WHERE job_id=? GROUP BY state",
        (job_id,),
    ).fetchall()
    counts = {
        "total": 0,
        "queued": 0,
        "running": 0,
        "done": 0,
        "failed": 0,
        "skipped": 0,
        "canceled": 0,
    }
    for row in rows:
        counts[str(row["state"])] = int(row["total"])
        counts["total"] += int(row["total"])
    counts["pending"] = counts["queued"] + counts["running"]
    return counts


def job_summary(job_id: str) -> dict[str, Any] | None:
    """Return a job without its items (cheap enough to poll every second)."""
    _ensure_schema()
    with _conn() as connection:
        row = connection.execute(
            "SELECT * FROM download_jobs WHERE id=?", (job_id,)
        ).fetchone()
        if row is None:
            return None
        counts = _counts(connection, job_id)
    return {
        "id": row["id"],
        "kind": row["kind"],
        "label": row["label"] or "",
        "state": row["state"],
        "parallel": int(row["parallel"]),
        "retries": int(row["retries"]),
        "interrupted": bool(row["interrupted"]),
        "origin": row["origin"] or "",
        "created_at": row["created_at"],
        "started_at": row["started_at"],
        "finished_at": row["finished_at"],
        "dismissed": bool(row["dismissed"]),
        "counts": counts,
        "progress": _overall_progress(counts),
        "done_first": True,
    }


def _overall_progress(counts: dict[str, int]) -> float:
    total = counts.get("total") or 0
    if not total:
        return 0.0
    finished = counts.get("done", 0) + counts.get("skipped", 0)
    return round(min(100.0, finished / total * 100.0), 1)


def job_detail(job_id: str) -> dict[str, Any] | None:
    """Return a job and its items, finished first, then by original position."""
    summary = job_summary(job_id)
    if summary is None:
        return None
    with _conn() as connection:
        rows = connection.execute(
            """SELECT * FROM download_items WHERE job_id=?
               ORDER BY CASE WHEN is_local=1 THEN 3
                             WHEN state='done' THEN 0
                             WHEN state='skipped' THEN 1
                             ELSE 2 END,
                        position ASC""",
            (job_id,),
        ).fetchall()
    items = []
    for row in rows:
        relative = row["relative_path"] or ""
        thumbnail = row["thumbnail"]
        if not thumbnail and row["is_local"] and relative:
            # The page fetches the cover from the file itself (album art or a
            # video frame).  A track without art shows the music placeholder.
            thumbnail = f"/api/local-thumbnail/{quote(relative)}"
        items.append(
            {
                "id": row["id"],
                "position": int(row["position"]),
                "url": row["url"],
                "title": row["title"] or item_title_hint(row["url"]),
                "thumbnail": thumbnail,
                "duration": row["duration"],
                "state": row["state"],
                "progress": round(float(row["progress"] or 0.0), 1),
                "speed": row["speed"],
                "eta": row["eta"],
                "attempts": int(row["attempts"] or 0),
                "quality_used": row["quality_used"],
                "error": row["error"],
                "relative_path": relative,
                "media_url": f"/media/{quote(relative, safe='/')}" if relative else None,
                "local": bool(row["is_local"]),
            }
        )
    summary["items"] = items
    return summary


def list_jobs(
    limit: int = 20,
    *,
    kind: str | None = None,
    active_only: bool = False,
) -> list[dict[str, Any]]:
    """List recent jobs, newest first (summaries only).

    A dismissed job stays in the list on purpose: it is still the newest job,
    so the page can see ``dismissed`` and restore nothing.  Filtering it out
    here would reveal the older playlist it replaced.
    """
    _ensure_schema()
    query = "SELECT id FROM download_jobs"
    clauses: list[str] = []
    params: list[Any] = []
    if kind:
        clauses.append("kind=?")
        params.append(kind)
    if active_only:
        clauses.append("state IN ('queued','running','paused')")
    if clauses:
        query += " WHERE " + " AND ".join(clauses)
    query += " ORDER BY created_at DESC LIMIT ?"
    params.append(max(1, min(100, limit)))
    with _conn() as connection:
        ids = [row["id"] for row in connection.execute(query, params).fetchall()]
    return [summary for summary in (job_summary(job_id) for job_id in ids) if summary]


# ─────────────────────────────────────────────────────────────────────────────
#  Control
# ─────────────────────────────────────────────────────────────────────────────

def _request_stop(job_id: str, reason: str) -> None:
    """Ask the transfers of a job to stop at their next progress event."""
    with _LOCK:
        _STOP_REQUESTS[job_id] = reason


def _stop_reason(job_id: str | None) -> str | None:
    if not job_id:
        return None
    return _STOP_REQUESTS.get(job_id)


def _clear_stop(job_id: str) -> None:
    with _LOCK:
        _STOP_REQUESTS.pop(job_id, None)


def pause_job(job_id: str) -> bool:
    """Stop the job: no new item starts and the running transfers abort.

    Partial files stay on disk, so Resume continues them instead of starting
    from zero.
    """
    _ensure_schema()
    with _conn() as connection:
        cursor = connection.execute(
            "UPDATE download_jobs SET state='paused' WHERE id=? AND state IN ('queued','running')",
            (job_id,),
        )
        changed = cursor.rowcount > 0
    if changed:
        _request_stop(job_id, "pause")
        log.info("[core] job %s paused", job_id)
    return changed


def resume_job(job_id: str) -> bool:
    """Put a paused or interrupted job back in the queue."""
    _ensure_schema()
    now = time.time()
    with _conn() as connection:
        row = connection.execute(
            "SELECT state FROM download_jobs WHERE id=?", (job_id,)
        ).fetchone()
        if row is None or row["state"] not in {"paused", "queued", "running", "partial", "failed"}:
            return False
        connection.execute(
            """UPDATE download_jobs
                  SET state='queued', interrupted=0, finished_at=NULL, dismissed=0
                WHERE id=?""",
            (job_id,),
        )
        connection.execute(
            """UPDATE download_items
                  SET state='queued', next_try_at=0, error=NULL, updated_at=?
                WHERE job_id=? AND state='failed'""",
            (now, job_id),
        )
    _clear_stop(job_id)
    # Nothing left to run: settle now instead of waiting for the next pass.
    _settle_job(job_id)
    start()
    _WAKE.set()
    return True


def cancel_job(job_id: str) -> bool:
    """Cancel everything that has not finished yet."""
    _ensure_schema()
    now = time.time()
    with _conn() as connection:
        cursor = connection.execute(
            """UPDATE download_jobs SET state='canceled', finished_at=?
                WHERE id=? AND state NOT IN ('done','canceled')""",
            (now, job_id),
        )
        connection.execute(
            """UPDATE download_items SET state='canceled', updated_at=?
                WHERE job_id=? AND state IN ('queued','running')""",
            (now, job_id),
        )
        changed = cursor.rowcount > 0
    if changed:
        _request_stop(job_id, "cancel")
    return changed


def dismiss_job(job_id: str) -> bool:
    """Hide a finished playlist from the page that restores the latest job.

    The old page kept this marker in localStorage, which belongs to one
    browser and one port.  Storing it with the job makes the dismissal follow
    the playlist on the server.
    """
    _ensure_schema()
    with _conn() as connection:
        cursor = connection.execute(
            """UPDATE download_jobs SET dismissed=1
                WHERE id=? AND dismissed=0
                  AND state IN ('done','failed','partial','canceled')""",
            (job_id,),
        )
        return cursor.rowcount > 0


def retry_failed(job_id: str) -> int:
    """Queue the failed items of a job again and return how many were reset."""
    _ensure_schema()
    now = time.time()
    with _conn() as connection:
        cursor = connection.execute(
            """UPDATE download_items
                  SET state='queued', next_try_at=0, error=NULL, attempts=0, updated_at=?
                WHERE job_id=? AND state='failed'""",
            (now, job_id),
        )
        if cursor.rowcount:
            connection.execute(
                """UPDATE download_jobs
                      SET state='queued', finished_at=NULL, dismissed=0
                    WHERE id=? AND state IN ('failed','partial','done')""",
                (job_id,),
            )
    if cursor.rowcount:
        _clear_stop(job_id)
        start()
        _WAKE.set()
    return cursor.rowcount


# ─────────────────────────────────────────────────────────────────────────────
#  Dispatcher
# ─────────────────────────────────────────────────────────────────────────────

def start() -> None:
    """Start the dispatcher once per process."""
    global _DISPATCHER
    _ensure_schema()
    with _LOCK:
        if _DISPATCHER is not None and _DISPATCHER.is_alive():
            return
        _STOP.clear()
    # Close the lists of the previous run before a worker can pick them up.
    _recover_interrupted()
    with _LOCK:
        _DISPATCHER = threading.Thread(
            target=_dispatch_loop, name="dowflow-download-core", daemon=True
        )
        _DISPATCHER.start()
    _WAKE.set()


def _recover_interrupted() -> None:
    """Close the lists a previous run of the app left unfinished.

    The queue used to pick up where it stopped, but a restart then brought the
    old playlist back on every reopen and started it again.  A restart closes
    and hides the lists that were still running; finished and failed lists
    stay on the page as history, and every file stays on disk.  Lists created
    by this process are never touched (``_BOOT_TIME``).
    """
    global _RECOVERED
    with _LOCK:
        if _RECOVERED:
            return
        _STOP_REQUESTS.clear()
    now = time.time()
    total = 0
    try:
        with _conn() as connection:
            old = connection.execute(
                """SELECT COUNT(*) AS total FROM download_jobs
                    WHERE created_at < ? AND state IN ('queued', 'running', 'paused')""",
                (_BOOT_TIME,),
            ).fetchone()
            total = int((old["total"] if old else 0) or 0)
            if total:
                # Only the lists this restart closes leave the page.  A
                # finished list is history: it stays visible, and its files
                # are already on disk.
                connection.execute(
                    """UPDATE download_jobs SET dismissed=1
                        WHERE state IN ('queued', 'running', 'paused')
                          AND created_at < ? AND dismissed=0""",
                    (_BOOT_TIME,),
                )
                connection.execute(
                    """UPDATE download_items SET state='canceled', speed=NULL, updated_at=?
                        WHERE state IN ('queued', 'running')
                          AND job_id IN (
                              SELECT id FROM download_jobs
                               WHERE state IN ('queued', 'running', 'paused')
                                 AND created_at < ?)""",
                    (now, _BOOT_TIME),
                )
                connection.execute(
                    """UPDATE download_jobs
                          SET state='canceled', interrupted=1, finished_at=?
                        WHERE state IN ('queued', 'running', 'paused')
                          AND created_at < ?""",
                    (now, _BOOT_TIME),
                )
    except Exception as error:  # pragma: no cover - defensive
        # Keep the flag clear so the next start() retries: a database locked
        # at boot must not leave the old playlist visible for the whole run.
        log.warning("[core] recovery deferred: %s", error)
        return
    with _LOCK:
        _RECOVERED = True
    if total:
        log.info("[core] closed %s list(s) left by the previous run", total)


def _next_item() -> dict[str, Any] | None:
    """Claim one queued item, honouring the per-job and global budgets."""
    now = time.time()
    with _conn() as connection:
        rows = connection.execute(
            """SELECT i.id, i.job_id, i.url, i.position, j.parallel, j.retries,
                      j.options_json, j.kind, j.bridge_job_id
                 FROM download_items i
                 JOIN download_jobs j ON j.id = i.job_id
                WHERE i.state = 'queued'
                  AND i.next_try_at <= ?
                  AND j.state IN ('queued', 'running')
                  AND j.created_at >= ?
                ORDER BY j.created_at ASC, i.position ASC
                LIMIT 40""",
            # A list from a previous run never resumes.  Recovery closes it;
            # this guard also keeps it from starting when that close could
            # not run (database locked at boot).
            (now, _BOOT_TIME),
        ).fetchall()
        if not rows:
            return None
        running_per_job: dict[str, int] = {}
        for row in connection.execute(
            "SELECT job_id, COUNT(*) AS total FROM download_items WHERE state='running' GROUP BY job_id"
        ).fetchall():
            running_per_job[str(row["job_id"])] = int(row["total"])
        claimed = None
        for row in rows:
            job_id = str(row["job_id"])
            if running_per_job.get(job_id, 0) >= int(row["parallel"] or 1):
                continue
            cursor = connection.execute(
                "UPDATE download_items SET state='running', updated_at=? WHERE id=? AND state='queued'",
                (time.time(), row["id"]),
            )
            if cursor.rowcount != 1:
                continue
            claimed = dict(row)
            claimed["options"] = _load(row["options_json"])
            connection.execute(
                "UPDATE download_jobs SET state='running', started_at=COALESCE(started_at, ?) WHERE id=?",
                (time.time(), job_id),
            )
            _mirror(row["bridge_job_id"], status="running", message="Starting...")
            break
    return claimed


def _mirror(bridge_job_id: str | None, **fields: Any) -> None:
    """Forward a core job's state to an in-memory ``jobs`` job, if any.

    Music keeps its existing ``/jobs/<id>`` protocol; mirroring lets it benefit
    from the persistent queue without changing the Music window.
    """
    if not bridge_job_id:
        return
    try:
        from jobs import update_job

        update_job(bridge_job_id, **fields)
    except Exception:  # pragma: no cover - the bridge is best-effort
        pass


def _dispatch_loop() -> None:
    while not _STOP.is_set():
        try:
            if not _dispatch_once():
                _WAKE.wait(_DISPATCH_INTERVAL)
                _WAKE.clear()
        except Exception as error:  # pragma: no cover - dispatcher must survive
            log.error("[core] dispatcher error: %s", error, exc_info=True)
            time.sleep(1.0)


def _settle_idle_jobs() -> None:
    """Settle every job whose items are all terminal.

    Settlement must be an invariant of the dispatcher, not a side effect of a
    finishing item: a job paused while its last transfer ran, or resumed after
    all its items were already done, otherwise stayed ``queued``/``paused``
    forever and the page polled a job that could never move again.
    """
    try:
        with _conn() as connection:
            idle = [
                row["id"]
                for row in connection.execute(
                    """SELECT j.id FROM download_jobs j
                        WHERE j.state IN ('queued', 'running', 'paused')
                          AND NOT EXISTS (
                              SELECT 1 FROM download_items i
                               WHERE i.job_id = j.id
                                 AND i.state IN ('queued', 'running')
                          )"""
                ).fetchall()
            ]
    except Exception as error:  # pragma: no cover - defensive
        log.debug("[core] idle scan skipped: %s", error)
        return
    for job_id in idle:
        _settle_job(job_id)


def _dispatch_once() -> bool:
    """Start as many items as the budget allows; return True when one ran."""
    _settle_idle_jobs()
    started = False
    # A new limit builds a new semaphore with all its permits, while running
    # transfers still hold permits of the old one.  Count the live workers so
    # two lists (or a list next to Music) never exceed the shared budget.
    limit = max(1, connection_slots())
    while True:
        with _LOCK:
            live = sum(1 for thread in _ITEM_THREADS.values() if thread.is_alive())
        if live >= limit:
            return started
        semaphore = _semaphore()
        if not semaphore.acquire(blocking=False):
            return started
        item = _next_item()
        if item is None:
            semaphore.release()
            return started
        worker = threading.Thread(
            target=_run_item,
            args=(item, semaphore),
            name=f"dl-item-{item['id']}",
            daemon=True,
        )
        with _LOCK:
            _ITEM_THREADS[str(item["id"])] = worker
        worker.start()
        started = True


def _download_cancelled(reason: str) -> BaseException:
    """Build yt-dlp's own cancel exception, which aborts a transfer at once.

    yt-dlp re-raises ``DownloadCancelled`` from a progress hook instead of
    retrying it, so Pause stops the bytes that are already moving instead of
    waiting for a multi-minute transfer to finish.
    """
    message = "Paused by the user" if reason == "pause" else "Canceled by the user"
    try:
        from yt_dlp.utils import DownloadCancelled

        error: BaseException = DownloadCancelled(message)
    except Exception:  # pragma: no cover - yt-dlp always ships it
        error = RuntimeError(message)
    # The reason travels on the exception: a Resume that clears the job's stop
    # request before the worker catches it must not turn a pause into a retry.
    try:
        setattr(error, "dowflow_stop_reason", reason)
    except Exception:  # pragma: no cover - built-in exceptions accept it
        pass
    return error


def _progress_callback(
    item_id: str, bridge_job_id: str | None = None, job_id: str | None = None
) -> Callable[[dict[str, Any]], None]:
    def hook(data: dict[str, Any]) -> None:
        status = data.get("status")
        if status == "downloading":
            percent = _progress_percent(data)
            reason = _stop_reason(job_id)
            if reason:
                # Keep where the transfer stopped, so the row shows a real
                # position instead of falling back to zero.
                _write_progress(item_id, percent, None, 0.0, force=True)
                raise _download_cancelled(reason)
            _write_progress(item_id, percent, data.get("speed"), data.get("eta"))
            _mirror(
                bridge_job_id,
                status="running",
                progress=percent,
                speed=data.get("speed"),
                eta=data.get("eta"),
                message=f"Downloading {percent:.0f}%",
            )
        elif status == "finished":
            _write_progress(item_id, 99.0, None, 0.0)
            _mirror(bridge_job_id, progress=99.0, message="Finalizing / merging...")

    return hook


def _progress_percent(data: dict[str, Any]) -> float:
    """Return the percentage carried by one yt-dlp progress event."""
    total = data.get("total_bytes") or data.get("total_bytes_estimate") or 0
    done = data.get("downloaded_bytes") or 0
    if total:
        return min(99.0, done / total * 100.0)
    raw = str(data.get("_percent_str") or "").replace("%", "").strip()
    try:
        return min(99.0, float(raw))
    except ValueError:
        return 0.0


def _write_progress(
    item_id: str, percent: float, speed: Any, eta: Any, *, force: bool = False
) -> None:
    now = time.monotonic()
    with _LOCK:
        last = _LAST_PROGRESS_WRITE.get(item_id, 0.0)
        if not force and percent < 99.0 and now - last < _PROGRESS_WRITE_INTERVAL:
            return
        _LAST_PROGRESS_WRITE[item_id] = now
    try:
        with _conn() as connection:
            connection.execute(
                "UPDATE download_items SET progress=?, speed=?, eta=?, updated_at=? WHERE id=?",
                (
                    max(0.0, min(99.0, float(percent))),
                    float(speed) if isinstance(speed, (int, float)) else None,
                    float(eta) if isinstance(eta, (int, float)) else None,
                    time.time(),
                    item_id,
                ),
            )
    except Exception as error:  # pragma: no cover - progress must never kill a transfer
        log.debug("[core] progress write skipped: %s", error)


def _run_item(item: dict[str, Any], semaphore: threading.BoundedSemaphore) -> None:
    item_id = str(item["id"])
    bridge = item.get("bridge_job_id")
    options = dict(item.get("options") or {})
    runner = _runner_for(item)
    attempts = 0
    try:
        with _conn() as connection:
            row = connection.execute(
                "SELECT attempts FROM download_items WHERE id=?", (item_id,)
            ).fetchone()
            attempts = int(row["attempts"] or 0) if row else 0
        result = runner(
            item["url"], options, _progress_callback(item_id, bridge, str(item["job_id"]))
        )
        filepath = str(result.get("filepath") or "")
        relative = str(result.get("relative_path") or "")
        if not filepath and not result.get("skipped"):
            raise RuntimeError(result.get("error") or "The download produced no file.")
        final_state = "skipped" if result.get("skipped") else "done"
        title = str(result.get("title") or "").strip()
        filename = str(result.get("filename") or "") or (relative.split("/")[-1] if relative else "")
        _finish_item(
            item_id,
            state=final_state,
            title=title or filename or None,
            quality=result.get("quality_used") or result.get("quality"),
            file_path=filepath or None,
            relative=relative or None,
        )
        _mirror(
            bridge,
            status="success" if final_state == "done" else "skipped",
            progress=100.0,
            message=filename or "Done",
            result={
                "success": True,
                "skipped": final_state == "skipped",
                "filename": filename,
                "relative_path": relative,
                "title": title,
                "quality_used": result.get("quality_used"),
                "filepath": filepath,
            },
            finished_at=time.time(),
        )
    except Exception as error:
        message = _ANSI_ESCAPE.sub("", str(error)).strip() or type(error).__name__
        reason = getattr(error, "dowflow_stop_reason", None) or _stop_reason(
            str(item["job_id"])
        )
        if reason == "pause":
            _requeue_paused_item(item_id)
            log.info("[core] item %s paused; it resumes from its partial file", item_id)
            _mirror(bridge, status="running", message="Paused")
        elif reason == "cancel":
            _finish_item(item_id, state="canceled", error="Canceled by the user")
            _mirror(bridge, status="failed", message="Canceled by the user")
            log.info("[core] item %s canceled", item_id)
        elif attempts < int(item.get("retries") or 0):
            delay = min(_RETRY_MAX_SECONDS, _RETRY_BASE_SECONDS * (2 ** attempts))
            log.warning(
                "[core] item %s failed (%s); retry %d in %.1fs",
                item_id,
                message[:120],
                attempts + 1,
                delay,
            )
            with _conn() as connection:
                connection.execute(
                    """UPDATE download_items
                          SET state='queued', attempts=attempts+1, next_try_at=?,
                              error=?, updated_at=?
                        WHERE id=?""",
                    (time.time() + delay, message, time.time(), item_id),
                )
        else:
            log.error("[core] item %s failed permanently: %s", item_id, message[:200])
            _finish_item(item_id, state="failed", error=message)
            _mirror(
                bridge,
                status="failed",
                progress=100.0,
                message=message,
                error=message,
                finished_at=time.time(),
            )
    finally:
        with _LOCK:
            _ITEM_THREADS.pop(item_id, None)
            _LAST_PROGRESS_WRITE.pop(item_id, None)
        try:
            semaphore.release()
        except ValueError:  # pragma: no cover - defensive
            pass
        # Settlement belongs to the dispatcher (_settle_idle_jobs): calling it
        # here too logged every finished job twice.
        _WAKE.set()


def _requeue_paused_item(item_id: str) -> None:
    """Put a running item back in the queue, keeping its progress and file."""
    try:
        with _conn() as connection:
            connection.execute(
                """UPDATE download_items
                      SET state='queued', speed=NULL, eta=0, updated_at=?
                    WHERE id=? AND state='running'""",
                (time.time(), item_id),
            )
    except Exception as error:  # pragma: no cover - defensive
        log.warning("[core] unable to requeue item %s: %s", item_id, error)


def _finish_item(
    item_id: str,
    *,
    state: str,
    error: str | None = None,
    quality: Any = None,
    title: str | None = None,
    file_path: str | None = None,
    relative: str | None = None,
) -> None:
    """Record an item's final state, unless the user canceled it meanwhile."""
    now = time.time()
    try:
        with _conn() as connection:
            connection.execute(
                """UPDATE download_items
                      SET state=?, progress=?, speed=NULL, eta=0, error=?,
                          quality_used=?, title=COALESCE(?, title),
                          file_path=?, relative_path=?, updated_at=?
                    WHERE id=? AND state <> 'canceled'""",
                (
                    state,
                    100.0 if state in {"done", "skipped"} else 0.0,
                    error,
                    str(quality) if quality else None,
                    title,
                    file_path,
                    relative,
                    now,
                    item_id,
                ),
            )
    except Exception as write_error:  # pragma: no cover - defensive
        log.warning("[core] unable to finish item %s: %s", item_id, write_error)


def _settle_job(job_id: str) -> None:
    """Close a job once nothing is left to do."""
    try:
        with _conn() as connection:
            row = connection.execute(
                "SELECT state FROM download_jobs WHERE id=?", (job_id,)
            ).fetchone()
            if row is None or row["state"] == "canceled":
                return
            counts = _counts(connection, job_id)
            if counts["pending"]:
                # A paused job keeps its items; it only settles once the
                # transfers already running have finished.
                return
            if counts["done"] and counts["failed"]:
                state = "partial"
            elif counts["done"] or counts["skipped"]:
                state = "done"
            elif counts["canceled"]:
                state = "canceled"
            else:
                state = "failed"
            connection.execute(
                "UPDATE download_jobs SET state=?, finished_at=? WHERE id=?",
                (state, time.time(), job_id),
            )
        log.info(
            "[core] job %s finished (%s): %d done, %d failed, %d skipped",
            job_id,
            state,
            counts["done"],
            counts["failed"],
            counts["skipped"],
        )
    except Exception as error:  # pragma: no cover - defensive
        log.debug("[core] settle skipped: %s", error)
        return
    # A finished job no longer needs its in-process runner; a retry falls back
    # to the kind-aware runner, which is what a restarted process uses too.
    with _LOCK:
        _RUNNERS.pop(job_id, None)
        _STOP_REQUESTS.pop(job_id, None)


def _runner_for(item: dict[str, Any]) -> Callable[..., dict[str, Any]]:
    """Pick the runner for an item, including after a restart.

    ``_RUNNERS`` only lives in memory, so a job resumed by a new process has no
    registered runner.  Choosing it from the job kind keeps Music's artwork and
    metadata on resume instead of silently falling back to plain audio.
    """
    runner = _RUNNERS.get(str(item["job_id"]))
    if runner is not None:
        return runner
    if str(item.get("kind") or "") == "music":
        return music_runner
    return _default_runner


def music_runner(url: str, options: dict[str, Any], progress) -> dict[str, Any]:
    """Run one item through the Music entry point (audio, artwork, index)."""
    from music import download_music_track

    return download_music_track(
        url,
        output_path=options.get("output_path"),
        audio_format=options.get("audio_format", "mp3"),
        with_cover=bool(options.get("with_cover", True)),
        title=options.get("title"),
        artist=options.get("artist"),
        progress_hook=progress,
    )


def _default_runner(url: str, options: dict[str, Any], progress) -> dict[str, Any]:
    """Run one item through the existing yt-dlp entry point."""
    from playlist import download_media

    return download_media(
        url,
        output_path=options.get("output_path") or None,
        download_type=options.get("type", "video"),
        quality=options.get("quality", "best"),
        video_format=options.get("video_format", "mp4"),
        audio_format=options.get("audio_format", "mp3"),
        language=options.get("language") or None,
        write_subtitles=bool(options.get("write_subtitles")),
        adaptive_quality=bool(options.get("adaptive_quality", True)),
        ratelimit=options.get("ratelimit") or None,
        # A queue item must obey Pause: no external downloader, because aria2c
        # reports no progress and can therefore never be interrupted.
        interruptible=True,
        progress_hook=progress,
    )


def shutdown() -> None:
    """Stop the dispatcher and wait for it (tests and clean shutdowns)."""
    global _DISPATCHER
    _STOP.set()
    _WAKE.set()
    thread = _DISPATCHER
    if thread is not None and thread.is_alive() and thread is not threading.current_thread():
        thread.join(timeout=2.0)
    with _LOCK:
        if _DISPATCHER is thread:
            _DISPATCHER = None
        workers = list(_ITEM_THREADS.values())
    current = threading.current_thread()
    for worker in workers:
        if worker.is_alive() and worker is not current:
            worker.join(timeout=2.0)


__all__ = [
    "MAX_ITEMS_PER_JOB",
    "add_local_items",
    "append_items",
    "cancel_job",
    "connection_slots",
    "dismiss_job",
    "effective_parallel",
    "enqueue",
    "item_thumbnail",
    "item_title_hint",
    "job_detail",
    "job_summary",
    "list_jobs",
    "music_runner",
    "parallel_limit",
    "pause_job",
    "resume_job",
    "retry_failed",
    "shutdown",
    "slot",
    "start",
]
