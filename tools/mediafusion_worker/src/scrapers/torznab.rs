use reqwest::Client;

use crate::{
    models::TorznabEndpoint,
    parser,
    scrapers::{
        ScrapeFailure, ScrapeIndexer, ScrapeOutcome, ScrapedStream, SearchMeta,
        common::build_series_files,
    },
    state::KeywordFilterCache,
};

const MOVIE_CATS: &[i64] = &[2000, 2010, 2020, 2030, 2040, 2045, 2050, 2060, 2070];
const TV_CATS: &[i64] = &[5000, 5010, 5020, 5030, 5040, 5045, 5050, 5060, 5070];

/// Scrape all enabled user-configured Torznab endpoints concurrently.
pub async fn scrape(
    client: &Client,
    endpoints: &[TorznabEndpoint],
    meta: &SearchMeta,
    media_type: &str,
    season: Option<i32>,
    episode: Option<i32>,
    keyword_filters: &KeywordFilterCache,
) -> Result<ScrapeOutcome, ScrapeFailure> {
    let outcome = scrape_report(
        client,
        endpoints,
        meta,
        media_type,
        season,
        episode,
        keyword_filters,
    )
    .await?;
    let answered = outcome
        .indexers
        .iter()
        .any(|indexer| indexer.failure.is_none());
    if !answered {
        return Err(outcome.warning.unwrap_or_else(|| {
            ScrapeFailure::invalid("torznab", "aucun endpoint n'a répondu")
        }));
    }
    Ok(outcome)
}

/// Same concurrent scrape, but every endpoint also keeps its own outcome so
/// DowFlow can display one diagnostic per configured indexer.
pub async fn scrape_report(
    client: &Client,
    endpoints: &[TorznabEndpoint],
    meta: &SearchMeta,
    media_type: &str,
    season: Option<i32>,
    episode: Option<i32>,
    keyword_filters: &KeywordFilterCache,
) -> Result<ScrapeOutcome, ScrapeFailure> {
    let mut handles = Vec::with_capacity(endpoints.len());

    for ep in endpoints {
        let client = client.clone();
        let ep = ep.clone();
        let meta_title = meta.title.clone();
        let meta_year = meta.year;
        let imdb_id = meta.imdb_id.clone();
        let mt = media_type.to_string();
        let kf = keyword_filters.clone();
        let id = ep.id.clone();
        let name = ep.name.clone();

        handles.push((
            id,
            name,
            tokio::spawn(async move {
                query_endpoint(
                    &client,
                    &ep,
                    &meta_title,
                    meta_year,
                    imdb_id.as_deref(),
                    &mt,
                    season,
                    episode,
                    &kf,
                )
                .await
            }),
        ));
    }

    // Every endpoint is independent: one broken indexer must not hide the
    // streams of the others, and a source with no working endpoint is reported
    // as a failure, never as a successful empty search.
    let mut all = Vec::new();
    let mut indexers = Vec::with_capacity(handles.len());
    let mut warning: Option<ScrapeFailure> = None;
    for (id, name, handle) in handles {
        match handle.await {
            Ok(Ok(streams)) => {
                indexers.push(ScrapeIndexer {
                    id,
                    name,
                    streams: streams.len(),
                    failure: None,
                });
                all.extend(streams);
            }
            Ok(Err(failure)) => {
                warning.get_or_insert(failure.clone());
                indexers.push(ScrapeIndexer {
                    id,
                    name,
                    streams: 0,
                    failure: Some(failure),
                });
            }
            Err(e) => {
                tracing::debug!("torznab endpoint task panicked: {e}");
                indexers.push(ScrapeIndexer {
                    id,
                    name,
                    streams: 0,
                    failure: Some(ScrapeFailure::invalid(
                        "torznab",
                        format!("tâche interrompue: {e}"),
                    )),
                });
            }
        }
    }
    if indexers.is_empty() {
        return Err(ScrapeFailure::invalid(
            "torznab",
            "aucun endpoint configuré",
        ));
    }
    Ok(ScrapeOutcome {
        streams: all,
        warning,
        indexers,
    })
}

