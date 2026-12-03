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

Files created as compatibility shims, not copied from upstream:

- `src/db.rs` — `MediaId` and `TorrentType` without SQLx.
- `src/state.rs` — keyword matching subset of `KeywordFilterCache` without Fred.
- `src/models.rs` — `TorznabEndpoint` without the user-data/SQLx module.
- `src/util.rs` — `transport_error_kind`.
- `src/scrapers/common.rs` — `build_series_files` extracted from `prowlarr.rs`.
- `src/scrapers/mod.rs` — `ScrapedStream`, `SearchMeta` and `StreamFile` without `AppState`.
- `src/protocol.rs` — JSON-lines worker, no upstream equivalent.

Imports removed from the vendored scrapers:

- `crate::state::KeywordFilterCache` still exists as a local, DB-free type.
- `crate::models::user_data::TorznabEndpoint` became `crate::models::TorznabEndpoint`.
- `crate::scrapers::prowlarr::build_series_files` became
  `crate::scrapers::common::build_series_files`.
- No import of `AppState`, `sqlx`, `fred`, `axum`, or PostgreSQL models remains.

The worker is a spike, not a fork intended to track every upstream change. A
future production integration should either pin this reduced copy deliberately
or keep the three scrapers upstream-compatible behind a maintained adapter.
