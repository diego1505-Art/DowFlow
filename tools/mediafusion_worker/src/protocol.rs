use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};

use crate::metadata::{self, Metadata};
use crate::models::TorznabEndpoint;
use crate::scrapers::{
    ScrapeFailure, ScrapeOutcome, ScrapedStream, SearchMeta, dmm_hashlist, torrentio, torznab,
    zilean,
};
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
    db_path: Option<String>,
    timeout_ms: Option<u64>,
    payload: Option<String>,
    endpoint: Option<Endpoint>,
    endpoints: Option<Vec<Endpoint>>,
    // BEP-9 metadata request options.  Peers are explicit only for local
    // tests/development; the normal path discovers peers through the DHT.
    peers: Option<Vec<String>>,
    filename: Option<String>,
    file_index: Option<i32>,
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
    #[serde(default)]
    timeout_ms: Option<u64>,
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
    metadata: Option<Metadata>,
    #[serde(skip_serializing_if = "Option::is_none")]
    error: Option<ErrorOut>,
    // Structured source status: "ok", "empty", "http_error", "timeout",
    // "network_error", "invalid_response", "unsupported_id"...  An
    // unavailable source is never serialized as a successful zero-result.
    #[serde(skip_serializing_if = "Option::is_none")]
    outcome: Option<OutcomeOut>,
    #[serde(skip_serializing_if = "Option::is_none")]
    indexers: Option<Vec<IndexerOut>>,
}

#[derive(Debug, Serialize)]
struct IndexerOut {
    id: String,
    name: String,
    streams: usize,
    kind: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    http_status: Option<u16>,
    #[serde(skip_serializing_if = "Option::is_none")]
    message: Option<String>,
}

#[derive(Debug, Serialize)]
struct ErrorOut {
    code: String,
    message: String,
}

#[derive(Debug, Serialize)]
struct OutcomeOut {
    kind: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    http_status: Option<u16>,
    message: String,
}

impl From<ScrapeFailure> for OutcomeOut {
    fn from(failure: ScrapeFailure) -> Self {
        Self {
            kind: failure.kind.to_string(),
            http_status: failure.http_status,
            message: failure.message,
        }
    }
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
    let message = message.into();
    Response {
        id,
        ok: false,
        source: None,
        elapsed_ms: 0,
        streams: None,
        metadata: None,
        error: Some(ErrorOut {
            code: code.to_string(),
            message: message.clone(),
        }),
        outcome: Some(OutcomeOut {
            kind: code.to_string(),
            http_status: None,
            message,
        }),
        indexers: None,
    }
}

