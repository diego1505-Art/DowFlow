//! DMM hash-list lookup against DowFlow's additive SQLite index.
//!
//! The list format belongs to Debrid Media Manager (AGPL-3.0-only); DowFlow
//! stores an independently parsed copy in `dowflow-sources.db`.  This scraper
//! reads only the columns it needs, validates every row again, and never
//! writes to the database.  A missing table or file is a configuration error,
//! not an empty search.

use std::collections::HashSet;
use std::path::Path;
use std::time::Duration;

use rusqlite::{Connection, OpenFlags};

use crate::{
    parser,
    scrapers::{ScrapeFailure, ScrapeOutcome, ScrapedStream, StreamFile},
};

const MAX_ROWS: usize = 200;

#[derive(Debug, Clone)]
struct HashlistRow {
    info_hash: String,
    filename: String,
    bytes: i64,
    imdb_id: String,
}

fn valid_hash(value: &str) -> bool {
    value.len() == 40 && value.chars().all(|c| c.is_ascii_hexdigit())
}

fn valid_imdb_id(value: &str) -> bool {
    value
        .strip_prefix("tt")
        .is_some_and(|digits| digits.len() >= 7 && digits.chars().all(|c| c.is_ascii_digit()))
}

/// Read rows by exact hash, or by exact IMDb id when the optional enrichment
/// has mapped a hash to a title.  No title guess is made: an unmapped list is
/// searchable by hash, not silently attached to an unrelated film.
fn query_rows(
    connection: &Connection,
    info_hash: Option<&str>,
    imdb_id: Option<&str>,
) -> Result<Vec<HashlistRow>, ScrapeFailure> {
    let (sql, parameter) = match (info_hash, imdb_id) {
        (Some(hash), _) => (
            "SELECT infohash, filename, bytes, imdb_id FROM dmm_hashlist \
             WHERE infohash = ?1 ORDER BY bytes DESC LIMIT ?2",
            hash.to_ascii_lowercase(),
        ),
        (None, Some(id)) => (
            "SELECT infohash, filename, bytes, imdb_id FROM dmm_hashlist \
             WHERE imdb_id = ?1 ORDER BY bytes DESC LIMIT ?2",
            id.to_string(),
        ),
        (None, None) => {
            return Err(ScrapeFailure {
                kind: "unsupported_id",
                http_status: None,
                message: "DMM Hashlist : hash ou identifiant IMDb requis".to_string(),
            });
        }
    };
    let mut statement = connection.prepare(sql).map_err(|error| ScrapeFailure {
        kind: "invalid_response",
        http_status: None,
        message: format!("DMM Hashlist : table dmm_hashlist illisible ({error})"),
    })?;
    let rows = statement
        .query_map(rusqlite::params![parameter, MAX_ROWS as i64], |row| {
            Ok(HashlistRow {
                info_hash: row.get(0)?,
                filename: row.get(1)?,
                bytes: row.get(2)?,
                imdb_id: row.get(3)?,
            })
        })
        .map_err(|error| ScrapeFailure {
            kind: "invalid_response",
            http_status: None,
            message: format!("DMM Hashlist : requête SQLite invalide ({error})"),
        })?;
    let mut result = Vec::new();
    for row in rows {
        let row = row.map_err(|error| ScrapeFailure {
            kind: "invalid_response",
            http_status: None,
            message: format!("DMM Hashlist : ligne SQLite invalide ({error})"),
        })?;
        result.push(row);
    }
    Ok(result)
}

