//! Scraper types copied from MediaFusion commit f01aba8, with the database
//! model replaced by a string media id.

pub mod common;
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