#[allow(clippy::too_many_arguments)]
async fn query_endpoint(
    client: &Client,
    ep: &TorznabEndpoint,
    title: &str,
    year: Option<i32>,
    imdb_id: Option<&str>,
    media_type: &str,
    season: Option<i32>,
    episode: Option<i32>,
    keyword_filters: &KeywordFilterCache,
) -> Result<Vec<ScrapedStream>, ScrapeFailure> {
    let params = build_query(
        &ep.categories,
        title,
        year,
        imdb_id,
        media_type,
        season,
        episode,
    );

    // Each indexer gets its own deadline, so a slow indexer cannot consume the
    // budget of the healthy ones.
    let endpoint_timeout = std::time::Duration::from_millis(
        ep.timeout_ms.unwrap_or(30_000).clamp(50, 120_000),
    );
    let mut req = client
        .get(&ep.url)
        .query(&params)
        .timeout(endpoint_timeout);
    if let Some(hdrs) = &ep.headers {
        for (k, v) in hdrs {
            req = req.header(k.as_str(), v.as_str());
        }
    }

    let response = req.send().await.map_err(|e| {
        tracing::debug!(
            error_kind = crate::util::http::transport_error_kind(&e),
            "torznab {}: request failed: {e}",
            ep.name
        );
        ScrapeFailure::transport(&ep.name, &e)
    })?;

    let status = response.status();
    if !status.is_success() {
        tracing::debug!("torznab {}: answered {status}", ep.name);
        return Err(ScrapeFailure::http(&ep.name, status.as_u16()));
    }

    let text = response.text().await.map_err(|e| {
        tracing::debug!("torznab {}: body read failed: {e}", ep.name);
        ScrapeFailure::invalid(&ep.name, e)
    })?;

    Ok(parse_xml(
        &text,
        &ep.name,
        media_type,
        season,
        episode,
        keyword_filters,
    ))
}

/// Build the Torznab query parameters independently of the HTTP client so the
/// request behavior can be tested deterministically.
pub fn build_query(
    categories: &[i64],
    title: &str,
    year: Option<i32>,
    imdb_id: Option<&str>,
    media_type: &str,
    season: Option<i32>,
    episode: Option<i32>,
) -> Vec<(String, String)> {
    let is_series = media_type == "series";
    let cats: Vec<i64> = if categories.is_empty() {
        if is_series {
            TV_CATS.to_vec()
        } else {
            MOVIE_CATS.to_vec()
        }
    } else {
        categories.to_vec()
    };

    let cat_str = cats
        .iter()
        .map(|c| c.to_string())
        .collect::<Vec<_>>()
        .join(",");
    let mut params: Vec<(String, String)> = vec![("cat".into(), cat_str)];

    if let Some(id) = imdb_id.filter(|s| !s.is_empty()) {
        params.push(("imdbid".into(), id.to_string()));
        if is_series {
            params.push(("t".into(), "tvsearch".into()));
            if let Some(s) = season {
                params.push(("season".into(), s.to_string()));
            }
            if let Some(e) = episode {
                params.push(("ep".into(), e.to_string()));
            }
        } else {
            params.push(("t".into(), "movie".into()));
        }
    } else {
        params.push(("t".into(), "search".into()));
        let query = if is_series {
            match (season, episode) {
                (Some(s), Some(e)) => format!("{title} S{s:02}E{e:02}"),
                (Some(s), None) => format!("{title} S{s:02}"),
                _ => title.to_string(),
            }
        } else if let Some(y) = year {
            format!("{title} {y}")
        } else {
            title.to_string()
        };
        params.push(("q".into(), query));
    }
    params
}

// ─── XML parser ───────────────────────────────────────────────────────────────

struct XmlItem {
    title: Option<String>,
    link: Option<String>,
    enclosure_length: Option<i64>,
    info_hash: Option<String>,
    magnet_url: Option<String>,
    seeders: Option<i32>,
    size: Option<i64>,
}

impl XmlItem {
    fn new() -> Self {
        XmlItem {
            title: None,
            link: None,
            enclosure_length: None,
            info_hash: None,
            magnet_url: None,
            seeders: None,
            size: None,
        }
    }
}

