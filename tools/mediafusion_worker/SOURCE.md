# MediaFusion scraper provenance

Source: https://github.com/mhdzumair/MediaFusion
Commit: `f01aba8bfbfe0c31ead9463e05f0a361ddc651fc`
License: MIT, copied in `LICENSE-MediaFusion.txt`.

Files copied or reduced from `backend/`:

- `src/scrapers/torrentio.rs`
- `src/scrapers/zilean.rs`
- `src/scrapers/torznab.rs`
- `src/parser/mod.rs` — reduced to parsing, info-hash and similarity helpers.
- `src/parser/series_identity.rs`
- `src/ptt/*.rs`
- `resources/json/countries.json`
- `src/metadata.rs` — reduced, rewritten BEP-3/BEP-9/BEP-10 metadata exchange
  and file selection. It follows the ideas of `backend/src/demagnetize.rs`,
  `backend/src/scrapers/torrent_metadata.rs` and
  `backend/src/providers/file_selection.rs`, without copying those modules.

Files created as compatibility shims, not copied from upstream:

- `src/db.rs` — `MediaId` and `TorrentType` without SQLx.
- `src/state.rs` — keyword matching subset of `KeywordFilterCache` without Fred.
- `src/models.rs` — `TorznabEndpoint` without the user-data/SQLx module.
- `src/util.rs` — `transport_error_kind`.
- `src/scrapers/common.rs` — `build_series_files` extracted from `prowlarr.rs`.
- `src/scrapers/mod.rs` — `ScrapedStream`, `SearchMeta` and `StreamFile` without `AppState`.
- `src/protocol.rs` — JSON-lines worker, no upstream equivalent.

Metadata adaptation (A5):

- upstream `demagnetize.rs` is ~1 042 lines and uses its own DHT/peer state;
  DowFlow keeps only Mainline peer discovery, bounded BEP-10 negotiation,
  16 KiB BEP-9 pieces and a 16 MiB metadata ceiling;
- upstream `torrent_metadata.rs` depends on `lava_torrent` and stores the file
  list in PostgreSQL; DowFlow parses only the v1 info dictionary and persists
  the list in the existing additive SQLite store;
- upstream `file_selection.rs` supplies the deterministic PTT-based
  season/episode precedence; DowFlow reuses its own PTT parser and implements
  the same small selection rules locally;
- no proxy, PostgreSQL, Redis, tracker request or media download is imported.

New A5 dependencies: `mainline` 7 (MIT), `futures` 0.3 (MIT/Apache-2.0) and
`sha1` 0.11 (MIT/Apache-2.0). The existing MIT notice remains applicable to the
adapted MediaFusion logic.

Imports removed from the vendored scrapers:

- `crate::state::KeywordFilterCache` still exists as a local, DB-free type.
- `crate::models::user_data::TorznabEndpoint` became `crate::models::TorznabEndpoint`.
- `crate::scrapers::prowlarr::build_series_files` became
  `crate::scrapers::common::build_series_files`.
- No import of `AppState`, `sqlx`, `fred`, `axum`, or PostgreSQL models remains.

The worker is a spike, not a fork intended to track every upstream change. A
future production integration should either pin this reduced copy deliberately
or keep the three scrapers upstream-compatible behind a maintained adapter.
