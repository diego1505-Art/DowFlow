use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};

use crate::models::TorznabEndpoint;
use crate::scrapers::{ScrapedStream, SearchMeta, torrentio, torznab, zilean};
use crate::state::KeywordFilterCache;

const DEFAULT_TIMEOUT_MS: u64 = 15_000;
const MAX_TIMEOUT_MS: u64 = 120_000;

#[derive(Debug, Deserialize)]
struct Request {
    #[serde(default)]
    id: Value,
    op: String,
    source: Option<String>,
    base_url: Option<String>,
    media_type: Option<String>,
    title: Option<String>,
    imdb_id: Option<String>,
    year: Option<i32>,
    season: Option<i32>,
    episode: Option<i32>,
    info_hash: Option<String>,
    timeout_ms: Option<u64>,
    payload: Option<String>,
    endpoint: Option<Endpoint>,
}

#[derive(Debug, Clone, Deserialize)]
struct Endpoint {
    #[serde(default)]
    id: String,
    #[serde(default)]
    name: String,
    url: String,
    #[serde(default)]
    headers: Option<std::collections::HashMap<String, String>>,
    #[serde(default)]
    categories: Vec<i64>,
}

#[derive(Debug, Serialize)]
struct Response {
    id: Value,
    ok: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    source: Option<String>,
    elapsed_ms: u128,
    #[serde(skip_serializing_if = "Option::is_none")]
    streams: Option<Vec<StreamOut>>,
    #[serde(skip_serializing_if = "Option::is_none")]
    error: Option<ErrorOut>,
}

#[derive(Debug, Serialize)]
struct ErrorOut {
    code: String,
    message: String,
}

#[derive(Debug, Serialize)]
struct StreamOut {
    info_hash: String,
    name: String,
    source: String,
    seeders: Option<i32>,
    size: Option<i64>,
    resolution: Option<String>,
    quality: Option<String>,
    codec: Option<String>,
    languages: Vec<String>,
    hdr: Vec<String>,
    seasons: Vec<i32>,
    episodes: Vec<i32>,
    is_cached: bool,
    files: Vec<FileOut>,
}

#[derive(Debug, Serialize)]
struct FileOut {
    file_index: i32,
    season_number: i32,
    episode_number: i32,
}

impl From<ScrapedStream> for StreamOut {
    fn from(stream: ScrapedStream) -> Self {
        Self {
            info_hash: stream.info_hash,
            name: stream.name,
            source: stream.source,
            seeders: stream.seeders,
            size: stream.size,
            resolution: stream.parsed.resolution,
            quality: stream.parsed.quality,
            codec: stream.parsed.codec,
            languages: stream.parsed.languages,
            hdr: stream.parsed.hdr,
            seasons: stream.parsed.seasons,
            episodes: stream.parsed.episodes,
            is_cached: stream.is_cached,
            files: stream
                .files
                .into_iter()
                .map(|file| FileOut {
                    file_index: file.file_index,
                    season_number: file.season_number,
                    episode_number: file.episode_number,
                })
                .collect(),
        }
    }
}

fn error(id: Value, code: &str, message: impl Into<String>) -> Response {
    Response {
        id,
        ok: false,
        source: None,
        elapsed_ms: 0,
        streams: None,
        error: Some(ErrorOut {
            code: code.to_string(),
            message: message.into(),
        }),
    }
}

fn meta(request: &Request) -> SearchMeta {
    SearchMeta {
        media_id: request.imdb_id.clone().unwrap_or_default(),
        imdb_id: request.imdb_id.clone(),
        title: request.title.clone().unwrap_or_default(),
        year: request.year,
    }
}

fn media_type(request: &Request) -> &str {
    request.media_type.as_deref().unwrap_or("movie")
}

fn timeout(request: &Request) -> Duration {
    Duration::from_millis(
        request
            .timeout_ms
            .unwrap_or(DEFAULT_TIMEOUT_MS)
            .clamp(50, MAX_TIMEOUT_MS),
    )
}

fn endpoint(request: &Request) -> Result<TorznabEndpoint, Response> {
    let value = request.endpoint.clone().ok_or_else(|| {
        error(
            request.id.clone(),
            "missing_endpoint",
            "torznab endpoint required",
        )
    })?;
    Ok(TorznabEndpoint {
        id: value.id,
        name: if value.name.is_empty() {
            "torznab".to_string()
        } else {
            value.name
        },
        url: value.url,
        headers: value.headers,
        categories: value.categories,
    })
}

async fn fixture(request: &Request) -> Result<Vec<ScrapedStream>, Response> {
    let payload = request.payload.as_deref().ok_or_else(|| {
        error(
            request.id.clone(),
            "missing_payload",
            "fixture payload required",
        )
    })?;
    let source = request.source.as_deref().unwrap_or("");
    match source {
        "torrentio" => Ok(torrentio::parse_fixture(payload)),
        "zilean" => Ok(zilean::parse_fixture(
            payload,
            media_type(request),
            request.season,
            request.episode,
            request.info_hash.as_deref(),
        )),
        "torznab" => Ok(torznab::parse_xml(
            payload,
            "fixture",
            media_type(request),
            request.season,
            request.episode,
            &KeywordFilterCache::default(),
        )),
        _ => Err(error(
            request.id.clone(),
            "unknown_source",
            "fixture source must be torrentio, zilean or torznab",
        )),
    }
}