pub fn parse_xml(
    xml: &str,
    source: &str,
    media_type: &str,
    season: Option<i32>,
    episode: Option<i32>,
    keyword_filters: &KeywordFilterCache,
) -> Vec<ScrapedStream> {
    use quick_xml::Reader;
    use quick_xml::events::Event;

    let mut reader = Reader::from_str(xml);
    reader.config_mut().trim_text(true);

    let mut buf = Vec::new();
    let mut results = Vec::new();

    let mut in_item = false;
    let mut current: XmlItem = XmlItem::new();
    let mut current_text_field: Option<&'static str> = None;

    loop {
        match reader.read_event_into(&mut buf) {
            Ok(Event::Start(e)) => match e.local_name().as_ref() {
                b"item" => {
                    in_item = true;
                    current = XmlItem::new();
                }
                b"title" if in_item => current_text_field = Some("title"),
                b"link" if in_item => current_text_field = Some("link"),
                b"size" if in_item => current_text_field = Some("size"),
                // Some indexers send non-self-closing attributes / enclosures.
                b"attr" if in_item => apply_attr(&mut current, &e),
                b"enclosure" if in_item => apply_enclosure(&mut current, &e),
                _ => {}
            },
            Ok(Event::Empty(e)) if in_item => {
                // <torznab:attr name="..." value="..."/>  or  <enclosure .../>
                match e.local_name().as_ref() {
                    b"attr" => apply_attr(&mut current, &e),
                    b"enclosure" => apply_enclosure(&mut current, &e),
                    _ => {}
                }
            }
            // Titles and links are often wrapped in CDATA: the reader emits a
            // CData event instead of a Text event, and the field was dropped.
            Ok(Event::CData(e)) => {
                if let Some(field) = current_text_field.take() {
                    let text = String::from_utf8_lossy(e.into_inner().as_ref()).into_owned();
                    apply_text(&mut current, field, text);
                }
            }
            Ok(Event::Text(e)) => {
                if let Some(field) = current_text_field.take() {
                    let text = e.decode().unwrap_or_default().into_owned();
                    apply_text(&mut current, field, text);
                }
            }
            // An empty <title></title> must not leave the field armed for the
            // next unrelated text (optional fields are common in Torznab).
            Ok(Event::End(e)) if in_item => match e.local_name().as_ref() {
                b"title" | b"link" | b"size" => current_text_field = None,
                b"item" => {
                    in_item = false;
                    current_text_field = None;
                    if let Some(s) = finalize_item(
                        current,
                        source,
                        media_type,
                        season,
                        episode,
                        keyword_filters,
                    ) {
                        results.push(s);
                    }
                    current = XmlItem::new();
                }
                _ => {}
            },
            Ok(Event::Eof) => break,
            Err(e) => {
                tracing::debug!("torznab xml parse error: {e}");
                break;
            }
            _ => {}
        }
        buf.clear();
    }

    results
}

fn apply_text(item: &mut XmlItem, field: &'static str, text: String) {
    let text = text.trim().to_string();
    match field {
        "title" => item.title = Some(text),
        "link" => item.link = Some(text),
        "size" => item.size = text.parse().ok(),
        _ => {}
    }
}

/// Read a `<torznab:attr name="..." value="..."/>` element.  Attribute
/// names are matched case-insensitively because indexers disagree on case.
fn apply_attr(item: &mut XmlItem, element: &quick_xml::events::BytesStart<'_>) {
    let mut name = None::<String>;
    let mut value = None::<String>;
    for attr in element.attributes().flatten() {
        match attr.key.local_name().as_ref() {
            b"name" => {
                name = attr
                    .normalized_value(quick_xml::XmlVersion::Implicit1_0)
                    .ok()
                    .map(|v| v.into_owned());
            }
            b"value" => {
                value = attr
                    .normalized_value(quick_xml::XmlVersion::Implicit1_0)
                    .ok()
                    .map(|v| v.into_owned());
            }
            _ => {}
        }
    }
    let name = name.unwrap_or_default().to_ascii_lowercase();
    let Some(value) = value else { return };
    match name.as_str() {
        "infohash" => {
            let hash = value.trim().to_lowercase();
            if hash.len() == 40 && hash.chars().all(|c| c.is_ascii_hexdigit()) {
                item.info_hash = Some(hash);
            }
        }
        "magneturl" => item.magnet_url = Some(value),
        "seeders" => item.seeders = value.trim().parse().ok(),
        "size" => item.size = value.trim().parse().ok(),
        _ => {}
    }
}