fn failure_response(id: Value, source: Option<String>, failure: ScrapeFailure) -> Response {
    Response {
        id,
        ok: false,
        source,
        elapsed_ms: 0,
        streams: None,
        metadata: None,
        error: Some(ErrorOut {
            code: failure.kind.to_string(),
            message: failure.message.clone(),
        }),
        outcome: Some(failure.into()),
        indexers: None,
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

fn to_torznab_endpoint(value: Endpoint) -> TorznabEndpoint {
    TorznabEndpoint {
        id: value.id,
        name: if value.name.is_empty() {
            "torznab".to_string()
        } else {
            value.name
        },
        url: value.url,
        headers: value.headers,
        categories: value.categories,
        timeout_ms: value.timeout_ms,
    }
}

fn endpoints(request: &Request) -> Result<Vec<TorznabEndpoint>, Response> {
    let values = request
        .endpoints
        .clone()
        .or_else(|| request.endpoint.clone().map(|endpoint| vec![endpoint]))
        .unwrap_or_default();
    if values.is_empty() {
        return Err(error(
            request.id.clone(),
            "missing_endpoint",
            "torznab endpoint required",
        ));
    }
    Ok(values.into_iter().map(to_torznab_endpoint).collect())
}

fn invalid(message: impl Into<String>) -> ScrapeFailure {
    ScrapeFailure {
        kind: "invalid_request",
        http_status: None,
        message: message.into(),
    }
}

fn missing_base(source: &str) -> ScrapeFailure {
    ScrapeFailure {
        kind: "missing_base_url",
        http_status: None,
        message: format!("base_url required for {source}"),
    }
}

/// Resolve one magnet's info dictionary over BEP-9.  This operation is
/// independent from every scraper: it only needs an infohash and returns the
/// physical file list, never a downloaded media file.
async fn handle_metadata(request: Request) -> Response {
    let started = Instant::now();
    let id = request.id.clone();
    let info_hash = request.info_hash.clone().unwrap_or_default();
    let peers = match request.peers.as_ref() {
        None => None,
        Some(values) => {
            if values.len() > 80 {
                let mut response = error(
                    id,
                    "invalid_peers",
                    "80 adresses de pairs maximum",
                );
                response.source = Some("torrent_metadata".to_string());
                response.elapsed_ms = started.elapsed().as_millis();
                return response;
            }
            let mut parsed = Vec::with_capacity(values.len());
            for value in values {
                let address = match value.trim().parse::<std::net::SocketAddr>() {
                    Ok(address) => address,
                    Err(_) => {
                        let mut response = error(
                            id,
                            "invalid_peers",
                            "adresse de pair invalide (IP:port attendu)",
                        );
                        response.source = Some("torrent_metadata".to_string());
                        response.elapsed_ms = started.elapsed().as_millis();
                        return response;
                    }
                };
                parsed.push(address);
            }
            Some(parsed)
        }
    };

    let result = tokio::time::timeout(
        timeout(&request),
        metadata::resolve(
            &info_hash,
            timeout(&request),
            peers,
            request.season,
            request.episode,
            request.filename.as_deref(),
            request.file_index,
        ),
    )
    .await;

    match result {
        Ok(Ok(metadata)) => Response {
            id,
            ok: true,
            source: Some("torrent_metadata".to_string()),
            elapsed_ms: started.elapsed().as_millis(),
            streams: None,
            metadata: Some(metadata),
            error: None,
            outcome: Some(OutcomeOut {
                kind: "ok".to_string(),
                http_status: None,
                message: String::new(),
            }),
            indexers: None,
        },
        Ok(Err(failure)) => {
            let mut response = error(id, failure.kind, failure.message);
            response.source = Some("torrent_metadata".to_string());
            response.elapsed_ms = started.elapsed().as_millis();
            response
        }
        Err(_) => {
            let mut response = error(
                id,
                "timeout",
                "délai de récupération des métadonnées dépassé",
            );
            response.source = Some("torrent_metadata".to_string());
            response.elapsed_ms = started.elapsed().as_millis();
            response
        }
    }
}

async fn fixture(request: &Request) -> Result<ScrapeOutcome, ScrapeFailure> {
    let payload = request
        .payload
        .as_deref()
        .ok_or_else(|| invalid("fixture payload required"))?;
    let source = request.source.as_deref().unwrap_or("");
    match source {
        "torrentio" => Ok(ScrapeOutcome::streams(torrentio::parse_fixture(payload))),
        "zilean" => Ok(ScrapeOutcome::streams(zilean::parse_fixture(
            payload,
            media_type(request),
            request.season,
            request.episode,
            request.info_hash.as_deref(),
        ))),
        "torznab" => Ok(ScrapeOutcome::streams(torznab::parse_xml(
            payload,
            "fixture",
            media_type(request),
            request.season,
            request.episode,
            &KeywordFilterCache::default(),
        ))),
        "dmm_hashlist" => Err(ScrapeFailure {
            kind: "invalid_request",
            http_status: None,
            message: "dmm_hashlist ne lit pas de fixture".to_string(),
        }),
        _ => Err(ScrapeFailure {
            kind: "unknown_source",
            http_status: None,
            message: "fixture source must be torrentio, zilean or torznab".to_string(),
        }),
    }
}

async fn live(request: &Request) -> Result<ScrapeOutcome, ScrapeFailure> {
    let source = request.source.as_deref().unwrap_or("");
    let client = reqwest::Client::builder()
        .timeout(timeout(request))
        .build()
        .map_err(|e| ScrapeFailure {
            kind: "http_client",
            http_status: None,
            message: e.to_string(),
        })?;
    let base_url = request
        .base_url
        .as_deref()
        .unwrap_or("")
        .trim_end_matches('/');
    let title = request.title.as_deref().unwrap_or("");

    match source {
        "torrentio" => {
            if base_url.is_empty() {
                return Err(missing_base("torrentio"));
            }
            torrentio::scrape(
                &client,
                base_url,
                &meta(request),
                media_type(request),
                request.season,
                request.episode,
            )
            .await
        }
        "zilean" | "zilean_hash" => {
            if base_url.is_empty() {
                return Err(missing_base("zilean"));
            }
            if title.is_empty() {
                return Err(ScrapeFailure {
                    kind: "unsupported_hash_lookup",
                    http_status: None,
                    message: "Zilean exposes title search only; provide title and filter the returned streams by info_hash".to_string(),
                });
            }
            let filters = KeywordFilterCache::default();
            let outcome = zilean::scrape(
                &client,
                base_url,
                &meta(request),
                media_type(request),
                request.season,
                request.episode,
                &filters,
            )
            .await?;
            let streams = if let Some(hash) = request.info_hash.as_deref() {
                zilean::retain_info_hash(outcome.streams, hash)
            } else {
                outcome.streams
            };
            Ok(ScrapeOutcome {
                streams,
                warning: outcome.warning,
                indexers: vec![],
            })
        }
        "torznab" => {
            let endpoints = endpoints(request).map_err(|response| ScrapeFailure {
                kind: "missing_endpoint",
                http_status: None,
                message: response
                    .error
                    .map(|error| error.message)
                    .unwrap_or_else(|| "torznab endpoint required".to_string()),
            })?;
            torznab::scrape_report(
                &client,
                &endpoints,
                &meta(request),
                media_type(request),
                request.season,
                request.episode,
                &KeywordFilterCache::default(),
            )
            .await
        }
        "dmm_hashlist" => dmm_hashlist::scrape(
            request.db_path.as_deref().unwrap_or(""),
            request.info_hash.as_deref(),
            request.imdb_id.as_deref(),
            media_type(request),
            request.season,
            request.episode,
        ),
        _ => Err(ScrapeFailure {
            kind: "unknown_source",
            http_status: None,
            message: "source must be torrentio, zilean, zilean_hash, torznab or dmm_hashlist"
                .to_string(),
        }),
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
            metadata: None,
            error: None,
            outcome: None,
            indexers: None,
        };
    }

    if request.op == "metadata" {
        return handle_metadata(request).await;
    }

    let result = match request.op.as_str() {
        "fixture" => fixture(&request).await,
        "search" => tokio::time::timeout(timeout(&request), live(&request))
            .await
            .unwrap_or_else(|_| {
                Err(ScrapeFailure {
                    kind: "timeout",
                    http_status: None,
                    message: "request exceeded its timeout".to_string(),
                })
            }),
        _ => Err(ScrapeFailure {
            kind: "unknown_op",
            http_status: None,
            message: "op must be ping, fixture, search, metadata or shutdown".to_string(),
        }),
    };

    match result {
        Ok(outcome) => {
            let kind = if outcome.streams.is_empty() {
                "empty"
            } else {
                "ok"
            };
            let message = outcome
                .warning
                .as_ref()
                .map(|warning| warning.message.clone())
                .unwrap_or_default();
            Response {
                id,
                ok: true,
                source: request.source,
                elapsed_ms: started.elapsed().as_millis(),
                streams: Some(outcome.streams.into_iter().map(StreamOut::from).collect()),
                metadata: None,
                error: None,
                outcome: Some(OutcomeOut {
                    kind: kind.to_string(),
                    http_status: None,
                    message,
                }),
                indexers: Some(
                    outcome
                        .indexers
                        .into_iter()
                        .map(|indexer| {
                            let (kind, http_status, message) = match indexer.failure {
                                Some(failure) => (
                                    failure.kind.to_string(),
                                    failure.http_status,
                                    Some(failure.message),
                                ),
                                None if indexer.streams > 0 => {
                                    ("ok".to_string(), None, None)
                                }
                                None => ("empty".to_string(), None, None),
                            };
                            IndexerOut {
                                id: indexer.id,
                                name: indexer.name,
                                streams: indexer.streams,
                                kind,
                                http_status,
                                message,
                            }
                        })
                        .collect(),
                ),
            }
        }
        Err(failure) => {
            let mut response = failure_response(id, request.source, failure);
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
