"""Native Source Manager adapted from Debrid Media Manager concepts.

The magnet parser and Debrid request flows are AGPL-3.0-only adaptations; see
``NOTICE`` in this package.  DowFlow does not embed DMM's Next.js UI or MySQL
schema.
"""

from .hashlists import (
    Hashlist,
    HashlistError,
    HashlistStoredError,
    HashlistTorrent,
    parse_hashlist,
)
from .manager import HashlistIdentifyError, SourceManager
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
    TorrentFile,
    TorrentInput,
    TorrentMetadata,
    extract_hashes,
    extract_torrent_inputs,
    normalize_hash,
    parse_torrent_bytes,
    parse_torrent_metadata,
    select_torrent_file,
    to_magnet_uri,
)

__all__ = [
    "AllDebridProvider",
    "DebridError",
    "DebridPending",
    "DebridProvider",
    "Hashlist",
    "HashlistError",
    "HashlistIdentifyError",
    "HashlistStoredError",
    "HashlistTorrent",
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
    "TorrentFile",
    "TorrentMetadata",
    "build_provider",
    "extract_hashes",
    "extract_torrent_inputs",
    "normalize_hash",
    "parse_hashlist",
    "parse_torrent_bytes",
    "parse_torrent_metadata",
    "select_torrent_file",
    "to_magnet_uri",
]
