"""SQLite store for DowFlow's native Source Manager.

This is an additive database (``dowflow-sources.db`` by default, next to the
configured ``dowflow.db``), never the existing database or the Stremio library.
Schema changes are additive and
the unique infohash gives deduplication at the database boundary, including for
pasted hash lists.
"""

from __future__ import annotations

import json
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from .torrents import is_video_path, normalize_hash

SCHEMA_VERSION = 1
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
        self._initialize()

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
                """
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
        with self._connect() as connection:
            cursor = connection.execute("DELETE FROM sources WHERE id = ?", (int(source_id),))
        return cursor.rowcount > 0

    def replace_files(self, source_id: int, files: Iterable[dict[str, Any]]) -> int:
        saved = 0
        with self._connect() as connection:
            self._require_source(connection, source_id)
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

    def save_links(
        self,
        source_id: int,
        provider: str,
        links: Iterable[dict[str, Any]],
        *,
        expires_at: float = 0,
    ) -> int:
        self.require_source(source_id)
        provider_name = _safe_text(provider, 40).lower()
        if not provider_name:
            raise SourceValidationError("provider requis")
        saved = 0
        now = time.time()
        with self._connect() as connection:
            self._require_source(connection, source_id)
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
                connection.execute(
                    """
                    INSERT INTO debrid_links(
                        source_id, provider, file_index, url, size_bytes,
                        expires_at, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(source_id, provider, file_index) DO UPDATE SET
                        url = excluded.url,
                        size_bytes = excluded.size_bytes,
                        expires_at = excluded.expires_at,
                        created_at = excluded.created_at
                    """,
                    (
                        int(source_id),
                        provider_name,
                        index,
                        url,
                        _safe_size(link.get("size_bytes") or link.get("size")),
                        max(0.0, float(expires_at or 0)),
                        now,
                    ),
                )
                saved += 1
        return saved

    def get_links(self, source_id: int, provider: str = "") -> list[dict[str, Any]]:
        self.require_source(source_id)
        clauses = ["source_id = ?"]
        parameters: list[Any] = [int(source_id)]
        provider_name = _safe_text(provider, 40).lower()
        if provider_name:
            clauses.append("provider = ?")
            parameters.append(provider_name)
        with self._connect() as connection:
            rows = connection.execute(
                f"SELECT * FROM debrid_links WHERE {' AND '.join(clauses)} "
                "ORDER BY file_index",
                parameters,
            ).fetchall()
        return [
            {
                "index": int(row["file_index"]),
                "provider": str(row["provider"]),
                "url": str(row["url"]),
                "size_bytes": int(row["size_bytes"] or 0),
                "expires_at": _iso(float(row["expires_at"])) if row["expires_at"] else "",
            }
            for row in rows
        ]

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
        self.require_source(source_id)
        with self._connect() as connection:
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

    def stats(self) -> dict[str, int]:
        with self._connect() as connection:
            sources = connection.execute("SELECT COUNT(*) FROM sources").fetchone()[0]
            files = connection.execute("SELECT COUNT(*) FROM source_files").fetchone()[0]
            collections = connection.execute("SELECT COUNT(*) FROM collections").fetchone()[0]
            links = connection.execute("SELECT COUNT(*) FROM debrid_links").fetchone()[0]
        return {
            "sources": int(sources),
            "files": int(files),
            "collections": int(collections),
            "links": int(links),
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
