//! Minimal database-free replacements for the types MediaFusion scrapers use.

pub type MediaId = String;

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub enum TorrentType {
    #[default]
    Public,
    Private,
    WebSeed,
}
