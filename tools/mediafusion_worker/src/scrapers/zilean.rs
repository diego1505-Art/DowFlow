use std::sync::Arc;

use reqwest::Client;
use serde_json::{Value, json};
use tokio::sync::Semaphore;

use crate::{
    parser,
    scrapers::{ScrapeFailure, ScrapeOutcome, ScrapedStream, SearchMeta, StreamFile},
    state::KeywordFilterCache,
};

/// POST /dmm/search — broad title lookup.
pub async fn scrape_search(
    client: &Client,
    base_url: &str,
    meta: &SearchMeta,
    media_type: &str,
    season: Option<i32>,
    episode: Option<i32>,
    keyword_filters: &KeywordFilterCache,
) -> Result<Vec<ScrapedStream>, ScrapeFailure> {
    let resp = client
        .post(format!("{base_url}/dmm/search"))
        .timeout(std::time::Duration::from_secs(10))
        .json(&json!({"queryText": meta.title}))
        .send()
        .await
        .map_err(|e| {
            tracing::debug!(
                error_kind = crate::util::http::transport_error_kind(&e),
                "zilean /dmm/search request error: {e}"
            );
            ScrapeFailure::transport("zilean /dmm/search", &e)
        })?;

    let status = resp.status();
    if !status.is_success() {
        return Err(ScrapeFailure::http("zilean /dmm/search", status.as_u16()));
    }

    let raw_items = parse_json_array(resp, "zilean /dmm/search").await?;

    Ok(process_items(raw_items, media_type, season, episode, keyword_filters).await)
}

/// GET /dmm/filtered — structured movie/series lookup.
pub async fn scrape_filtered(
    client: &Client,
    base_url: &str,
    meta: &SearchMeta,
    media_type: &str,
    season: Option<i32>,
    episode: Option<i32>,
    keyword_filters: &KeywordFilterCache,
) -> Result<Vec<ScrapedStream>, ScrapeFailure> {
    let mut filter_params: Vec<(&str, String)> = vec![("Query", meta.title.clone())];
    if media_type == "movie" {
        if let Some(y) = meta.year {
            filter_params.push(("Year", y.to_string()));
        }
    } else {
        if let Some(s) = season {
            filter_params.push(("Season", s.to_string()));
        }
        if let Some(e) = episode {
            filter_params.push(("Episode", e.to_string()));
        }
    }

    let resp = client
        .get(format!("{base_url}/dmm/filtered"))
        .timeout(std::time::Duration::from_secs(10))
        .query(&filter_params)
        .send()
        .await
        .map_err(|e| {
            tracing::debug!(
                error_kind = crate::util::http::transport_error_kind(&e),
                "zilean /dmm/filtered request error: {e}"
            );
            ScrapeFailure::transport("zilean /dmm/filtered", &e)
        })?;

    let status = resp.status();
    if !status.is_success() {
        return Err(ScrapeFailure::http("zilean /dmm/filtered", status.as_u16()));
    }

    let raw_items = parse_json_array(resp, "zilean /dmm/filtered").await?;

    Ok(process_items(raw_items, media_type, season, episode, keyword_filters).await)
}

pub async fn scrape(
    client: &Client,
    base_url: &str,
    meta: &SearchMeta,
    media_type: &str,
    season: Option<i32>,
    episode: Option<i32>,
    keyword_filters: &KeywordFilterCache,
) -> Result<ScrapeOutcome, ScrapeFailure> {
    let (search, filtered) = tokio::join!(
        scrape_search(
            client,
            base_url,
            meta,
            media_type,
            season,
            episode,
            keyword_filters
        ),
        scrape_filtered(
            client,
            base_url,
            meta,
            media_type,
            season,
            episode,
            keyword_filters
        ),
    );
    match (search, filtered) {
        (Ok(search), Ok(filtered)) => {
            let mut seen = std::collections::HashSet::new();
            Ok(ScrapeOutcome::streams(
                search
                    .into_iter()
                    .chain(filtered)
                    .filter(|s| seen.insert(s.info_hash.clone()))
                    .collect(),
            ))
        }
        // One route being down is a warning, not a source failure: the other
        // route still returned a trustworthy answer.
        (Ok(streams), Err(warning)) | (Err(warning), Ok(streams)) => Ok(ScrapeOutcome {
            streams,
            warning: Some(warning),
            indexers: vec![],
        }),
        // Both routes failed: report the explicit server error first, so a
        // broken Zilean is never mistaken for "no results".
        (Err(first), Err(second)) => Err(if first.http_status.is_some() {
            first
        } else {
            second
        }),
    }
}

async fn parse_json_array(
    resp: reqwest::Response,
    source: &str,
) -> Result<Vec<Value>, ScrapeFailure> {
    let body = resp.text().await.map_err(|e| {
        tracing::debug!("zilean response body error: {e}");
        ScrapeFailure::invalid(source, e)
    })?;
    serde_json::from_str::<Vec<Value>>(&body).map_err(|e| {
        tracing::debug!(
            "zilean response parse error: {e} — body: {}",
            body.chars().take(500).collect::<String>()
        );
        ScrapeFailure::invalid(source, e)
    })
}

