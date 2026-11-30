"""Persistent reliability and delivery statistics.

The store is deliberately separate from the DowFlow catalog database.  It
records observations, not playback claims: an engine returning a stream is a
success for that observation; a URL is never considered playable until a real
client opens it.

SQLite is used with a short-lived connection per operation and WAL enabled, so
the async search path never shares a connection across threads.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from ..engines.normalize import dedup_key

DEFAULT_MAX_EVENTS = 5000
DEFAULT_MAX_STREAMS = 5000


class ReliabilityStore:
    def __init__(
        self,
        path: Path | str,
        *,
        max_events: int = DEFAULT_MAX_EVENTS,
        max_streams: int = DEFAULT_MAX_STREAMS,
    ):
        self.path = str(path)
        self.max_events = max(100, int(max_events))
        self.max_streams = max(100, int(max_streams))
        self._lock = threading.RLock()
        self._memory: sqlite3.Connection | None = None
        self._writes = 0
        self._prepare()

    def _prepare(self) -> None:
        if self.path != ":memory:":
            target = Path(self.path)
            target.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            connection = self._connect()
            try:
                connection.executescript(
                    """
                    PRAGMA journal_mode=WAL;
                    CREATE TABLE IF NOT EXISTS engine_stats (
                        engine_id TEXT PRIMARY KEY,
                        successes INTEGER NOT NULL DEFAULT 0,
                        failures INTEGER NOT NULL DEFAULT 0,
                        total_latency_ms INTEGER NOT NULL DEFAULT 0,
                        last_seen INTEGER,
                        last_error TEXT NOT NULL DEFAULT ''
                    );
                    CREATE TABLE IF NOT EXISTS stream_stats (
                        engine_id TEXT NOT NULL,
                        stream_key TEXT NOT NULL,
                        successes INTEGER NOT NULL DEFAULT 0,
                        failures INTEGER NOT NULL DEFAULT 0,
                        total_latency_ms INTEGER NOT NULL DEFAULT 0,
                        last_seen INTEGER,
                        PRIMARY KEY (engine_id, stream_key)
                    );
                    CREATE TABLE IF NOT EXISTS delivery_stats (
                        kind TEXT PRIMARY KEY,
                        successes INTEGER NOT NULL DEFAULT 0,
                        failures INTEGER NOT NULL DEFAULT 0,
                        bytes INTEGER NOT NULL DEFAULT 0,
                        last_seen INTEGER
                    );
                    CREATE TABLE IF NOT EXISTS events (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        seen_at INTEGER NOT NULL,
                        engine_id TEXT NOT NULL,
                        stream_key TEXT NOT NULL DEFAULT '',
                        success INTEGER NOT NULL,
                        latency_ms INTEGER NOT NULL DEFAULT 0,
                        kind TEXT NOT NULL DEFAULT ''
                    );
                    CREATE INDEX IF NOT EXISTS idx_events_seen ON events(seen_at);
                    CREATE INDEX IF NOT EXISTS idx_stream_last_seen ON stream_stats(last_seen);
                    """
                )
                connection.commit()
            finally:
                if self._memory is None:
                    connection.close()

    def _connect(self) -> sqlite3.Connection:
        if self.path == ":memory:":
            if self._memory is None:
                self._memory = sqlite3.connect(":memory:", timeout=2.0)
                self._memory.row_factory = sqlite3.Row
                self._memory.execute("PRAGMA journal_mode=MEMORY")
            return self._memory
        connection = sqlite3.connect(self.path, timeout=2.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout=2000")
        return connection

    @staticmethod
    def _close(connection: sqlite3.Connection) -> None:
        try:
            connection.close()
        except sqlite3.Error:
            pass

    def _record_event(
        self,
        connection: sqlite3.Connection,
        *,
        engine: str,
        stream_key: str,
        success: bool,
        latency_ms: int,
        kind: str = "",
    ) -> None:
        now = int(time.time())
        connection.execute(
            "INSERT INTO events(seen_at, engine_id, stream_key, success, latency_ms, kind) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (now, engine, stream_key, 1 if success else 0, int(latency_ms), kind),
        )

    def record_streams(self, engine: str, streams: list[dict], latency_ms: int) -> None:
        if not streams:
            return
        now = int(time.time())
        with self._lock:
            connection = self._connect()
            try:
                with connection:
                    connection.execute(
                        "INSERT INTO engine_stats(engine_id, successes, total_latency_ms, last_seen) "
                        "VALUES (?, 1, ?, ?) "
                        "ON CONFLICT(engine_id) DO UPDATE SET "
                        "successes=successes+1, total_latency_ms=total_latency_ms+excluded.total_latency_ms, "
                        "last_seen=excluded.last_seen",
                        (engine, int(latency_ms), now),
                    )
                    for stream in streams:
                        key = dedup_key(stream)
                        connection.execute(
                            "INSERT INTO stream_stats(engine_id, stream_key, successes, total_latency_ms, last_seen) "
                            "VALUES (?, ?, 1, ?, ?) "
                            "ON CONFLICT(engine_id, stream_key) DO UPDATE SET "
                            "successes=successes+1, total_latency_ms=total_latency_ms+excluded.total_latency_ms, "
                            "last_seen=excluded.last_seen",
                            (engine, key, int(latency_ms), now),
                        )
                        self._record_event(
                            connection,
                            engine=engine,
                            stream_key=key,
                            success=True,
                            latency_ms=latency_ms,
                        )
                    self._prune(connection)
                self._writes += 1
            finally:
                if self._memory is None:
                    self._close(connection)

    def record_failure(self, engine: str, kind: str) -> None:
        now = int(time.time())
        with self._lock:
            connection = self._connect()
            try:
                with connection:
                    connection.execute(
                        "INSERT INTO engine_stats(engine_id, failures, last_seen, last_error) "
                        "VALUES (?, 1, ?, ?) "
                        "ON CONFLICT(engine_id) DO UPDATE SET "
                        "failures=failures+1, last_seen=excluded.last_seen, last_error=excluded.last_error",
                        (engine, now, str(kind)[:120]),
                    )
                    self._record_event(
                        connection,
                        engine=engine,
                        stream_key="",
                        success=False,
                        latency_ms=0,
                        kind=kind,
                    )
                    self._prune(connection)
                self._writes += 1
            finally:
                if self._memory is None:
                    self._close(connection)

    def record_delivery(self, kind: str, success: bool, bytes_sent: int = 0) -> None:
        now = int(time.time())
        with self._lock:
            connection = self._connect()
            try:
                with connection:
                    column = "successes" if success else "failures"
                    connection.execute(
                        f"INSERT INTO delivery_stats(kind, {column}, bytes, last_seen) "
                        "VALUES (?, 1, ?, ?) "
                        f"ON CONFLICT(kind) DO UPDATE SET {column}={column}+1, "
                        "bytes=bytes+excluded.bytes, last_seen=excluded.last_seen",
                        (kind, max(0, int(bytes_sent)), now),
                    )
                self._writes += 1
            finally:
                if self._memory is None:
                    self._close(connection)

    def _prune(self, connection: sqlite3.Connection) -> None:
        if self._writes % 50 != 0:
            return
        connection.execute(
            "DELETE FROM events WHERE id NOT IN (SELECT id FROM events ORDER BY id DESC LIMIT ?)",
            (self.max_events,),
        )
        connection.execute(
            "DELETE FROM stream_stats WHERE rowid NOT IN ("
            "SELECT rowid FROM stream_stats ORDER BY last_seen DESC LIMIT ?)",
            (self.max_streams,),
        )

    def scores(self, stream_engine_pairs: list[tuple[str, dict]]) -> dict[str, float]:
        if not stream_engine_pairs:
            return {}
        engines = sorted({engine for engine, _stream in stream_engine_pairs})
        wanted = {f"{engine}|{dedup_key(stream)}" for engine, stream in stream_engine_pairs}
        rows: dict[str, tuple[int, int]] = {}
        with self._lock:
            connection = self._connect()
            try:
                placeholders = ",".join("?" for _ in engines)
                cursor = connection.execute(
                    f"SELECT engine_id, stream_key, successes, failures FROM stream_stats "
                    f"WHERE engine_id IN ({placeholders})",
                    engines,
                )
                for row in cursor:
                    key = f"{row['engine_id']}|{row['stream_key']}"
                    if key in wanted:
                        rows[key] = (int(row["successes"]), int(row["failures"]))
            except sqlite3.Error:
                rows = {}
            finally:
                if self._memory is None:
                    self._close(connection)
        return {
            key: (rows[key][0] + 1.0) / (rows[key][0] + rows[key][1] + 2.0)
            if key in rows
            else 0.5
            for key in wanted
        }

    def status(self) -> dict[str, Any]:
        with self._lock:
            connection = self._connect()
            try:
                engines = [
                    dict(row)
                    for row in connection.execute(
                        "SELECT engine_id, successes, failures, total_latency_ms, last_seen, last_error "
                        "FROM engine_stats ORDER BY engine_id"
                    )
                ]
                streams = int(
                    connection.execute("SELECT COUNT(*) FROM stream_stats").fetchone()[0]
                )
                deliveries = [
                    dict(row)
                    for row in connection.execute(
                        "SELECT kind, successes, failures, bytes, last_seen FROM delivery_stats ORDER BY kind"
                    )
                ]
                last = connection.execute(
                    "SELECT seen_at, engine_id, success, latency_ms, kind FROM events ORDER BY id DESC LIMIT 1"
                ).fetchone()
            except sqlite3.Error:
                engines, streams, deliveries, last = [], 0, [], None
            finally:
                if self._memory is None:
                    self._close(connection)
        for engine in engines:
            total = int(engine.get("successes", 0)) + int(engine.get("failures", 0))
            engine["error_rate"] = round(
                int(engine.get("failures", 0)) / total, 3
            ) if total else 0.0
            successes = int(engine.get("successes", 0))
            engine["avg_latency_ms"] = (
                round(int(engine.get("total_latency_ms", 0)) / successes, 1)
                if successes
                else None
            )
        size = None
        if self.path != ":memory:":
            try:
                size = Path(self.path).stat().st_size
            except OSError:
                size = None
        return {
            "path": self.path,
            "bytes": size,
            "engines": engines,
            "stream_entries": streams,
            "deliveries": deliveries,
            "last_event": dict(last) if last else None,
        }

    def clear(self) -> None:
        with self._lock:
            connection = self._connect()
            try:
                with connection:
                    connection.execute("DELETE FROM engine_stats")
                    connection.execute("DELETE FROM stream_stats")
                    connection.execute("DELETE FROM delivery_stats")
                    connection.execute("DELETE FROM events")
            finally:
                if self._memory is None:
                    self._close(connection)

    def close(self) -> None:
        with self._lock:
            if self._memory is not None:
                self._close(self._memory)
                self._memory = None
