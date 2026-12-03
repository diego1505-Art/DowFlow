//! Scraper types copied from MediaFusion commit f01aba8, with the database
//! model replaced by a string media id.

pub mod common;
pub mod dmm_hashlist;
pub mod torrentio;
pub mod torznab;
pub mod zilean;

use crate::db::{MediaId, TorrentType};
use crate::parser::ParsedTitle;

#[derive(Debug, Clone)]
pub struct ScrapedStream {
    pub info_hash: String,
    pub name: String,
    pub source: String,
    pub seeders: Option<i32>,
    pub size: Option<i64>,
    pub parsed: ParsedTitle,
    pub files: Vec<StreamFile>,
    pub is_cached: bool,
    pub torrent_type: TorrentType,
    pub torrent_file: Option<Vec<u8>>,
    pub announce_list: Vec<String>,
    pub uploader: Option<String>,
}

#[derive(Debug, Clone)]
pub struct StreamFile {
    pub file_index: i32,
    pub filename: String,
    pub season_number: i32,
    pub episode_number: i32,
}

#[derive(Debug, Clone)]
pub struct SearchMeta {
    pub media_id: MediaId,
    pub imdb_id: Option<String>,
    pub title: String,
    pub year: Option<i32>,
}

/// Why one source could not be searched. A failed source is never reported as a
/// successful search that found nothing: the kind, the HTTP status and the
/// message are kept for the caller (DowFlow / UnifiedSearch diagnostics).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ScrapeFailure {
    pub kind: &'static str,
    pub http_status: Option<u16>,
    pub message: String,
}

impl ScrapeFailure {
    pub fn http(source: &str, status: u16) -> Self {
        Self {
            kind: "http_error",
            http_status: Some(status),
            message: format!("{source}: HTTP {status}"),
        }
    }

    pub fn invalid(source: &str, detail: impl std::fmt::Display) -> Self {
        Self {
            kind: "invalid_response",
            http_status: None,
            message: format!("{source}: réponse invalide ({detail})"),
        }
    }

    pub fn missing_id(source: &str) -> Self {
        Self {
            kind: "unsupported_id",
            http_status: None,
            message: format!("{source}: identifiant IMDb requis"),
        }
    }

    /// Classify a reqwest transport error without losing why it failed.
    pub fn transport(source: &str, error: &reqwest::Error) -> Self {
        let detail = crate::util::http::transport_error_kind(error);
        Self {
            kind: if error.is_timeout() {
                "timeout"
            } else {
                "network_error"
            },
            http_status: None,
            message: format!("{source}: erreur réseau ({detail})"),
        }
    }
}

/// Result of one endpoint inside a multi-indexer source.  A healthy endpoint
/// that returned zero results is distinct from an endpoint that failed.
#[derive(Debug, Clone)]
pub struct ScrapeIndexer {
    pub id: String,
    pub name: String,
    pub streams: usize,
    pub failure: Option<ScrapeFailure>,
}

/// The answer of one source: either streams (possibly zero, which is a valid
/// "no result") or a warning when only part of the source answered.
#[derive(Debug, Default)]
pub struct ScrapeOutcome {
    pub streams: Vec<ScrapedStream>,
    pub warning: Option<ScrapeFailure>,
    pub indexers: Vec<ScrapeIndexer>,
}

impl ScrapeOutcome {
    pub fn streams(streams: Vec<ScrapedStream>) -> Self {
        Self {
            streams,
            ..Default::default()
        }
    }
}