/// Deterministic fixture entry point. Mirrors `process_items` without the
/// semaphore/task overhead; `expected_hash` provides exact hash filtering
/// because Zilean has no native lookup-by-hash endpoint.
pub fn parse_fixture(
    body: &str,
    media_type: &str,
    season: Option<i32>,
    episode: Option<i32>,
    expected_hash: Option<&str>,
) -> Vec<ScrapedStream> {
    let Ok(items) = serde_json::from_str::<Vec<Value>>(body) else {
        return vec![];
    };
    let filters = KeywordFilterCache::default();
    items
        .iter()
        .filter_map(|item| process_item(item, media_type, season, episode, &filters))
        .filter(|stream| {
            expected_hash.is_none_or(|hash| stream.info_hash.eq_ignore_ascii_case(hash))
        })
        .collect()
}

pub fn retain_info_hash(mut streams: Vec<ScrapedStream>, hash: &str) -> Vec<ScrapedStream> {
    streams.retain(|stream| stream.info_hash.eq_ignore_ascii_case(hash));
    streams
}

async fn process_items(
    raw_items: Vec<Value>,
    media_type: &str,
    season: Option<i32>,
    episode: Option<i32>,
    keyword_filters: &KeywordFilterCache,
) -> Vec<ScrapedStream> {
    if raw_items.is_empty() {
        return vec![];
    }

    let sem = Arc::new(Semaphore::new(10));
    let media_type = media_type.to_string();
    let mut handles = Vec::with_capacity(raw_items.len());

    for item in raw_items {
        let sem = sem.clone();
        let media_type = media_type.clone();
        let kf = keyword_filters.clone();
        handles.push(tokio::spawn(async move {
            let _permit = sem.acquire().await.ok()?;
            process_item(&item, &media_type, season, episode, &kf)
        }));
    }

    let mut results = Vec::new();
    for h in handles {
        if let Ok(Some(s)) = h.await {
            results.push(s);
        }
    }
    results
}

fn process_item(
    item: &Value,
    media_type: &str,
    _season: Option<i32>,
    _episode: Option<i32>,
    keyword_filters: &KeywordFilterCache,
) -> Option<ScrapedStream> {
    let raw_title = item.get("raw_title").and_then(|v| v.as_str())?;

    if keyword_filters.matches_blocked_keyword(raw_title) {
        return None;
    }

    let info_hash = item
        .get("info_hash")
        .and_then(|v| v.as_str())?
        .to_lowercase();
    if info_hash.len() != 40 || !info_hash.chars().all(|c| c.is_ascii_hexdigit()) {
        return None;
    }

    let size = item
        .get("size")
        .and_then(|v| v.as_i64())
        .or_else(|| item.get("size").and_then(|v| v.as_f64()).map(|f| f as i64))
        .map(|s| s.max(0));

    let parsed = parser::parse_title(raw_title);

    let files = if media_type == "series" {
        if parsed.seasons.is_empty() {
            return None;
        }
        let mut f: Vec<StreamFile> = Vec::new();
        if !parsed.episodes.is_empty() {
            for ep in &parsed.episodes {
                f.push(StreamFile {
                    file_index: 0,
                    filename: String::new(),
                    season_number: parsed.seasons[0],
                    episode_number: *ep,
                });
            }
        } else {
            for s in &parsed.seasons {
                f.push(StreamFile {
                    file_index: 0,
                    filename: String::new(),
                    season_number: *s,
                    episode_number: 1,
                });
            }
        }
        f
    } else {
        if !parsed.seasons.is_empty() || !parsed.episodes.is_empty() {
            return None;
        }
        vec![]
    };

    Some(ScrapedStream {
        info_hash,
        name: raw_title.to_string(),
        source: "Zilean DMM".to_string(),
        seeders: None,
        size,
        parsed,
        files,
        is_cached: false,
        torrent_type: crate::db::TorrentType::Public,
        torrent_file: None,
        announce_list: vec![],
        uploader: None,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_title_results_and_filters_invalid_hashes() {
        let streams = parse_fixture(
            include_str!("../../fixtures/zilean.json"),
            "movie",
            None,
            None,
            None,
        );
        assert_eq!(streams.len(), 2);
        assert_eq!(streams[0].source, "Zilean DMM");
        assert_eq!(streams[0].parsed.year, Some(2024));
        assert_eq!(streams[0].parsed.resolution.as_deref(), Some("2160p"));
        assert_eq!(streams[0].size, Some(13_314_398_617));
    }

    #[test]
    fn hash_mode_is_an_exact_filter_over_title_results() {
        let streams = parse_fixture(
            include_str!("../../fixtures/zilean.json"),
            "movie",
            None,
            None,
            Some("ABCDEFABCDEFABCDEFABCDEFABCDEFABCDEFABCD"),
        );
        assert_eq!(streams.len(), 1);
        assert_eq!(
            streams[0].info_hash,
            "abcdefabcdefabcdefabcdefabcdefabcdefabcd"
        );
    }
}