async fn live(request: &Request) -> Result<Vec<ScrapedStream>, Response> {
    let source = request.source.as_deref().unwrap_or("");
    let client = reqwest::Client::builder()
        .timeout(timeout(request))
        .build()
        .map_err(|e| error(request.id.clone(), "http_client", e.to_string()))?;
    let base_url = request
        .base_url
        .as_deref()
        .unwrap_or("")
        .trim_end_matches('/');
    let title = request.title.as_deref().unwrap_or("");

    match source {
        "torrentio" => {
            if base_url.is_empty() {
                return Err(error(
                    request.id.clone(),
                    "missing_base_url",
                    "base_url required for torrentio",
                ));
            }
            Ok(torrentio::scrape(
                &client,
                base_url,
                &meta(request),
                media_type(request),
                request.season,
                request.episode,
            )
            .await)
        }
        "zilean" | "zilean_hash" => {
            if base_url.is_empty() {
                return Err(error(
                    request.id.clone(),
                    "missing_base_url",
                    "base_url required for zilean",
                ));
            }
            if title.is_empty() {
                return Err(error(
                    request.id.clone(),
                    "unsupported_hash_lookup",
                    "Zilean exposes title search only; provide title and filter the returned streams by info_hash",
                ));
            }
            let filters = KeywordFilterCache::default();
            let streams = zilean::scrape(
                &client,
                base_url,
                &meta(request),
                media_type(request),
                request.season,
                request.episode,
                &filters,
            )
            .await;
            if let Some(hash) = request.info_hash.as_deref() {
                Ok(zilean::retain_info_hash(streams, hash))
            } else {
                Ok(streams)
            }
        }
        "torznab" => {
            let endpoint = endpoint(request)?;
            Ok(torznab::scrape(
                &client,
                &[endpoint],
                &meta(request),
                media_type(request),
                request.season,
                request.episode,
                &KeywordFilterCache::default(),
            )
            .await)
        }
        _ => Err(error(
            request.id.clone(),
            "unknown_source",
            "source must be torrentio, zilean, zilean_hash or torznab",
        )),
    }
}

async fn handle(request: Request) -> Response {
    let started = Instant::now();
    let id = request.id.clone();

    if request.op == "shutdown" || request.op == "ping" {
        return Response {
            id,
            ok: true,
            source: None,
            elapsed_ms: 0,
            streams: None,
            error: None,
        };
    }

    let result = match request.op.as_str() {
        "fixture" => fixture(&request).await,
        "search" => tokio::time::timeout(timeout(&request), live(&request))
            .await
            .unwrap_or_else(|_| {
                Err(error(
                    request.id.clone(),
                    "timeout",
                    "request exceeded its timeout",
                ))
            }),
        _ => Err(error(
            request.id.clone(),
            "unknown_op",
            "op must be ping, fixture, search or shutdown",
        )),
    };

    match result {
        Ok(streams) => Response {
            id,
            ok: true,
            source: request.source,
            elapsed_ms: started.elapsed().as_millis(),
            streams: Some(streams.into_iter().map(StreamOut::from).collect()),
            error: None,
        },
        Err(mut response) => {
            response.elapsed_ms = started.elapsed().as_millis();
            response
        }
    }
}

fn invalid_json(line: &str) -> Response {
    error(
        Value::Null,
        "invalid_json",
        format!(
            "request is not valid JSON: {}",
            line.chars().take(160).collect::<String>()
        ),
    )
}

pub async fn run() -> i32 {
    let stdin = tokio::io::stdin();
    let mut reader = BufReader::new(stdin).lines();
    let mut stdout = tokio::io::stdout();

    loop {
        let line = match reader.next_line().await {
            Ok(Some(line)) => line,
            Ok(None) => return 0,
            Err(e) => {
                tracing::error!(error = %e, "stdin read failed");
                return 1;
            }
        };
        if line.trim().is_empty() {
            continue;
        }
        let request = match serde_json::from_str::<Request>(&line) {
            Ok(request) => request,
            Err(e) => {
                let response = invalid_json(&line);
                tracing::warn!(error = %e, "invalid request");
                if write_response(&mut stdout, &response).await.is_err() {
                    return 1;
                }
                continue;
            }
        };
        let shutdown = request.op == "shutdown";
        let response = handle(request).await;
        if write_response(&mut stdout, &response).await.is_err() {
            return 1;
        }
        if shutdown {
            return 0;
        }
    }
}

async fn write_response(
    stdout: &mut tokio::io::Stdout,
    response: &Response,
) -> Result<(), std::io::Error> {
    let encoded = serde_json::to_string(response).unwrap_or_else(|_| {
        json!({
            "id": null,
            "ok": false,
            "elapsed_ms": 0,
            "error": {"code": "serialization", "message": "response serialization failed"}
        })
        .to_string()
    });
    stdout.write_all(encoded.as_bytes()).await?;
    stdout.write_all(b"\n").await?;
    stdout.flush().await
}
