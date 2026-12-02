"""Concurrency checks for the additive Source Manager database.

Each operation opens its own SQLite connection, so the FastAPI threadpool can
serve several source requests at once.  These tests exercise parallel writers
and readers; they fail on ``database is locked`` or lost rows.
"""

import tempfile
import threading
import unittest
from pathlib import Path

from dowflow_extension.sources.store import SourceStore


class SourceStoreConcurrencyTests(unittest.TestCase):
    def test_parallel_writers_and_readers_keep_every_source(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = SourceStore(Path(temporary) / "sources.db")
            errors: list[BaseException] = []

            def writer(base: int) -> None:
                try:
                    for index in range(20):
                        infohash = f"{base:02x}{index:038x}"
                        store.add_source(
                            infohash,
                            f"magnet:?xt=urn:btih:{infohash}&dn=Concurrent",
                        )
                except BaseException as error:  # threads must report, not hide
                    errors.append(error)

            def reader() -> None:
                try:
                    for _ in range(40):
                        store.list_sources(limit=10)
                        store.stats()
                except BaseException as error:
                    errors.append(error)

            threads = [
                threading.Thread(target=writer, args=(base,)) for base in range(4)
            ]
            threads += [threading.Thread(target=reader) for _ in range(4)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=30)
                self.assertFalse(thread.is_alive(), "thread did not finish")

            self.assertEqual(errors, [])
            self.assertEqual(store.stats()["sources"], 80)

    def test_a_source_deleted_before_a_write_raises_source_not_found(self):
        """Writes check existence inside their own transaction.

        ``replace_files`` used to call ``require_source`` on a separate
        connection; a concurrent delete then surfaced as a raw FK error.
        """

        with tempfile.TemporaryDirectory() as temporary:
            store = SourceStore(Path(temporary) / "sources.db")
            infohash = "a" * 40
            record, _ = store.add_source(
                infohash, f"magnet:?xt=urn:btih:{infohash}"
            )
            store.delete_source(record.id)

            from dowflow_extension.sources.store import SourceNotFound

            with self.assertRaises(SourceNotFound):
                store.replace_files(record.id, [{"index": 1, "path": "Movie.mkv"}])
            with self.assertRaises(SourceNotFound):
                store.save_links(
                    record.id,
                    "realdebrid",
                    [{"index": 1, "url": "https://cdn.test/m.mkv"}],
                )


if __name__ == "__main__":
    unittest.main()
