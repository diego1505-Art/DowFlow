"""SQLite store for DowFlow's native Source Manager.

This is an additive database (``dowflow-sources.db`` by default, next to the
configured ``dowflow.db``), never the existing database or the Stremio library.
Schema changes are additive and
the unique infohash gives deduplication at the database boundary, including for
pasted hash lists.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import time
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urlsplit, urlunsplit

from ..delivery.config import SOURCE_DEBRID_PROVIDERS
from .providers import JOB_STATES
from .torrents import is_video_path, normalize_hash, to_magnet_uri

SCHEMA_VERSION = 4
MAX_TEXT = 500


class SourceError(ValueError):
    """Base error for the Source Manager."""


class SourceValidationError(SourceError):
    """The caller supplied invalid source data."""


class SourceNotFound(SourceError):
    """The requested source or collection does not exist."""


class SourceConflict(SourceError):
    """The operation conflicts with an existing source or collection."""


@dataclass(frozen=True)
class SourceRecord:
    id: int
    infohash: str
    magnet_uri: str
    display_name: str
    size_bytes: int
    provider: str
    metadata: dict[str, Any]
    created_at: float
    last_seen_at: float

    def public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "infohash": self.infohash,
            "magnet_uri": self.magnet_uri,
            "display_name": self.display_name or self.infohash,
            "size_bytes": self.size_bytes,
            "provider": self.provider,
            "metadata": dict(self.metadata),
            "created_at": _iso(self.created_at),
            "last_seen_at": _iso(self.last_seen_at),
        }


def _iso(value: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(value))


def _safe_text(value: Any, limit: int = MAX_TEXT) -> str:
    if value is None:
        return ""
    return str(value).strip()[:limit]


def _safe_size(value: Any) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return 0
    return max(0, min(parsed, 10**15))


def _optional_index(value: Any) -> int | None:
    if value in (None, ""):
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if 0 <= parsed <= 10_000 else None


def _optional_year(value: Any) -> int | None:
    if value in (None, ""):
        return None
    try:
        parsed = int(str(value)[:4])
    except (TypeError, ValueError):
        return None
    return parsed if 1800 <= parsed <= 2200 else None


def _normalize_source_url(value: Any) -> str:
    """Keep a list URL stable without its fragment or credentials.

    A DMM URL carries the whole list in its fragment.  Storing that fragment
    would duplicate a potentially 12 MiB payload in the database and in every
    backup, while the URL *path* is the stable identity of a list version.
    """
    text = _safe_text(value, 2_000)
    if not text:
        return ""
    try:
        parsed = urlsplit(text)
    except ValueError:
        return ""
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return ""
    host = parsed.hostname or ""
    if not host:
        return ""
    try:
        port = parsed.port
    except ValueError:
        port = None
    netloc = host.lower()
    if port and port not in {80, 443}:
        netloc = f"{netloc}:{port}"
    path = parsed.path or "/"
    return urlunsplit((parsed.scheme.lower(), netloc, path, parsed.query, ""))[:2_000]


def _hashlist_key(
    list_title: Any = "",
    source_url: Any = "",
    *,
    fallback_text: str = "",
) -> str:
    """Stable identity for one imported list.

    A URL path is the best identity when available.  Otherwise the list title
    is used, which keeps a modified list with the same title replaceable.  A
    nameless raw payload gets a content hash, so importing it twice is still
    idempotent (a modified nameless payload intentionally becomes a new list).
    """
    url = _normalize_source_url(source_url)
    if url:
        return f"url:{url}"[:1_000]
    title = _safe_text(list_title, MAX_TEXT).strip().casefold()
    if title:
        return f"title:{title}"[:1_000]
    if fallback_text:
        digest = hashlib.sha256(fallback_text.encode("utf-8", "replace")).hexdigest()
        return f"payload:{digest}"
    return ""


def _metadata(value: dict[str, Any] | None) -> str:
    if not isinstance(value, dict):
        return "{}"
    # Only JSON values the Source Manager can reliably expose later.
    clean: dict[str, Any] = {}
    for key, item in value.items():
        if not isinstance(key, str) or len(key) > 60:
            continue
        if isinstance(item, (str, int, float, bool)) or item is None:
            clean[key] = item if not isinstance(item, str) else item[:2000]
        elif isinstance(item, list):
            clean[key] = [
                str(entry)[:2000]
                for entry in item[:50]
                if isinstance(entry, (str, int, float))
            ]
    return json.dumps(clean, ensure_ascii=False, separators=(",", ":"))


class SourceStore:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._backup_before_schema_v3()
        self._backup_before_schema_v4()
        self._initialize()

    def _backup_before_schema_v3(self) -> None:
        """Make and verify a copy before adding A4.1 list memberships.

        The memberships table is additive, but a user database may already
        contain hashes and resolved links.  A consistent SQLite backup (which
        includes WAL content) is therefore taken once, and the migration is
        refused if the copy does not pass ``integrity_check``.
        """
        if not self.path.is_file():
            return
        try:
            with closing(sqlite3.connect(str(self.path), timeout=10)) as connection:
                exists = connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' "
                    "AND name = 'dmm_hashlist_memberships'"
                ).fetchone()
        except sqlite3.Error as exc:
            # Never migrate a database we cannot read and back up.
            raise SourceError(
                f"base des sources illisible avant migration ({exc})"
            ) from exc
        if exists is not None:
            return

        backup = self.path.with_name(
            f"{self.path.name}.bak-a41-{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"
        )
        try:
            with closing(sqlite3.connect(str(self.path), timeout=10)) as source:
                with closing(sqlite3.connect(str(backup), timeout=10)) as destination:
                    source.backup(destination)
                    integrity = destination.execute(
                        "PRAGMA integrity_check"
                    ).fetchone()
            valid = bool(integrity and integrity[0] == "ok")
        except (OSError, sqlite3.Error) as exc:
            valid = False
            error = exc
        else:
            error = None
        if not valid:
            try:
                backup.unlink(missing_ok=True)
            except OSError:
                pass
            detail = f" ({error})" if error else ""
            raise SourceError(
                f"sauvegarde de la base des sources impossible ou invalide{detail}"
            )
        try:
            os.chmod(backup, 0o600)
        except OSError:
            pass

    def _backup_before_schema_v4(self) -> None:
        """Back up and verify a database before adding B2.1a tables.

        ``debrid_files`` and ``debrid_jobs`` are additive, but an existing
        database may already hold resolved URLs.  A consistent SQLite backup
        (including WAL content) is taken once; the migration is refused if the
        copy does not pass ``integrity_check``.
        """
        if not self.path.is_file():
            return
        try:
            with closing(sqlite3.connect(str(self.path), timeout=10)) as connection:
                sources = connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' "
                    "AND name = 'sources'"
                ).fetchone()
                exists = connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' "
                    "AND name = 'debrid_files'"
                ).fetchone()
        except sqlite3.Error as exc:
            raise SourceError(
                f"base des sources illisible avant migration ({exc})"
            ) from exc
        if sources is None or exists is not None:
            return

        backup = self.path.with_name(
            f"{self.path.name}.bak-b21a-{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"
        )
        try:
            with closing(sqlite3.connect(str(self.path), timeout=10)) as source:
                with closing(sqlite3.connect(str(backup), timeout=10)) as destination:
                    source.backup(destination)
                    integrity = destination.execute(
                        "PRAGMA integrity_check"
                    ).fetchone()
            valid = bool(integrity and integrity[0] == "ok")
        except (OSError, sqlite3.Error) as exc:
            valid = False
            error = exc
        else:
            error = None
        if not valid:
            try:
                backup.unlink(missing_ok=True)
            except OSError:
                pass
            detail = f" ({error})" if error else ""
            raise SourceError(
                f"sauvegarde de la base des sources impossible ou invalide{detail}"
            )
        try:
            os.chmod(backup, 0o600)
        except OSError:
            pass

    @contextmanager
    def _connect(self):
        connection = sqlite3.connect(str(self.path), timeout=10)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("PRAGMA busy_timeout = 10000")
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def _initialize(self) -> None:
        with self._connect() as connection:
            # WAL lets the FastAPI threadpool read while a resolve writes the
            # files and links of another source. The mode is persistent.
            connection.execute("PRAGMA journal_mode = WAL")
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS source_schema (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sources (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    infohash TEXT NOT NULL UNIQUE,
                    magnet_uri TEXT NOT NULL,
                    display_name TEXT NOT NULL DEFAULT '',
                    size_bytes INTEGER NOT NULL DEFAULT 0,
                    provider TEXT NOT NULL DEFAULT '',
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    created_at REAL NOT NULL,
                    last_seen_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS sources_last_seen
                    ON sources(last_seen_at DESC);
                CREATE TABLE IF NOT EXISTS source_files (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_id INTEGER NOT NULL
                        REFERENCES sources(id) ON DELETE CASCADE,
                    file_index INTEGER NOT NULL,
                    path TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL DEFAULT 0,
                    is_video INTEGER NOT NULL DEFAULT 0,
                    UNIQUE(source_id, file_index)
                );
                CREATE INDEX IF NOT EXISTS source_files_source
                    ON source_files(source_id, file_index);
                CREATE TABLE IF NOT EXISTS collections (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL COLLATE NOCASE UNIQUE,
                    description TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS collection_sources (
                    collection_id INTEGER NOT NULL
                        REFERENCES collections(id) ON DELETE CASCADE,
                    source_id INTEGER NOT NULL
                        REFERENCES sources(id) ON DELETE CASCADE,
                    added_at REAL NOT NULL,
                    PRIMARY KEY (collection_id, source_id)
                );
                CREATE TABLE IF NOT EXISTS debrid_links (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_id INTEGER NOT NULL
                        REFERENCES sources(id) ON DELETE CASCADE,
                    provider TEXT NOT NULL,
                    file_index INTEGER NOT NULL,
                    url TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL DEFAULT 0,
                    expires_at REAL NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL,
                    UNIQUE(source_id, provider, file_index)
                );
                CREATE INDEX IF NOT EXISTS debrid_links_source
                    ON debrid_links(source_id, provider);
                CREATE TABLE IF NOT EXISTS debrid_files (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_id INTEGER NOT NULL
                        REFERENCES sources(id) ON DELETE CASCADE,
                    provider TEXT NOT NULL,
                    provider_file_id TEXT NOT NULL,
                    path TEXT NOT NULL DEFAULT '',
                    size_bytes INTEGER NOT NULL DEFAULT 0,
                    bep3_index INTEGER,
                    mapping TEXT NOT NULL DEFAULT 'unmatched',
                    reason TEXT NOT NULL DEFAULT '',
                    url TEXT NOT NULL DEFAULT '',
                    expires_at REAL NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    UNIQUE(source_id, provider, provider_file_id)
                );
                CREATE INDEX IF NOT EXISTS debrid_files_source
                    ON debrid_files(source_id, provider, bep3_index);
                CREATE TABLE IF NOT EXISTS debrid_jobs (
                    id TEXT PRIMARY KEY,
                    source_id INTEGER NOT NULL
                        REFERENCES sources(id) ON DELETE CASCADE,
                    provider TEXT NOT NULL,
                    provider_id TEXT NOT NULL DEFAULT '',
                    state TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    wait_until REAL NOT NULL DEFAULT 0,
                    message TEXT NOT NULL DEFAULT '',
                    error_kind TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    UNIQUE(source_id, provider)
                );
                CREATE INDEX IF NOT EXISTS debrid_jobs_source
                    ON debrid_jobs(source_id, provider);
                CREATE TABLE IF NOT EXISTS dmm_hashlist (
                    infohash TEXT PRIMARY KEY,
                    filename TEXT NOT NULL DEFAULT '',
                    bytes INTEGER NOT NULL DEFAULT 0,
                    list_title TEXT NOT NULL DEFAULT '',
                    source_url TEXT NOT NULL DEFAULT '',
                    imdb_id TEXT NOT NULL DEFAULT '',
                    title TEXT NOT NULL DEFAULT '',
                    year INTEGER,
                    season INTEGER,
                    episode INTEGER,
                    added_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS dmm_hashlist_imdb
                    ON dmm_hashlist(imdb_id, bytes DESC);
                CREATE TABLE IF NOT EXISTS dmm_hashlist_memberships (
                    list_key TEXT NOT NULL,
                    infohash TEXT NOT NULL,
                    list_title TEXT NOT NULL DEFAULT '',
                    source_url TEXT NOT NULL DEFAULT '',
                    added_at REAL NOT NULL,
                    PRIMARY KEY (list_key, infohash)
                );
                CREATE INDEX IF NOT EXISTS dmm_hashlist_membership_hash
                    ON dmm_hashlist_memberships(infohash);
                """
            )
            # Upgrade an A4 database without touching its hash rows: recreate
            # the list memberships from the old title/URL stamps once.
            if connection.execute(
                "SELECT COUNT(*) FROM dmm_hashlist_memberships"
            ).fetchone()[0] == 0:
                rows = connection.execute(
                    "SELECT infohash, list_title, source_url, added_at "
                    "FROM dmm_hashlist"
                ).fetchall()
                for row in rows:
                    key = _hashlist_key(row["list_title"], row["source_url"])
                    if not key:
                        continue
                    connection.execute(
                        """
                        INSERT OR IGNORE INTO dmm_hashlist_memberships(
                            list_key, infohash, list_title, source_url, added_at
                        ) VALUES (?, ?, ?, ?, ?)
                        """,
                        (
                            key,
                            str(row["infohash"]),
                            _safe_text(row["list_title"]),
                            _normalize_source_url(row["source_url"]),
                            float(row["added_at"]),
                        ),
                    )
            connection.execute(
                "INSERT OR REPLACE INTO source_schema(key, value) VALUES('version', ?)",
                (str(SCHEMA_VERSION),),
            )

    @staticmethod
    def _require_source(connection: sqlite3.Connection, source_id: int) -> None:
        """Check existence inside the caller's write transaction.

        ``get_source`` opens its own connection; using it before a write left a
        window where a concurrent delete turned the insert into a raw foreign
        key error instead of SourceNotFound.
        """
        row = connection.execute(
            "SELECT id FROM sources WHERE id = ?", (int(source_id),)
        ).fetchone()
        if row is None:
            raise SourceNotFound("source introuvable")

    @staticmethod
    def _origin_is_hashlist(metadata_json: str) -> bool:
        try:
            metadata = json.loads(metadata_json or "{}")
        except (TypeError, ValueError):
            return False
        return isinstance(metadata, dict) and metadata.get("origin") == "dmm_hashlist"

    @staticmethod
    def _delete_orphan_hashlist(
        connection: sqlite3.Connection,
        infohash: str,
    ) -> bool:
        """Delete index/source rows only when no imported list still owns them."""
        still_owned = connection.execute(
            "SELECT 1 FROM dmm_hashlist_memberships WHERE infohash = ? LIMIT 1",
            (infohash,),
        ).fetchone()
        if still_owned is not None:
            return False
        source = connection.execute(
            "SELECT id, metadata_json FROM sources WHERE infohash = ?",
            (infohash,),
        ).fetchone()
        if source is not None and SourceStore._origin_is_hashlist(
            str(source["metadata_json"] or "")
        ):
            connection.execute("DELETE FROM sources WHERE id = ?", (int(source["id"]),))
        cursor = connection.execute(
            "DELETE FROM dmm_hashlist WHERE infohash = ?", (infohash,)
        )
        return cursor.rowcount > 0

    @staticmethod
    def _record(row: sqlite3.Row) -> SourceRecord:
        try:
            metadata = json.loads(row["metadata_json"] or "{}")
        except (ValueError, TypeError):
            metadata = {}
        return SourceRecord(
            id=int(row["id"]),
            infohash=str(row["infohash"]),
            magnet_uri=str(row["magnet_uri"]),
            display_name=str(row["display_name"] or ""),
            size_bytes=int(row["size_bytes"] or 0),
            provider=str(row["provider"] or ""),
            metadata=metadata if isinstance(metadata, dict) else {},
            created_at=float(row["created_at"]),
            last_seen_at=float(row["last_seen_at"]),
        )

    def add_source(
        self,
        infohash: str,
        magnet_uri: str,
        *,
        display_name: str = "",
        size_bytes: int = 0,
        provider: str = "",
        metadata: dict[str, Any] | None = None,
    ) -> tuple[SourceRecord, bool]:
        normalized = normalize_hash(infohash)
        if not normalized:
            raise SourceValidationError("infohash SHA-1 invalide")
        magnet = _safe_text(magnet_uri, 20_000)
        if not magnet.lower().startswith("magnet:"):
            raise SourceValidationError("magnet URI invalide")
        now = time.time()
        name = _safe_text(display_name, 500)
        provider_name = _safe_text(provider, 40).lower()
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                "SELECT id FROM sources WHERE infohash = ?", (normalized,)
            ).fetchone()
            if existing:
                connection.execute(
                    """
                    UPDATE sources SET
                        magnet_uri = ?,
                        display_name = CASE WHEN display_name = '' THEN ? ELSE display_name END,
                        size_bytes = CASE WHEN size_bytes = 0 THEN ? ELSE size_bytes END,
                        provider = CASE WHEN provider = '' THEN ? ELSE provider END,
                        metadata_json = CASE WHEN metadata_json = '{}' THEN ? ELSE metadata_json END,
                        last_seen_at = ?
                    WHERE id = ?
                    """,
                    (
                        magnet,
                        name,
                        _safe_size(size_bytes),
                        provider_name,
                        _metadata(metadata),
                        now,
                        int(existing["id"]),
                    ),
                )
                row = connection.execute(
                    "SELECT * FROM sources WHERE id = ?", (int(existing["id"]),)
                ).fetchone()
                return self._record(row), False
            cursor = connection.execute(
                """
                INSERT INTO sources(
                    infohash, magnet_uri, display_name, size_bytes, provider,
                    metadata_json, created_at, last_seen_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    normalized,
                    magnet,
                    name,
                    _safe_size(size_bytes),
                    provider_name,
                    _metadata(metadata),
                    now,
                    now,
                ),
            )
            row = connection.execute(
                "SELECT * FROM sources WHERE id = ?", (int(cursor.lastrowid),)
            ).fetchone()
            return self._record(row), True

    def get_source(self, source_id: int) -> SourceRecord | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM sources WHERE id = ?", (int(source_id),)
            ).fetchone()
        return self._record(row) if row else None

    def require_source(self, source_id: int) -> SourceRecord:
        record = self.get_source(source_id)
        if record is None:
            raise SourceNotFound("source introuvable")
        return record

    def list_sources(
        self,
        *,
        limit: int = 200,
        query: str = "",
        collection_id: int | None = None,
    ) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 1000))
        clauses: list[str] = []
        parameters: list[Any] = []
        term = _safe_text(query, 200)
        if term:
            clauses.append(
                "(s.display_name LIKE ? OR s.infohash LIKE ? OR EXISTS ("
                "SELECT 1 FROM source_files f WHERE f.source_id = s.id "
                "AND f.path LIKE ?))"
            )
            parameters.extend([f"%{term}%", f"%{term}%", f"%{term}%"])
        if collection_id is not None:
            clauses.append(
                "EXISTS (SELECT 1 FROM collection_sources cs "
                "WHERE cs.source_id = s.id AND cs.collection_id = ?)"
            )
            parameters.append(int(collection_id))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        parameters.append(limit)
        with self._connect() as connection:
            rows = connection.execute(
                f"""
                SELECT s.*,
                    (SELECT COUNT(*) FROM source_files f WHERE f.source_id = s.id)
                        AS file_count,
                    (SELECT COUNT(*) FROM source_files f
                        WHERE f.source_id = s.id AND f.is_video = 1) AS video_count,
                    (SELECT COUNT(*) FROM debrid_links d WHERE d.source_id = s.id)
                        AS link_count
                FROM sources s
                {where}
                ORDER BY s.last_seen_at DESC, s.id DESC
                LIMIT ?
                """,
                parameters,
            ).fetchall()
        return [
            {
                **self._record(row).public(),
                "file_count": int(row["file_count"] or 0),
                "video_count": int(row["video_count"] or 0),
                "link_count": int(row["link_count"] or 0),
            }
            for row in rows
        ]

    def delete_source(self, source_id: int) -> bool:
        """Delete a source and its hash-list index row, if it owns one.

        A hash-list source is exposed both as a normal ``sources`` row and in
        ``dmm_hashlist``.  Keeping the index row after the source disappears
        made a deleted entry still searchable, so the two are removed together.
        """
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT infohash, metadata_json FROM sources WHERE id = ?",
                (int(source_id),),
            ).fetchone()
            if row is None:
                return False
            cursor = connection.execute(
                "DELETE FROM sources WHERE id = ?", (int(source_id),)
            )
            # A source can be imported as a magnet first and then belong to a
            # DMM list.  Its metadata_json does not necessarily say
            # ``origin=dmm_hashlist`` in that order, so the index rows must be
            # removed independently of that marker.  Otherwise a deleted
            # source remained searchable through hash/IMDb.
            infohash = str(row["infohash"])
            connection.execute(
                "DELETE FROM dmm_hashlist_memberships WHERE infohash = ?",
                (infohash,),
            )
            connection.execute(
                "DELETE FROM dmm_hashlist WHERE infohash = ?", (infohash,)
            )
        return cursor.rowcount > 0

    @staticmethod
    def _save_files(
        connection: sqlite3.Connection,
        source_id: int,
        files: Iterable[dict[str, Any]],
    ) -> int:
        saved = 0
        for file in files:
            if not isinstance(file, dict):
                continue
            try:
                index = int(file.get("index", file.get("file_index", -1)))
            except (TypeError, ValueError):
                continue
            if index < 0:
                continue
            path = _safe_text(file.get("path") or file.get("name"), 2000)
            if not path:
                continue
            video = file.get("is_video")
            is_video = bool(video) if isinstance(video, bool) else is_video_path(path)
            connection.execute(
                """
                INSERT INTO source_files(source_id, file_index, path, size_bytes, is_video)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(source_id, file_index) DO UPDATE SET
                    path = excluded.path,
                    size_bytes = excluded.size_bytes,
                    is_video = excluded.is_video
                """,
                (
                    int(source_id),
                    index,
                    path,
                    _safe_size(file.get("size_bytes") or file.get("size")),
                    1 if is_video else 0,
                ),
            )
            saved += 1
        return saved

    def replace_files(
        self,
        source_id: int,
        files: Iterable[dict[str, Any]],
        *,
        prune: bool = False,
    ) -> int:
        with self._connect() as connection:
            self._require_source(connection, source_id)
            if prune:
                connection.execute(
                    "DELETE FROM source_files WHERE source_id = ?", (int(source_id),)
                )
            return self._save_files(connection, source_id, files)

    def apply_metadata(
        self,
        source_id: int,
        *,
        name: str = "",
        total_size: int = 0,
        files: Iterable[dict[str, Any]] = (),
        metadata: dict[str, Any] | None = None,
    ) -> SourceRecord:
        """Atomically replace a source's physical file list and size.

        Called only after a complete metadata response (a `.torrent` import or
        a verified BEP-9 download).  A partial response must never prune the
        previous list, so the caller validates before reaching this method.
        """
        clean_name = _safe_text(name, 500)
        now = time.time()
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._require_source(connection, source_id)
            row = connection.execute(
                "SELECT * FROM sources WHERE id = ?", (int(source_id),)
            ).fetchone()
            try:
                merged = json.loads(row["metadata_json"] or "{}")
            except (TypeError, ValueError):
                merged = {}
            if not isinstance(merged, dict):
                merged = {}
            if isinstance(metadata, dict):
                merged.update(metadata)
            if merged.get("metadata_source") not in {"bep9", "torrent"}:
                merged["metadata_source"] = "bep9"
            merged["metadata_at"] = _iso(now)
            connection.execute(
                """
                UPDATE sources SET
                    display_name = CASE WHEN ? <> '' THEN ? ELSE display_name END,
                    size_bytes = CASE WHEN ? > 0 THEN ? ELSE size_bytes END,
                    metadata_json = ?,
                    last_seen_at = ?
                WHERE id = ?
                """,
                (
                    clean_name,
                    clean_name,
                    _safe_size(total_size),
                    _safe_size(total_size),
                    _metadata(merged),
                    now,
                    int(source_id),
                ),
            )
            connection.execute(
                "DELETE FROM source_files WHERE source_id = ?", (int(source_id),)
            )
            self._save_files(connection, source_id, files)
            row = connection.execute(
                "SELECT * FROM sources WHERE id = ?", (int(source_id),)
            ).fetchone()
        return self._record(row)

    def get_files(self, source_id: int) -> list[dict[str, Any]]:
        self.require_source(source_id)
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM source_files WHERE source_id = ? ORDER BY file_index",
                (int(source_id),),
            ).fetchall()
        return [
            {
                "index": int(row["file_index"]),
                "path": str(row["path"]),
                "size_bytes": int(row["size_bytes"] or 0),
                "is_video": bool(row["is_video"]),
            }
            for row in rows
        ]

    def find_source_by_hash(self, infohash: str) -> SourceRecord | None:
        """Return the source owning ``infohash`` without raising when absent.

        The stream path asks this for every hash it sees, so a missing hash is
        a normal answer, not an error.
        """
        normalized = normalize_hash(infohash)
        if not normalized:
            return None
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM sources WHERE infohash = ?", (normalized,)
            ).fetchone()
        return self._record(row) if row is not None else None

    def hash_references(self, infohash: str) -> dict[str, int]:
        """Count every DowFlow row that still points at one infohash.

        Used before destroying a Streaming Server engine: a hash kept by an
        imported DMM list is still playable even when its source row is gone.
        """
        normalized = normalize_hash(infohash)
        if not normalized:
            return {"sources": 0, "hashlist": 0, "hashlist_memberships": 0}
        with self._connect() as connection:
            sources = connection.execute(
                "SELECT COUNT(*) FROM sources WHERE infohash = ?", (normalized,)
            ).fetchone()[0]
            listed = connection.execute(
                "SELECT COUNT(*) FROM dmm_hashlist WHERE infohash = ?", (normalized,)
            ).fetchone()[0]
            memberships = connection.execute(
                "SELECT COUNT(*) FROM dmm_hashlist_memberships WHERE infohash = ?",
                (normalized,),
            ).fetchone()[0]
        return {
            "sources": int(sources),
            "hashlist": int(listed),
            "hashlist_memberships": int(memberships),
        }

    def set_selected_file(self, source_id: int, file_index: int) -> SourceRecord:
        """Persist one explicit BEP-3 file choice without a schema migration.

        The choice lives in ``metadata_json`` because the original file index is
        already the stable identity in ``source_files``.  A non-video or missing
        index is refused rather than silently selecting the largest video.
        """
        try:
            index = int(file_index)
        except (TypeError, ValueError) as exc:
            raise SourceValidationError("index de fichier invalide") from exc
        if index < 0:
            raise SourceValidationError("index de fichier invalide")
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._require_source(connection, source_id)
            file = connection.execute(
                "SELECT file_index, is_video FROM source_files "
                "WHERE source_id = ? AND file_index = ?",
                (int(source_id), index),
            ).fetchone()
            if file is None:
                raise SourceValidationError("fichier introuvable pour cette source")
            if not bool(file["is_video"]):
                raise SourceValidationError("le fichier sélectionné n'est pas une vidéo")
            row = connection.execute(
                "SELECT * FROM sources WHERE id = ?", (int(source_id),)
            ).fetchone()
            try:
                metadata = json.loads(row["metadata_json"] or "{}")
            except (TypeError, ValueError):
                metadata = {}
            if not isinstance(metadata, dict):
                metadata = {}
            metadata["selected_file_index"] = index
            connection.execute(
                "UPDATE sources SET metadata_json = ?, last_seen_at = ? WHERE id = ?",
                (_metadata(metadata), time.time(), int(source_id)),
            )
            row = connection.execute(
                "SELECT * FROM sources WHERE id = ?", (int(source_id),)
            ).fetchone()
        return self._record(row)

    def save_provider_files(
        self,
        source_id: int,
        provider: str,
        files: Iterable[dict[str, Any]],
        *,
        replace: bool = True,
    ) -> int:
        """Persist the provider's own file list and its BEP-3 mapping.

        This table is deliberately separate from ``source_files``: the BEP-3
        list stays authoritative and a provider id is never written into it.
        A manual (``explicit``) mapping is preserved while the provider file's
        path and size are unchanged, so a re-resolve does not undo the user's
        choice.
        """
        provider_name = _safe_text(provider, 40).lower()
        if not provider_name:
            raise SourceValidationError("provider requis")
        now = time.time()
        saved = 0
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._require_source(connection, source_id)
            existing = {
                str(row["provider_file_id"]): row
                for row in connection.execute(
                    "SELECT * FROM debrid_files WHERE source_id = ? AND provider = ?",
                    (int(source_id), provider_name),
                ).fetchall()
            }
            incoming: set[str] = set()
            for file in files:
                if not isinstance(file, dict):
                    continue
                provider_file_id = _safe_text(
                    file.get("provider_file_id")
                    or file.get("id")
                    or file.get("index"),
                    120,
                )
                if not provider_file_id:
                    continue
                path = _safe_text(file.get("path") or file.get("name"), 2_000)
                size_bytes = _safe_size(file.get("size_bytes") or file.get("size"))
                index = _optional_index(file.get("bep3_index", file.get("file_index")))
                mapping = _safe_text(file.get("mapping") or "", 40).lower() or "unmatched"
                reason = _safe_text(file.get("reason") or "", 300)
                prior = existing.get(provider_file_id)
                if (
                    prior is not None
                    and str(prior["mapping"]) == "explicit"
                    and prior["bep3_index"] is not None
                    and str(prior["path"]) == path
                    and int(prior["size_bytes"] or 0) == size_bytes
                ):
                    index = int(prior["bep3_index"])
                    mapping = "explicit"
                    reason = ""
                url = _safe_text(file.get("url"), 20_000)
                if not url.startswith(("http://", "https://")):
                    url = ""
                try:
                    expiry = max(0.0, float(file.get("expires_at") or 0))
                except (TypeError, ValueError):
                    expiry = 0.0
                connection.execute(
                    """
                    INSERT INTO debrid_files(
                        source_id, provider, provider_file_id, path, size_bytes,
                        bep3_index, mapping, reason, url, expires_at,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(source_id, provider, provider_file_id) DO UPDATE SET
                        path = excluded.path,
                        size_bytes = excluded.size_bytes,
                        bep3_index = excluded.bep3_index,
                        mapping = excluded.mapping,
                        reason = excluded.reason,
                        url = excluded.url,
                        expires_at = excluded.expires_at,
                        updated_at = excluded.updated_at
                    """,
                    (
                        int(source_id),
                        provider_name,
                        provider_file_id,
                        path,
                        size_bytes,
                        index,
                        mapping,
                        reason,
                        url,
                        expiry,
                        now,
                        now,
                    ),
                )
                incoming.add(provider_file_id)
                saved += 1
            if replace:
                if incoming:
                    placeholders = ",".join("?" for _ in incoming)
                    connection.execute(
                        f"DELETE FROM debrid_files WHERE source_id = ? "
                        f"AND provider = ? AND provider_file_id NOT IN ({placeholders})",
                        (int(source_id), provider_name, *sorted(incoming)),
                    )
                else:
                    connection.execute(
                        "DELETE FROM debrid_files WHERE source_id = ? AND provider = ?",
                        (int(source_id), provider_name),
                    )
        return saved

    def get_provider_files(
        self, source_id: int, provider: str = ""
    ) -> list[dict[str, Any]]:
        self.require_source(source_id)
        clauses = ["source_id = ?"]
        parameters: list[Any] = [int(source_id)]
        provider_name = _safe_text(provider, 40).lower()
        if provider_name:
            clauses.append("provider = ?")
            parameters.append(provider_name)
        with self._connect() as connection:
            rows = connection.execute(
                f"SELECT * FROM debrid_files WHERE {' AND '.join(clauses)} "
                "ORDER BY provider, (bep3_index IS NULL), bep3_index, path",
                parameters,
            ).fetchall()
        return [self._provider_file(row) for row in rows]

    @staticmethod
    def _provider_file(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "provider": str(row["provider"]),
            "provider_file_id": str(row["provider_file_id"]),
            "path": str(row["path"]),
            "size_bytes": int(row["size_bytes"] or 0),
            "file_index": (
                int(row["bep3_index"]) if row["bep3_index"] is not None else None
            ),
            "mapping": str(row["mapping"]),
            "reason": str(row["reason"]),
            "url": str(row["url"]),
            "expires_at": (
                _iso(float(row["expires_at"])) if row["expires_at"] else ""
            ),
            "is_video": is_video_path(str(row["path"])),
            "confirmed": str(row["mapping"])
            in {"path_size", "suffix_size", "basename_size", "path", "explicit"}
            and row["bep3_index"] is not None,
        }

    def set_provider_file_mapping(
        self,
        source_id: int,
        provider: str,
        provider_file_id: str,
        file_index: int,
        *,
        url: str = "",
        expires_at: float = 0,
    ) -> dict[str, Any]:
        """Bind one provider file to one authoritative BEP-3 video index."""
        provider_name = _safe_text(provider, 40).lower()
        provider_file_id = _safe_text(provider_file_id, 120)
        try:
            index = int(file_index)
        except (TypeError, ValueError) as exc:
            raise SourceValidationError("index de fichier invalide") from exc
        if not provider_name:
            raise SourceValidationError("provider requis")
        if not provider_file_id:
            raise SourceValidationError("fichier provider requis")
        if index < 0:
            raise SourceValidationError("index de fichier invalide")
        now = time.time()
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._require_source(connection, source_id)
            target = connection.execute(
                "SELECT file_index, is_video FROM source_files "
                "WHERE source_id = ? AND file_index = ?",
                (int(source_id), index),
            ).fetchone()
            if target is None:
                raise SourceValidationError("fichier introuvable pour cette source")
            if not bool(target["is_video"]):
                raise SourceValidationError("le fichier sélectionné n'est pas une vidéo")
            file_row = connection.execute(
                "SELECT * FROM debrid_files WHERE source_id = ? AND provider = ? "
                "AND provider_file_id = ?",
                (int(source_id), provider_name, provider_file_id),
            ).fetchone()
            if file_row is None:
                raise SourceValidationError("fichier provider introuvable")
            # One BEP-3 index has one confirmed provider file: any other claim
            # becomes ambiguous instead of silently winning by row order.
            connection.execute(
                "UPDATE debrid_files SET bep3_index = NULL, mapping = 'ambiguous', "
                "reason = 'index déjà associé à un autre fichier provider', "
                "updated_at = ? WHERE source_id = ? AND provider = ? "
                "AND bep3_index = ? AND provider_file_id <> ?",
                (now, int(source_id), provider_name, index, provider_file_id),
            )
            link = _safe_text(url or file_row["url"], 20_000)
            if not link.startswith(("http://", "https://")):
                link = ""
            try:
                expiry = max(0.0, float(expires_at or file_row["expires_at"] or 0))
            except (TypeError, ValueError):
                expiry = 0.0
            connection.execute(
                "UPDATE debrid_files SET bep3_index = ?, mapping = 'explicit', "
                "reason = '', url = ?, expires_at = ?, updated_at = ? "
                "WHERE source_id = ? AND provider = ? AND provider_file_id = ?",
                (
                    index,
                    link,
                    expiry,
                    now,
                    int(source_id),
                    provider_name,
                    provider_file_id,
                ),
            )
            row = connection.execute(
                "SELECT * FROM debrid_files WHERE source_id = ? AND provider = ? "
                "AND provider_file_id = ?",
                (int(source_id), provider_name, provider_file_id),
            ).fetchone()
        return self._provider_file(row)

    def best_debrid_link(
        self, source_id: int, file_index: int, preferred: str = ""
    ) -> dict[str, Any] | None:
        """The most suitable confirmed, unexpired link for one BEP-3 index."""
        try:
            index = int(file_index)
        except (TypeError, ValueError):
            return None
        if index < 0:
            return None
        order: list[str] = []
        for name in (preferred, *SOURCE_DEBRID_PROVIDERS):
            candidate = (name or "").strip().lower()
            if candidate and candidate not in order:
                order.append(candidate)
        now = time.time()
        with self._connect() as connection:
            for provider_name in order:
                rows = connection.execute(
                    "SELECT * FROM debrid_files WHERE source_id = ? AND provider = ? "
                    "AND bep3_index = ? AND url <> '' ORDER BY updated_at DESC",
                    (int(source_id), provider_name, index),
                ).fetchall()
                for row in rows:
                    if str(row["mapping"]) not in {
                        "path_size",
                        "suffix_size",
                        "basename_size",
                        "path",
                        "explicit",
                    }:
                        continue
                    expiry = float(row["expires_at"] or 0)
                    if expiry and expiry <= now:
                        continue
                    return {
                        "index": index,
                        "provider": str(row["provider"]),
                        "provider_file_id": str(row["provider_file_id"]),
                        "path": str(row["path"]),
                        "size_bytes": int(row["size_bytes"] or 0),
                        "url": str(row["url"]),
                        "expires_at": (
                            _iso(expiry) if expiry else ""
                        ),
                    }
        return None

    def save_links(
        self,
        source_id: int,
        provider: str,
        links: Iterable[dict[str, Any]],
        *,
        expires_at: float = 0,
    ) -> int:
        """Store confirmed BEP-3 links (index is already a ``fileIdx``)."""
        self.require_source(source_id)
        provider_name = _safe_text(provider, 40).lower()
        if not provider_name:
            raise SourceValidationError("provider requis")
        entries: list[dict[str, Any]] = []
        for link in links:
            if not isinstance(link, dict):
                continue
            url = _safe_text(link.get("url"), 20_000)
            if not url.startswith(("http://", "https://")):
                continue
            try:
                index = int(link.get("index", link.get("file_index", -1)))
            except (TypeError, ValueError):
                continue
            if index < 0:
                continue
            expiry = link.get("expires_at") if link.get("expires_at") is not None else expires_at
            try:
                expiry = max(0.0, float(expiry or 0))
            except (TypeError, ValueError):
                expiry = max(0.0, float(expires_at or 0))
            entries.append(
                {
                    "provider_file_id": str(
                        link.get("provider_file_id") or f"link:{index}"
                    )[:120],
                    "path": _safe_text(link.get("path"), 2_000),
                    "size_bytes": link.get("size_bytes") or link.get("size"),
                    "bep3_index": index,
                    "mapping": "explicit",
                    "url": url,
                    "expires_at": expiry,
                }
            )
        return self.save_provider_files(
            source_id, provider_name, entries, replace=False
        )

    def get_links(self, source_id: int, provider: str = "") -> list[dict[str, Any]]:
        self.require_source(source_id)
        clauses = ["source_id = ?", "url <> ''"]
        parameters: list[Any] = [int(source_id)]
        provider_name = _safe_text(provider, 40).lower()
        if provider_name:
            clauses.append("provider = ?")
            parameters.append(provider_name)
        with self._connect() as connection:
            rows = connection.execute(
                f"SELECT * FROM debrid_files WHERE {' AND '.join(clauses)}",
                parameters,
            ).fetchall()
            legacy_clauses = ["source_id = ?"]
            legacy_parameters: list[Any] = [int(source_id)]
            if provider_name:
                legacy_clauses.append("provider = ?")
                legacy_parameters.append(provider_name)
            legacy = connection.execute(
                f"SELECT * FROM debrid_links WHERE {' AND '.join(legacy_clauses)}",
                legacy_parameters,
            ).fetchall()
        links: list[dict[str, Any]] = []
        confirmed: set[tuple[str, int]] = set()
        for row in rows:
            index = int(row["bep3_index"]) if row["bep3_index"] is not None else None
            if index is not None:
                confirmed.add((str(row["provider"]), index))
            links.append(
                {
                    "index": index,
                    "provider": str(row["provider"]),
                    "url": str(row["url"]),
                    "size_bytes": int(row["size_bytes"] or 0),
                    "expires_at": (
                        _iso(float(row["expires_at"])) if row["expires_at"] else ""
                    ),
                    "path": str(row["path"]),
                    "provider_file_id": str(row["provider_file_id"]),
                    "mapping": str(row["mapping"]),
                    "legacy": False,
                }
            )
        # Rows written before B2.1a are kept readable but never resolved as a
        # BEP-3 index: their ``file_index`` was a provider identifier.
        for row in legacy:
            key = (str(row["provider"]), int(row["file_index"]))
            if key in confirmed:
                continue
            links.append(
                {
                    "index": None,
                    "provider": str(row["provider"]),
                    "url": str(row["url"]),
                    "size_bytes": int(row["size_bytes"] or 0),
                    "expires_at": (
                        _iso(float(row["expires_at"])) if row["expires_at"] else ""
                    ),
                    "path": "",
                    "provider_file_id": "",
                    "mapping": "legacy",
                    "legacy": True,
                }
            )
        links.sort(
            key=lambda item: (
                item["index"] is None,
                item["index"] if item["index"] is not None else -1,
                item["provider"],
            )
        )
        return links

    # ── resolution jobs ───────────────────────────────────────────────
    def save_job(self, job: dict[str, Any]) -> dict[str, Any]:
        job_id = _safe_text(job.get("id"), 64)
        provider_name = _safe_text(job.get("provider"), 40).lower()
        state = _safe_text(job.get("state"), 40).lower()
        if not job_id:
            raise SourceValidationError("identifiant de job requis")
        if not provider_name:
            raise SourceValidationError("provider requis")
        if state not in JOB_STATES:
            raise SourceValidationError("état de job invalide")
        try:
            source_id = int(job.get("source_id"))
            attempts = max(0, int(job.get("attempts") or 0))
        except (TypeError, ValueError) as exc:
            raise SourceValidationError("job invalide") from exc
        try:
            wait_until = float(job.get("wait_until") or 0)
        except (TypeError, ValueError):
            wait_until = 0.0
        now = time.time()
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._require_source(connection, source_id)
            existing = connection.execute(
                "SELECT created_at FROM debrid_jobs WHERE id = ?", (job_id,)
            ).fetchone()
            created_at = float(existing["created_at"]) if existing else now
            connection.execute(
                """
                INSERT INTO debrid_jobs(
                    id, source_id, provider, provider_id, state, attempts,
                    wait_until, message, error_kind, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    provider_id = excluded.provider_id,
                    state = excluded.state,
                    attempts = excluded.attempts,
                    wait_until = excluded.wait_until,
                    message = excluded.message,
                    error_kind = excluded.error_kind,
                    updated_at = excluded.updated_at
                """,
                (
                    job_id,
                    source_id,
                    provider_name,
                    _safe_text(job.get("provider_id"), 120),
                    state,
                    attempts,
                    wait_until,
                    _safe_text(job.get("message"), 500),
                    _safe_text(job.get("error_kind"), 40),
                    created_at,
                    now,
                ),
            )
        return self.get_job(job_id)  # type: ignore[return-value]

    @staticmethod
    def _job(row: sqlite3.Row) -> dict[str, Any]:
        now = time.time()
        wait_until = float(row["wait_until"] or 0)
        return {
            "id": str(row["id"]),
            "source_id": int(row["source_id"]),
            "provider": str(row["provider"]),
            "provider_id": str(row["provider_id"]),
            "state": str(row["state"]),
            "attempts": int(row["attempts"] or 0),
            "wait_until": wait_until,
            "retry_after": (
                max(1, int(math.ceil(wait_until - now))) if wait_until > now else 0
            ),
            "message": str(row["message"]),
            "error_kind": str(row["error_kind"]),
            "created_at": _iso(float(row["created_at"])),
            "updated_at": _iso(float(row["updated_at"])),
        }

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        normalized = _safe_text(job_id, 64)
        if not normalized:
            return None
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM debrid_jobs WHERE id = ?", (normalized,)
            ).fetchone()
        return self._job(row) if row is not None else None

    def claim_job(
        self, job_id: str, *, lease_seconds: float = 900.0
    ) -> dict[str, Any] | None:
        """Atomically lease one job to a single advancing request.

        Two concurrent resolve calls must not add the same magnet twice.  The
        lease reuses ``wait_until``: a claim succeeds only when the job is due,
        and the winner holds it until the step persists its next state.  If the
        process dies mid-step, the lease expires and the job can be resumed.
        """
        normalized = _safe_text(job_id, 64)
        if not normalized:
            return None
        now = time.time()
        lease_until = now + max(5.0, float(lease_seconds))
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            cursor = connection.execute(
                "UPDATE debrid_jobs SET wait_until = ?, updated_at = ? "
                "WHERE id = ? AND wait_until <= ? "
                "AND state NOT IN ('ready', 'failed', 'cancelled')",
                (lease_until, now, normalized, now),
            )
            if cursor.rowcount != 1:
                return None
            row = connection.execute(
                "SELECT * FROM debrid_jobs WHERE id = ?", (normalized,)
            ).fetchone()
        return self._job(row) if row is not None else None

    def find_job(self, source_id: int, provider: str) -> dict[str, Any] | None:
        provider_name = _safe_text(provider, 40).lower()
        if not provider_name:
            return None
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM debrid_jobs WHERE source_id = ? AND provider = ?",
                (int(source_id), provider_name),
            ).fetchone()
        return self._job(row) if row is not None else None

    def list_jobs(self, source_id: int | None = None) -> list[dict[str, Any]]:
        with self._connect() as connection:
            if source_id is None:
                rows = connection.execute(
                    "SELECT * FROM debrid_jobs ORDER BY updated_at DESC"
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT * FROM debrid_jobs WHERE source_id = ? "
                    "ORDER BY updated_at DESC",
                    (int(source_id),),
                ).fetchall()
        return [self._job(row) for row in rows]

    def delete_job(self, job_id: str) -> bool:
        normalized = _safe_text(job_id, 64)
        if not normalized:
            return False
        with self._connect() as connection:
            cursor = connection.execute(
                "DELETE FROM debrid_jobs WHERE id = ?", (normalized,)
            )
        return cursor.rowcount > 0

    def create_collection(self, name: str, description: str = "") -> tuple[dict[str, Any], bool]:
        clean_name = _safe_text(name, 100)
        if not clean_name:
            raise SourceValidationError("nom de collection requis")
        now = time.time()
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                cursor = connection.execute(
                    "INSERT INTO collections(name, description, created_at) VALUES (?, ?, ?)",
                    (clean_name, _safe_text(description, 500), now),
                )
                created = True
                collection_id = int(cursor.lastrowid)
            except sqlite3.IntegrityError:
                row = connection.execute(
                    "SELECT id FROM collections WHERE name = ? COLLATE NOCASE",
                    (clean_name,),
                ).fetchone()
                if row is None:
                    raise
                collection_id = int(row["id"])
                created = False
            row = connection.execute(
                "SELECT * FROM collections WHERE id = ?", (collection_id,)
            ).fetchone()
        return self._collection(row), created

    @staticmethod
    def _collection(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": int(row["id"]),
            "name": str(row["name"]),
            "description": str(row["description"] or ""),
            "created_at": _iso(float(row["created_at"])),
        }

    def list_collections(self) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT c.*,
                    (SELECT COUNT(*) FROM collection_sources cs
                        WHERE cs.collection_id = c.id) AS source_count
                FROM collections c
                ORDER BY c.name COLLATE NOCASE
                """
            ).fetchall()
        return [
            {**self._collection(row), "source_count": int(row["source_count"] or 0)}
            for row in rows
        ]

    def add_to_collection(self, collection_id: int, source_id: int) -> bool:
        # Check both rows inside the write transaction.  Checking the source
        # on a separate connection left a race where a concurrent delete
        # produced a raw foreign-key error instead of SourceNotFound.
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._require_source(connection, source_id)
            collection = connection.execute(
                "SELECT id FROM collections WHERE id = ?", (int(collection_id),)
            ).fetchone()
            if collection is None:
                raise SourceNotFound("collection introuvable")
            cursor = connection.execute(
                """
                INSERT OR IGNORE INTO collection_sources(collection_id, source_id, added_at)
                VALUES (?, ?, ?)
                """,
                (int(collection_id), int(source_id), time.time()),
            )
        return cursor.rowcount > 0

    def collections_for_source(self, source_id: int) -> list[dict[str, Any]]:
        """Return the collections that currently contain one source."""
        self.require_source(source_id)
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT c.*
                FROM collections c
                JOIN collection_sources cs ON cs.collection_id = c.id
                WHERE cs.source_id = ?
                ORDER BY c.name COLLATE NOCASE
                """,
                (int(source_id),),
            ).fetchall()
        return [self._collection(row) for row in rows]

    def remove_from_collection(self, collection_id: int, source_id: int) -> bool:
        with self._connect() as connection:
            cursor = connection.execute(
                "DELETE FROM collection_sources WHERE collection_id = ? AND source_id = ?",
                (int(collection_id), int(source_id)),
            )
        return cursor.rowcount > 0

    def delete_collection(self, collection_id: int) -> bool:
        with self._connect() as connection:
            cursor = connection.execute(
                "DELETE FROM collections WHERE id = ?", (int(collection_id),)
            )
        return cursor.rowcount > 0

    # ── DMM hash lists ─────────────────────────────────────────────────
    @staticmethod
    def _hashlist_row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "infohash": str(row["infohash"]),
            "filename": str(row["filename"] or ""),
            "bytes": int(row["bytes"] or 0),
            "list_title": str(row["list_title"] or ""),
            "source_url": str(row["source_url"] or ""),
            "imdb_id": str(row["imdb_id"] or ""),
            "title": str(row["title"] or ""),
            "year": int(row["year"]) if row["year"] is not None else None,
            "season": int(row["season"]) if row["season"] is not None else None,
            "episode": int(row["episode"]) if row["episode"] is not None else None,
            "added_at": _iso(float(row["added_at"])),
            "updated_at": _iso(float(row["updated_at"])),
        }

    @staticmethod
    def hashlist_key(
        list_title: str = "", source_url: str = "", *, fallback_text: str = ""
    ) -> str:
        """Public form of the stable list identity used by imports/API."""
        return _hashlist_key(list_title, source_url, fallback_text=fallback_text)

    def import_hashlist_items(
        self,
        items: Iterable[dict[str, Any]],
        *,
        list_title: str = "",
        source_url: str = "",
        list_key: str = "",
        replace: bool = True,
    ) -> dict[str, int]:
        """Persist parsed DMM hash-list rows atomically.

        A hash already present is not duplicated; the first filename wins.  The
        same infohash is also exposed through the Source Manager tables so the
        existing collection and Debrid flows keep working unchanged.

        ``replace`` removes hashes that belonged to the same list but are no
        longer present in this import.  Memberships are tracked separately, so
        a hash shared by two lists survives until the last list drops it.
        """
        title = _safe_text(list_title, MAX_TEXT)
        url = _normalize_source_url(source_url)
        key = _safe_text(list_key, 1_000) or _hashlist_key(title, url)
        now = time.time()
        imported = 0
        duplicates = 0
        invalid = 0
        removed = 0
        seen: set[str] = set()
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            old_hashes: set[str] = set()
            if key:
                old_hashes = {
                    str(row["infohash"])
                    for row in connection.execute(
                        "SELECT infohash FROM dmm_hashlist_memberships "
                        "WHERE list_key = ?",
                        (key,),
                    ).fetchall()
                }
            # A4's UI imported lists without a source_url.  On the first URL
            # import after the v3 migration, adopt that title-keyed legacy
            # membership so a modified list is replaced instead of retained.
            legacy_key = _hashlist_key(title, "") if key.startswith("url:") else ""
            if key and legacy_key and legacy_key != key and not old_hashes:
                legacy_rows = connection.execute(
                    "SELECT infohash, added_at FROM dmm_hashlist_memberships "
                    "WHERE list_key = ? AND source_url = ''",
                    (legacy_key,),
                ).fetchall()
                for row in legacy_rows:
                    infohash = str(row["infohash"])
                    connection.execute(
                        """
                        INSERT OR IGNORE INTO dmm_hashlist_memberships(
                            list_key, infohash, list_title, source_url, added_at
                        ) VALUES (?, ?, ?, ?, ?)
                        """,
                        (key, infohash, title, url, float(row["added_at"])),
                    )
                    connection.execute(
                        "DELETE FROM dmm_hashlist_memberships "
                        "WHERE list_key = ? AND infohash = ?",
                        (legacy_key, infohash),
                    )
                    old_hashes.add(infohash)
            for raw in items:
                if not isinstance(raw, dict):
                    invalid += 1
                    continue
                infohash = normalize_hash(str(raw.get("hash") or raw.get("infohash") or ""))
                if not infohash or infohash in {"0" * 40, "da39a3ee5e6b4b0d3255bfef95601890afd80709"}:
                    invalid += 1
                    continue
                if infohash in seen:
                    duplicates += 1
                    continue
                seen.add(infohash)
                filename = _safe_text(raw.get("filename") or raw.get("name"), 2_000)
                if not filename:
                    invalid += 1
                    continue
                size = _safe_size(raw.get("bytes", raw.get("size")))
                imdb_id = _safe_text(raw.get("imdb_id") or raw.get("imdbId"), 40)
                if imdb_id and not re.fullmatch(r"tt\d{7,}", imdb_id):
                    imdb_id = ""
                season = _optional_index(raw.get("season"))
                episode = _optional_index(raw.get("episode"))
                item_title = _safe_text(raw.get("title"), MAX_TEXT)
                year = _optional_year(raw.get("year"))
                magnet = to_magnet_uri(infohash)
                metadata = _metadata(
                    {
                        "origin": "dmm_hashlist",
                        "list_title": title,
                        "filename": filename,
                        "source_url": url,
                    }
                )

                existing = connection.execute(
                    "SELECT id FROM sources WHERE infohash = ?", (infohash,)
                ).fetchone()
                if existing:
                    source_id = int(existing["id"])
                    connection.execute(
                        """
                        UPDATE sources SET
                            display_name = CASE WHEN display_name = '' THEN ? ELSE display_name END,
                            size_bytes = CASE WHEN size_bytes = 0 THEN ? ELSE size_bytes END,
                            metadata_json = CASE WHEN metadata_json = '{}' THEN ? ELSE metadata_json END,
                            last_seen_at = ?
                        WHERE id = ?
                        """,
                        (filename, size, metadata, now, source_id),
                    )
                    duplicates += 1
                else:
                    cursor = connection.execute(
                        """
                        INSERT INTO sources(
                            infohash, magnet_uri, display_name, size_bytes, provider,
                            metadata_json, created_at, last_seen_at
                        ) VALUES (?, ?, ?, ?, '', ?, ?, ?)
                        """,
                        (infohash, magnet, filename, size, metadata, now, now),
                    )
                    source_id = int(cursor.lastrowid)

                connection.execute(
                    """
                    INSERT INTO source_files(source_id, file_index, path, size_bytes, is_video)
                    VALUES (?, 0, ?, ?, ?)
                    ON CONFLICT(source_id, file_index) DO UPDATE SET
                        path = CASE WHEN source_files.path = '' THEN excluded.path ELSE source_files.path END,
                        size_bytes = CASE WHEN source_files.size_bytes = 0 THEN excluded.size_bytes ELSE source_files.size_bytes END,
                        is_video = MAX(source_files.is_video, excluded.is_video)
                    """,
                    (source_id, filename, size, 1 if is_video_path(filename) else 0),
                )
                connection.execute(
                    """
                    INSERT INTO dmm_hashlist(
                        infohash, filename, bytes, list_title, source_url, imdb_id,
                        title, year, season, episode, added_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(infohash) DO UPDATE SET
                        filename = CASE WHEN dmm_hashlist.filename = '' THEN excluded.filename ELSE dmm_hashlist.filename END,
                        bytes = CASE WHEN dmm_hashlist.bytes = 0 THEN excluded.bytes ELSE dmm_hashlist.bytes END,
                        list_title = CASE WHEN dmm_hashlist.list_title = '' THEN excluded.list_title ELSE dmm_hashlist.list_title END,
                        source_url = CASE WHEN dmm_hashlist.source_url = '' THEN excluded.source_url ELSE dmm_hashlist.source_url END,
                        imdb_id = CASE WHEN excluded.imdb_id <> '' THEN excluded.imdb_id ELSE dmm_hashlist.imdb_id END,
                        title = CASE WHEN excluded.title <> '' THEN excluded.title ELSE dmm_hashlist.title END,
                        year = COALESCE(dmm_hashlist.year, excluded.year),
                        season = COALESCE(dmm_hashlist.season, excluded.season),
                        episode = COALESCE(dmm_hashlist.episode, excluded.episode),
                        updated_at = excluded.updated_at
                    """,
                    (
                        infohash,
                        filename,
                        size,
                        title,
                        url,
                        imdb_id,
                        item_title,
                        year,
                        season,
                        episode,
                        now,
                        now,
                    ),
                )
                if key:
                    connection.execute(
                        """
                        INSERT INTO dmm_hashlist_memberships(
                            list_key, infohash, list_title, source_url, added_at
                        ) VALUES (?, ?, ?, ?, ?)
                        ON CONFLICT(list_key, infohash) DO UPDATE SET
                            list_title = CASE WHEN excluded.list_title <> ''
                                THEN excluded.list_title ELSE dmm_hashlist_memberships.list_title END,
                            source_url = CASE WHEN excluded.source_url <> ''
                                THEN excluded.source_url ELSE dmm_hashlist_memberships.source_url END
                        """,
                        (key, infohash, title, url, now),
                    )
                imported += 1
            if replace and key and seen:
                for stale in old_hashes - seen:
                    connection.execute(
                        "DELETE FROM dmm_hashlist_memberships "
                        "WHERE list_key = ? AND infohash = ?",
                        (key, stale),
                    )
                    if self._delete_orphan_hashlist(connection, stale):
                        removed += 1
        return {
            "imported": imported,
            "duplicates": duplicates,
            "invalid": invalid,
            "removed": removed,
        }

    def list_hashlists(self) -> list[dict[str, Any]]:
        """Return the imported lists and their current membership counts."""
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT list_key,
                       COALESCE(MAX(list_title), '') AS list_title,
                       COALESCE(MAX(source_url), '') AS source_url,
                       COUNT(*) AS count
                FROM dmm_hashlist_memberships
                GROUP BY list_key
                ORDER BY list_title COLLATE NOCASE, list_key
                """
            ).fetchall()
        return [
            {
                "list_key": str(row["list_key"]),
                "title": str(row["list_title"] or ""),
                "source_url": str(row["source_url"] or ""),
                "count": int(row["count"] or 0),
            }
            for row in rows
        ]

    def delete_hashlist(
        self,
        *,
        list_key: str = "",
        list_title: str = "",
        source_url: str = "",
    ) -> int:
        """Delete one list's memberships and all now-orphaned index rows.

        ``list_key`` is exact.  A title-only call (used by the local API before
        a caller knows the generated key) falls back to matching membership
        titles, including a list imported with a URL.
        """
        key = _safe_text(list_key, 1_000) or _hashlist_key(list_title, source_url)
        title = _safe_text(list_title, MAX_TEXT)
        if not key and not title:
            return 0
        removed = 0
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            keys: list[str] = []
            if key:
                keys.append(key)
            if title and not connection.execute(
                "SELECT 1 FROM dmm_hashlist_memberships WHERE list_key = ? LIMIT 1",
                (key,),
            ).fetchone():
                keys = [
                    str(row["list_key"])
                    for row in connection.execute(
                        "SELECT DISTINCT list_key FROM dmm_hashlist_memberships "
                        "WHERE list_title = ? COLLATE NOCASE",
                        (title,),
                    ).fetchall()
                ]
            for list_key_value in dict.fromkeys(keys):
                hashes = [
                    str(row["infohash"])
                    for row in connection.execute(
                        "SELECT infohash FROM dmm_hashlist_memberships "
                        "WHERE list_key = ?",
                        (list_key_value,),
                    ).fetchall()
                ]
                connection.execute(
                    "DELETE FROM dmm_hashlist_memberships WHERE list_key = ?",
                    (list_key_value,),
                )
                for infohash in hashes:
                    if self._delete_orphan_hashlist(connection, infohash):
                        removed += 1
        return removed

    def list_dmm_hashlist(
        self,
        *,
        info_hash: str = "",
        imdb_id: str = "",
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        parameters: list[Any] = []
        normalized = normalize_hash(info_hash)
        if normalized:
            clauses.append("infohash = ?")
            parameters.append(normalized)
        elif info_hash:
            return []
        if imdb_id:
            if not re.fullmatch(r"tt\d{7,}", imdb_id):
                return []
            clauses.append("imdb_id = ?")
            parameters.append(imdb_id)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        parameters.append(max(1, min(int(limit), 1000)))
        with self._connect() as connection:
            rows = connection.execute(
                f"SELECT * FROM dmm_hashlist {where} ORDER BY bytes DESC, infohash LIMIT ?",
                parameters,
            ).fetchall()
        return [self._hashlist_row(row) for row in rows]

    def unmapped_dmm_hashlist(self, *, limit: int = 500) -> list[str]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT infohash FROM dmm_hashlist
                WHERE imdb_id = ''
                ORDER BY bytes DESC, infohash
                LIMIT ?
                """,
                (max(1, min(int(limit), 500)),),
            ).fetchall()
        return [str(row["infohash"]) for row in rows]

    def set_dmm_identity(
        self,
        infohash: str,
        imdb_id: str,
        *,
        title: str = "",
        year: int | None = None,
    ) -> bool:
        normalized = normalize_hash(infohash)
        if not normalized or not re.fullmatch(r"tt\d{7,}", imdb_id or ""):
            return False
        with self._connect() as connection:
            cursor = connection.execute(
                """
                UPDATE dmm_hashlist SET
                    imdb_id = ?,
                    title = CASE WHEN ? <> '' THEN ? ELSE title END,
                    year = COALESCE(?, year),
                    updated_at = ?
                WHERE infohash = ?
                """,
                (
                    imdb_id,
                    _safe_text(title, MAX_TEXT),
                    _safe_text(title, MAX_TEXT),
                    _optional_year(year),
                    time.time(),
                    normalized,
                ),
            )
        return cursor.rowcount > 0

    def stats(self) -> dict[str, int]:
        with self._connect() as connection:
            sources = connection.execute("SELECT COUNT(*) FROM sources").fetchone()[0]
            files = connection.execute("SELECT COUNT(*) FROM source_files").fetchone()[0]
            collections = connection.execute("SELECT COUNT(*) FROM collections").fetchone()[0]
            links = connection.execute(
                "SELECT COUNT(*) FROM debrid_files WHERE url <> ''"
            ).fetchone()[0]
            legacy_links = connection.execute(
                "SELECT COUNT(*) FROM debrid_links"
            ).fetchone()[0]
            hashlist_items = connection.execute(
                "SELECT COUNT(*) FROM dmm_hashlist"
            ).fetchone()[0]
            hashlist_mapped = connection.execute(
                "SELECT COUNT(*) FROM dmm_hashlist WHERE imdb_id <> ''"
            ).fetchone()[0]
        return {
            "sources": int(sources),
            "files": int(files),
            "collections": int(collections),
            "links": int(links) + int(legacy_links),
            "hashlist_items": int(hashlist_items),
            "hashlist_mapped": int(hashlist_mapped),
        }


__all__ = [
    "SCHEMA_VERSION",
    "SourceConflict",
    "SourceError",
    "SourceNotFound",
    "SourceRecord",
    "SourceStore",
    "SourceValidationError",
]
