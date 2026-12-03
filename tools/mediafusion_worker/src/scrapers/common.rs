//! Copied from MediaFusion `backend/src/scrapers/prowlarr.rs` at f01aba8.
//! Only the standalone helper is retained; Prowlarr's network/DB code is not.

use crate::parser::ParsedTitle;

use super::StreamFile;

pub fn build_series_files(
    parsed: &ParsedTitle,
    season: Option<i32>,
    episode: Option<i32>,
) -> Vec<StreamFile> {
    let seasons = if parsed.seasons.is_empty() {
        match season {
            Some(value) => vec![value],
            None => return vec![],
        }
    } else {
        parsed.seasons.clone()
    };

    let episodes = if parsed.episodes.is_empty() {
        match episode {
            Some(value) => vec![value],
            None => vec![1],
        }
    } else {
        parsed.episodes.clone()
    };

    let mut files = Vec::new();
    let mut index = 0;
    for season_number in &seasons {
        for episode_number in &episodes {
            files.push(StreamFile {
                file_index: index,
                filename: String::new(),
                season_number: *season_number,
                episode_number: *episode_number,
            });
            index += 1;
        }
    }
    files
}