fn build_streams(
    rows: Vec<HashlistRow>,
    media_type: &str,
    season: Option<i32>,
    episode: Option<i32>,
) -> Vec<ScrapedStream> {
    let mut streams = Vec::new();
    let mut seen = HashSet::new();
    for row in rows {
        if !valid_hash(&row.info_hash) || row.filename.trim().is_empty() {
            continue;
        }
        let info_hash = row.info_hash.to_ascii_lowercase();
        if !seen.insert(info_hash.clone()) {
            continue;
        }
        let parsed = parser::parse_title(&row.filename);
        let is_series = media_type == "series";
        if !is_series && (!parsed.seasons.is_empty() || !parsed.episodes.is_empty()) {
            // A series release must not surface as a movie stream.
            continue;
        }
        if is_series {
            if let Some(wanted) = season {
                if !parsed.seasons.is_empty() && !parsed.seasons.contains(&wanted) {
                    continue;
                }
            }
            if let Some(wanted) = episode {
                if !parsed.episodes.is_empty() && !parsed.episodes.contains(&wanted) {
                    continue;
                }
            }
        }
        let files = if is_series {
            let seasons = if parsed.seasons.is_empty() {
                season.into_iter().collect::<Vec<_>>()
            } else {
                parsed.seasons.clone()
            };
            let episodes = if parsed.episodes.is_empty() {
                episode.into_iter().collect::<Vec<_>>()
            } else {
                parsed.episodes.clone()
            };
            let mut files = Vec::new();
            for file_season in seasons.iter().copied() {
                if episodes.is_empty() {
                    files.push(StreamFile {
                        file_index: 0,
                        filename: row.filename.clone(),
                        season_number: file_season,
                        episode_number: 1,
                    });
                } else {
                    for file_episode in episodes.iter().copied() {
                        files.push(StreamFile {
                            file_index: 0,
                            filename: row.filename.clone(),
                            season_number: file_season,
                            episode_number: file_episode,
                        });
                    }
                }
            }
            if files.is_empty() {
                files.push(StreamFile {
                    file_index: 0,
                    filename: row.filename.clone(),
                    season_number: season.unwrap_or(0),
                    episode_number: episode.unwrap_or(0),
                });
            }
            files
        } else {
            vec![]
        };
        streams.push(ScrapedStream {
            info_hash,
            name: row.filename,
            source: "DMM Hashlist".to_string(),
            seeders: None,
            size: (row.bytes > 0).then_some(row.bytes),
            parsed,
            files,
            is_cached: false,
            torrent_type: crate::db::TorrentType::Public,
            torrent_file: None,
            announce_list: vec![],
            uploader: None,
        });
    }
    streams
}