fn apply_enclosure(item: &mut XmlItem, element: &quick_xml::events::BytesStart<'_>) {
    for attr in element.attributes().flatten() {
        if attr.key.local_name().as_ref() == b"length" {
            item.enclosure_length = attr
                .normalized_value(quick_xml::XmlVersion::Implicit1_0)
                .ok()
                .and_then(|v| v.parse().ok());
        }
    }
}

fn finalize_item(
    item: XmlItem,
    source: &str,
    media_type: &str,
    season: Option<i32>,
    episode: Option<i32>,
    keyword_filters: &KeywordFilterCache,
) -> Option<ScrapedStream> {
    let title = item.title?.trim().to_string();
    if title.is_empty() || keyword_filters.matches_blocked_keyword(&title) {
        return None;
    }

    let info_hash = item
        .info_hash
        .or_else(|| {
            item.magnet_url
                .as_deref()
                .and_then(parser::extract_info_hash)
        })
        .or_else(|| {
            item.link.as_deref().and_then(|l| {
                if l.starts_with("magnet:") {
                    parser::extract_info_hash(l)
                } else {
                    None
                }
            })
        })?;

    let size = item.size.or(item.enclosure_length);
    let parsed = parser::parse_title(&title);
    let files = if media_type == "series" {
        build_series_files(&parsed, season, episode)
    } else {
        vec![]
    };

    Some(ScrapedStream {
        info_hash,
        name: title,
        source: source.to_string(),
        seeders: item.seeders,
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
    fn parses_xml_attributes_magnet_and_enclosure_size() {
        let streams = parse_xml(
            include_str!("../../fixtures/torznab.xml"),
            "fixture",
            "movie",
            None,
            None,
            &KeywordFilterCache::default(),
        );
        assert_eq!(streams.len(), 3);
        assert_eq!(
            streams[0].info_hash,
            "0123456789abcdef0123456789abcdef01234567"
        );
        assert_eq!(streams[0].seeders, Some(321));
        assert_eq!(streams[0].size, Some(13_314_398_617));
        assert_eq!(
            streams[1].info_hash,
            "abcdefabcdefabcdefabcdefabcdefabcdefabcd"
        );
        assert_eq!(streams[1].seeders, Some(12));
    }

    #[test]
    fn builds_imdb_and_title_queries() {
        let movie = build_query(
            &[],
            "Dune: Part Two",
            Some(2024),
            Some("tt15239678"),
            "movie",
            None,
            None,
        );
        assert!(movie.contains(&("imdbid".into(), "tt15239678".into())));
        assert!(movie.contains(&("t".into(), "movie".into())));
        assert_eq!(
            movie[0].1,
            MOVIE_CATS
                .iter()
                .map(|c| c.to_string())
                .collect::<Vec<_>>()
                .join(",")
        );

        let series = build_query(&[], "Dune", None, None, "series", Some(2), Some(3));
        assert!(series.contains(&("t".into(), "search".into())));
        assert!(series.contains(&("q".into(), "Dune S02E03".into())));
    }

    #[test]
    fn applies_keyword_filter_before_returning_results() {
        let filters = KeywordFilterCache {
            stream_keywords: vec!["cam".into()],
            whitelist: vec![],
        };
        let streams = parse_xml(
            include_str!("../../fixtures/torznab.xml"),
            "fixture",
            "movie",
            None,
            None,
            &filters,
        );
        assert_eq!(streams.len(), 2);
    }

    fn meta() -> SearchMeta {
        SearchMeta {
            media_id: "tt1254207".to_string(),
            imdb_id: Some("tt1254207".to_string()),
            title: "Big Buck Bunny".to_string(),
            year: Some(2008),
        }
    }

    fn parse(xml: &str) -> Vec<ScrapedStream> {
        parse_xml(
            xml,
            "fixture",
            "movie",
            None,
            None,
            &KeywordFilterCache::default(),
        )
    }

    /// One-request HTTP server returning `status` and `body` on loopback.
    fn serve_once(status: u16, body: &'static str) -> std::net::SocketAddr {
        use std::io::{Read, Write};

        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let addr = listener.local_addr().unwrap();
        std::thread::spawn(move || {
            if let Ok((mut stream, _)) = listener.accept() {
                let mut buffer = [0u8; 2048];
                let _ = stream.read(&mut buffer);
                let reason = match status {
                    404 => "Not Found",
                    _ => "Internal Server Error",
                };
                let response = format!(
                    "HTTP/1.1 {status} {reason}\r\nContent-Type: application/xml\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
                    body.len()
                );
                let _ = stream.write_all(response.as_bytes());
            }
        });
        addr
    }

    #[test]
    fn parses_cdata_titles_and_optional_fields() {
        let streams = parse(
            r#"<?xml version="1.0"?>
            <rss xmlns:torznab="http://torznab.com/schemas/2015/feed"><channel>
              <item>
                <title><![CDATA[Dune.Part.Two.2024.2160p.WEB-DL.HDR]]></title>
                <torznab:attr name="MAGNETURL" value="magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567&amp;dn=Dune" />
                <torznab:attr name="SEEDERS" value="42" />
                <size><![CDATA[13314398617]]></size>
              </item>
              <item>
                <title>Dune.Part.Two.2024.1080p.BluRay.x264</title>
                <link>magnet:?xt=urn:btih:abcdefabcdefabcdefabcdefabcdefabcdefabcd</link>
              </item>
            </channel></rss>"#,
        );
        assert_eq!(streams.len(), 2);
        assert_eq!(
            streams[0].info_hash,
            "0123456789abcdef0123456789abcdef01234567"
        );
        assert_eq!(streams[0].seeders, Some(42));
        assert_eq!(streams[0].size, Some(13_314_398_617));
        assert_eq!(streams[0].name, "Dune.Part.Two.2024.2160p.WEB-DL.HDR");
        assert_eq!(
            streams[1].info_hash,
            "abcdefabcdefabcdefabcdefabcdefabcdefabcd"
        );
    }

    #[test]
    fn an_invalid_item_does_not_drop_the_other_results() {
        let streams = parse(
            r#"<?xml version="1.0"?>
            <rss xmlns:torznab="http://torznab.com/schemas/2015/feed"><channel>
              <item>
                <title>Invalid.Hash</title>
                <torznab:attr name="infohash" value="not-a-hash" />
              </item>
              <item>
                <title>Valid.Release.1080p</title>
                <torznab:attr name="infohash" value="1111111111111111111111111111111111111111" />
              </item>
              <item>
                <description>no title and no hash</description>
              </item>
            </channel></rss>"#,
        );
        assert_eq!(streams.len(), 1);
        assert_eq!(streams[0].name, "Valid.Release.1080p");
    }

    #[test]
    fn truncated_xml_keeps_the_items_already_read() {
        let streams = parse(
            r#"<?xml version="1.0"?>
            <rss xmlns:torznab="http://torznab.com/schemas/2015/feed"><channel>
              <item>
                <title>Kept.Release.2160p</title>
                <torznab:attr name="infohash" value="2222222222222222222222222222222222222222" />
              </item>
              <item>
                <title>Broken</channel></rss>"#,
        );
        assert_eq!(streams.len(), 1);
        assert_eq!(streams[0].name, "Kept.Release.2160p");
    }

    #[tokio::test]
    async fn http_404_is_reported_as_an_unavailable_source() {
        let addr = serve_once(404, "");
        let endpoint = TorznabEndpoint {
            id: "dowflow".to_string(),
            name: "Indexer".to_string(),
            url: format!("http://{addr}/api"),
            headers: None,
            categories: vec![],
            timeout_ms: None,
        };
        let client = Client::new();
        let failure = scrape(
            &client,
            &[endpoint],
            &meta(),
            "movie",
            None,
            None,
            &KeywordFilterCache::default(),
        )
        .await
        .unwrap_err();
        assert_eq!(failure.kind, "http_error");
        assert_eq!(failure.http_status, Some(404));
        assert!(failure.message.contains("404"));
    }

    #[tokio::test]
    async fn http_500_is_reported_as_an_unavailable_source() {
        let addr = serve_once(500, "");
        let endpoint = TorznabEndpoint {
            id: "dowflow".to_string(),
            name: "Indexer".to_string(),
            url: format!("http://{addr}/api"),
            headers: None,
            categories: vec![],
            timeout_ms: None,
        };
        let client = Client::new();
        let failure = scrape(
            &client,
            &[endpoint],
            &meta(),
            "movie",
            None,
            None,
            &KeywordFilterCache::default(),
        )
        .await
        .unwrap_err();
        assert_eq!(failure.kind, "http_error");
        assert_eq!(failure.http_status, Some(500));
    }
}
