"""Native Source Manager adapted from Debrid Media Manager concepts.

The magnet parser and Debrid request flows are AGPL-3.0-only adaptations; see
``NOTICE`` in this package.  DowFlow does not embed DMM's Next.js UI or MySQL
schema.
"""

from .manager import SourceManager
from .providers import (
    AllDebridProvider,
    DebridError,
    DebridPending,
    DebridProvider,
    DebridResolution,
    RealDebridProvider,
    ResolvedFile,
    TorBoxProvider,
    build_provider,
)
from .store import (
    SourceConflict,
    SourceError,
    SourceNotFound,
    SourceRecord,
    SourceStore,
    SourceValidationError,
)
from .torrents import (
    TorrentInput,
    extract_hashes,
    extract_torrent_inputs,
    normalize_hash,
    to_magnet_uri,
)

__all__ = [
    "AllDebridProvider",
    "DebridError",
    "DebridPending",
    "DebridProvider",
    "DebridResolution",
    "RealDebridProvider",
    "ResolvedFile",
    "SourceConflict",
    "SourceError",
    "SourceManager",
    "SourceNotFound",
    "SourceRecord",
    "SourceStore",
    "SourceValidationError",
    "TorBoxProvider",
    "TorrentInput",
    "build_provider",
    "extract_hashes",
    "extract_torrent_inputs",
    "normalize_hash",
    "to_magnet_uri",
]