pub fn scrape(
    db_path: &str,
    info_hash: Option<&str>,
    imdb_id: Option<&str>,
    media_type: &str,
    season: Option<i32>,
    episode: Option<i32>,
) -> Result<ScrapeOutcome, ScrapeFailure> {
    let hash = info_hash.map(|value| value.trim().to_ascii_lowercase());
    if let Some(value) = hash.as_deref() {
        if !valid_hash(value) {
            return Err(ScrapeFailure {
                kind: "unsupported_id",
                http_status: None,
                message: "DMM Hashlist : infohash SHA-1 invalide".to_string(),
            });
        }
    }
    let imdb = imdb_id.map(str::trim).filter(|value| !value.is_empty());
    if hash.is_none() {
        match imdb {
            Some(value) if valid_imdb_id(value) => {}
            Some(_) => {
                return Err(ScrapeFailure {
                    kind: "unsupported_id",
                    http_status: None,
                    message: "DMM Hashlist : identifiant IMDb invalide".to_string(),
                });
            }
            None => {
                return Err(ScrapeFailure {
                    kind: "unsupported_id",
                    http_status: None,
                    message: "DMM Hashlist : hash ou identifiant IMDb requis".to_string(),
                });
            }
        }
    }
    if db_path.trim().is_empty() {
        return Err(ScrapeFailure {
            kind: "missing_config",
            http_status: None,
            message: "DMM Hashlist : base dowflow-sources.db non configurée".to_string(),
        });
    }
    let path = Path::new(db_path);
    if !path.is_file() {
        return Err(ScrapeFailure {
            kind: "missing_config",
            http_status: None,
            message: "DMM Hashlist : base dowflow-sources.db introuvable".to_string(),
        });
    }
    let connection = Connection::open_with_flags(path, OpenFlags::SQLITE_OPEN_READ_ONLY)
        .map_err(|error| ScrapeFailure {
            kind: "missing_config",
            http_status: None,
            message: format!("DMM Hashlist : base SQLite non lisible ({error})"),
        })?;
    // WAL readers normally never wait for a writer, but a checkpoint or a
    // transient lock must not turn a normal UnifiedSearch into an immediate
    // failure.  Keep the wait bounded so an import can never block the worker
    // indefinitely.  The connection is explicitly read-only as well.
    connection
        .busy_timeout(Duration::from_secs(5))
        .map_err(|error| ScrapeFailure {
            kind: "missing_config",
            http_status: None,
            message: format!("DMM Hashlist : configuration SQLite impossible ({error})"),
        })?;
    connection
        .execute_batch("PRAGMA query_only = ON;")
        .map_err(|error| ScrapeFailure {
            kind: "missing_config",
            http_status: None,
            message: format!("DMM Hashlist : base SQLite non lecture seule ({error})"),
        })?;
    let rows = query_rows(&connection, hash.as_deref(), imdb)?;
    // Release the read transaction before returning to the long-lived worker
    // loop; the next request may be a writer/checkpoint on the Python side.
    drop(connection);
    Ok(ScrapeOutcome::streams(build_streams(
        rows,
        media_type,
        season,
        episode,
    )))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn database() -> Connection {
        let connection = Connection::open_in_memory().unwrap();
        connection
            .execute_batch(
                "CREATE TABLE dmm_hashlist (
                    infohash TEXT PRIMARY KEY,
                    filename TEXT NOT NULL,
                    bytes INTEGER NOT NULL,
                    imdb_id TEXT NOT NULL
                );",
            )
            .unwrap();
        connection
            .execute(
                "INSERT INTO dmm_hashlist VALUES (?1, ?2, ?3, ?4)",
                rusqlite::params![
                    "0123456789abcdef0123456789abcdef01234567",
                    "Big.Buck.Bunny.2008.1080p.mkv",
                    123456789i64,
                    "tt1254207"
                ],
            )
            .unwrap();
        connection
            .execute(
                "INSERT INTO dmm_hashlist VALUES (?1, ?2, ?3, ?4)",
                rusqlite::params![
                    "89abcdef0123456789abcdef0123456789abcdef",
                    "Show.S01E02.1080p.mkv",
                    987654321i64,
                    "tt1234567"
                ],
            )
            .unwrap();
        connection
    }

    #[test]
    fn reads_an_exact_hash_and_keeps_the_filename_and_size() {
        let connection = database();
        let rows = query_rows(
            &connection,
            Some("0123456789ABCDEF0123456789ABCDEF01234567"),
            None,
        )
        .unwrap();
        assert_eq!(rows.len(), 1);
        let streams = build_streams(rows, "movie", None, None);
        assert_eq!(streams.len(), 1);
        assert_eq!(streams[0].info_hash, "0123456789abcdef0123456789abcdef01234567");
        assert_eq!(streams[0].size, Some(123456789));
        assert_eq!(streams[0].name, "Big.Buck.Bunny.2008.1080p.mkv");
    }

    #[test]
    fn reads_by_imdb_id_and_rejects_a_movie_row_that_is_an_episode() {
        let connection = database();
        let rows = query_rows(&connection, None, Some("tt1234567")).unwrap();
        let streams = build_streams(rows, "movie", None, None);
        assert!(streams.is_empty());

        let rows = query_rows(&connection, None, Some("tt1234567")).unwrap();
        let streams = build_streams(rows, "series", Some(1), Some(2));
        assert_eq!(streams.len(), 1);
        assert_eq!(streams[0].files[0].season_number, 1);
        assert_eq!(streams[0].files[0].episode_number, 2);
    }

    #[test]
    fn an_absent_hash_is_an_empty_result_not_an_error() {
        let connection = database();
        let rows = query_rows(
            &connection,
            Some("aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"),
            None,
        )
        .unwrap();
        assert!(rows.is_empty());
    }

    #[test]
    fn invalid_hash_and_missing_path_are_distinct_failures() {
        let invalid = scrape("", Some("not-a-hash"), None, "movie", None, None).unwrap_err();
        assert_eq!(invalid.kind, "unsupported_id");
        let missing = scrape(
            "C:/definitely/absent/dowflow-sources.db",
            Some("0123456789abcdef0123456789abcdef01234567"),
            None,
            "movie",
            None,
            None,
        )
        .unwrap_err();
        assert_eq!(missing.kind, "missing_config");
    }
}