//! BEP-3 metainfo, BEP-9 metadata exchange, and file selection.
//!
//! This module is a deliberately smaller adaptation of MediaFusion's
//! `backend/src/demagnetize.rs` (commit f01aba8, MIT).  It keeps only what the
//! local DowFlow worker needs: bounded bencode, DHT peer discovery, BEP-10
//! extension negotiation, BEP-9 metadata pieces, and a deterministic video
//! file selector.  It never downloads torrent content, never writes a file,
//! and has no proxy/configuration dependency.

use std::collections::BTreeMap;
use std::net::SocketAddr;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use futures::StreamExt;
use serde::Serialize;
use sha1::{Digest, Sha1};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::TcpStream;

pub const MAX_METADATA_BYTES: usize = 16 * 1024 * 1024;
pub const MAX_FILES: usize = 5_000;
pub const MAX_PATH_CHARS: usize = 1_024;
pub const PIECE_SIZE: usize = 16 * 1024;
const MAX_PEERS: usize = 80;
const MAX_CONCURRENT_PEERS: usize = 8;
const MAX_CONTROL_MESSAGE_BYTES: usize = 64 * 1024;
const MAX_BENCODE_DEPTH: usize = 64;

#[derive(Debug, Clone, Serialize)]
pub struct FileEntry {
    pub file_index: i32,
    pub path: String,
    pub size: i64,
    pub is_video: bool,
}

#[derive(Debug, Clone, Serialize)]
pub struct SelectedFile {
    pub file_index: i32,
    pub path: String,
    pub size: i64,
    pub is_video: bool,
    pub reason: String,
}

#[derive(Debug, Clone, Serialize)]
pub struct Metadata {
    pub info_hash: String,
    pub name: String,
    pub total_size: i64,
    pub files: Vec<FileEntry>,
    pub selected: Option<SelectedFile>,
}

#[derive(Debug, Clone)]
pub struct MetadataError {
    pub kind: &'static str,
    pub message: String,
}

impl MetadataError {
    fn new(kind: &'static str, message: impl Into<String>) -> Self {
        Self {
            kind,
            message: message.into(),
        }
    }
}

impl std::fmt::Display for MetadataError {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        formatter.write_str(&self.message)
    }
}

impl std::error::Error for MetadataError {}

/// Resolve an infohash to its info dictionary.
///
/// `peers` is an explicit test/development path: when it is provided, no DHT
/// query is made.  A real caller leaves it `None`, and peer addresses are
/// discovered through the public Mainline DHT.  No tracker or web request is
/// made.
pub async fn resolve(
    info_hash: &str,
    timeout: Duration,
    peers: Option<Vec<SocketAddr>>,
    season: Option<i32>,
    episode: Option<i32>,
    filename: Option<&str>,
    file_index: Option<i32>,
) -> Result<Metadata, MetadataError> {
    let hash = parse_hash(info_hash)?;
    let budget = timeout.max(Duration::from_millis(200));
    let started = Instant::now();

    let peer_list = match peers {
        Some(list) => list.into_iter().take(MAX_PEERS).collect::<Vec<_>>(),
        None => find_peers(hash, budget / 2).await?,
    };
    if peer_list.is_empty() {
        return Err(MetadataError::new(
            "no_peers",
            "aucun pair trouvé pour cet infohash",
        ));
    }

    let remaining = budget
        .saturating_sub(started.elapsed())
        .max(Duration::from_millis(200));
    let raw = tokio::time::timeout(
        remaining,
        fetch_metadata_from_peers(peer_list, hash, budget),
    )
    .await
    .map_err(|_| MetadataError::new("timeout", "délai de récupération BEP-9 dépassé"))??;

    let actual: [u8; 20] = Sha1::digest(&raw).into();
    if actual != hash {
        return Err(MetadataError::new(
            "hash_mismatch",
            "le hash du dictionnaire info ne correspond pas à l'infohash",
        ));
    }

    let mut parsed = parse_info_dict(&raw, info_hash)?;
    parsed.selected = select_file(&parsed.files, season, episode, filename, file_index);
    Ok(parsed)
}

fn parse_hash(value: &str) -> Result<[u8; 20], MetadataError> {
    let value = value.trim();
    if value.len() != 40 || !value.bytes().all(|byte| byte.is_ascii_hexdigit()) {
        return Err(MetadataError::new(
            "invalid_info_hash",
            "infohash SHA-1 de 40 caractères hexadécimaux attendu",
        ));
    }
    let mut hash = [0u8; 20];
    for (index, chunk) in value.as_bytes().chunks_exact(2).enumerate() {
        let text = std::str::from_utf8(chunk)
            .map_err(|_| MetadataError::new("invalid_info_hash", "infohash invalide"))?;
        hash[index] = u8::from_str_radix(text, 16)
            .map_err(|_| MetadataError::new("invalid_info_hash", "infohash invalide"))?;
    }
    Ok(hash)
}

async fn find_peers(hash: [u8; 20], timeout: Duration) -> Result<Vec<SocketAddr>, MetadataError> {
    let dht = mainline::Dht::client().map_err(|error| {
        MetadataError::new(
            "dht_unavailable",
            format!("initialisation DHT impossible ({error})"),
        )
    })?;
    let id = mainline::Id::from(hash);
    let mut stream = dht.as_async().get_peers(id);
    let collect = async {
        let mut peers = Vec::new();
        while let Some(batch) = stream.next().await {
            for address in batch {
                peers.push(SocketAddr::V4(address));
                if peers.len() >= MAX_PEERS {
                    return peers;
                }
            }
        }
        peers
    };
    match tokio::time::timeout(timeout, collect).await {
        Ok(peers) => Ok(peers),
        Err(_) => Ok(Vec::new()),
    }
}

async fn fetch_metadata_from_peers(
    peers: Vec<SocketAddr>,
    hash: [u8; 20],
    budget: Duration,
) -> Result<Vec<u8>, MetadataError> {
    let peer_id = random_peer_id(hash);
    let per_peer = budget
        .min(Duration::from_secs(12))
        .max(Duration::from_millis(500));
    let mut tasks = futures::stream::iter(peers)
        .map(|address| async move {
            match tokio::time::timeout(per_peer, fetch_from_peer(address, hash, peer_id)).await {
                Ok(result) => result,
                Err(_) => Err(MetadataError::new(
                    "timeout",
                    format!("délai dépassé pour le pair {address}"),
                )),
            }
        })
        .buffer_unordered(MAX_CONCURRENT_PEERS);

    let mut last_error = None;
    while let Some(result) = tasks.next().await {
        match result {
            Ok(raw) => return Ok(raw),
            Err(error) => last_error = Some(error),
        }
    }
    Err(last_error.unwrap_or_else(|| {
        MetadataError::new("no_peers", "aucun pair n'a répondu avec des métadonnées")
    }))
}

async fn fetch_from_peer(
    address: SocketAddr,
    hash: [u8; 20],
    peer_id: [u8; 20],
) -> Result<Vec<u8>, MetadataError> {
    let mut stream = TcpStream::connect(address).await.map_err(|error| {
        MetadataError::new(
            "network_error",
            format!("connexion au pair {address} impossible ({error})"),
        )
    })?;
    stream
        .set_nodelay(true)
        .map_err(|error| MetadataError::new("network_error", error.to_string()))?;
    stream
        .write_all(&build_handshake(&hash, &peer_id))
        .await
        .map_err(|error| MetadataError::new("network_error", error.to_string()))?;

    let mut handshake = [0u8; 68];
    stream
        .read_exact(&mut handshake)
        .await
        .map_err(|error| MetadataError::new("network_error", error.to_string()))?;
    if handshake[0] != 19 || &handshake[1..20] != b"BitTorrent protocol" {
        return Err(MetadataError::new(
            "protocol",
            "handshake BitTorrent invalide",
        ));
    }
    if handshake[28..48] != hash {
        return Err(MetadataError::new(
            "hash_mismatch",
            "infohash différent dans le handshake du pair",
        ));
    }
    if handshake[25] & 0x10 == 0 {
        return Err(MetadataError::new(
            "unsupported",
            "le pair ne supporte pas BEP-10 (extension protocol)",
        ));
    }

    // Advertise our own ut_metadata extension id (1).
    send_ext_msg(&mut stream, 0, b"d1:md11:ut_metadatai1eee").await?;

    let (peer_ut_id, metadata_size) = {
        let mut found = None;
        for _ in 0..50 {
            let (message_id, payload) = read_message(&mut stream).await?;
            if message_id == 20
                && payload.first() == Some(&0)
                && let Some(info) = parse_ext_handshake(&payload[1..])
            {
                found = Some(info);
                break;
            }
        }
        found.ok_or_else(|| {
            MetadataError::new("protocol", "handshake d'extension ut_metadata absent")
        })?
    };

    if metadata_size == 0 {
        return Err(MetadataError::new(
            "metadata_invalid",
            "metadata_size nul annoncé par le pair",
        ));
    }
    if metadata_size > MAX_METADATA_BYTES {
        return Err(MetadataError::new(
            "metadata_too_large",
            format!("metadata_size {metadata_size} supérieur à la limite"),
        ));
    }

    let num_pieces = metadata_size.div_ceil(PIECE_SIZE);
    if num_pieces > MAX_METADATA_BYTES.div_ceil(PIECE_SIZE) {
        return Err(MetadataError::new(
            "metadata_too_large",
            "nombre de pièces BEP-9 hors limite",
        ));
    }

    for piece in 0..num_pieces {
        let request = format!("d8:msg_typei0e5:piecei{piece}ee");
        send_ext_msg(&mut stream, peer_ut_id, request.as_bytes()).await?;
    }

    let mut pieces: BTreeMap<usize, Vec<u8>> = BTreeMap::new();
    let message_limit = (num_pieces.saturating_mul(3)).saturating_add(30);
    for _ in 0..message_limit {
        let (message_id, payload) = read_message(&mut stream).await?;
        if message_id != 20 || payload.is_empty() {
            continue;
        }
        let response = parse_ut_metadata_response(&payload[1..])?;
        let Some(UtResponse::Data {
            piece,
            data_offset,
            total_size,
        }) = response
        else {
            if matches!(response, Some(UtResponse::Reject)) {
                return Err(MetadataError::new(
                    "protocol",
                    "le pair a rejeté la requête ut_metadata",
                ));
            }
            continue;
        };
        if piece >= num_pieces {
            return Err(MetadataError::new(
                "metadata_invalid",
                "numéro de pièce BEP-9 hors limites",
            ));
        }
        if let Some(total_size) = total_size
            && total_size != metadata_size
        {
            return Err(MetadataError::new(
                "metadata_invalid",
                "total_size BEP-9 incohérent avec metadata_size",
            ));
        }
        let expected = (metadata_size - piece * PIECE_SIZE).min(PIECE_SIZE);
        if data_offset > payload[1..].len()
            || payload[1..].len().saturating_sub(data_offset) != expected
        {
            return Err(MetadataError::new(
                "metadata_invalid",
                "taille de pièce BEP-9 incohérente",
            ));
        }
        pieces
            .entry(piece)
            .or_insert_with(|| payload[1 + data_offset..].to_vec());
        if pieces.len() == num_pieces {
            break;
        }
    }

    if pieces.len() != num_pieces {
        return Err(MetadataError::new(
            "metadata_incomplete",
            format!(
                "métadonnées incomplètes ({}/{num_pieces} pièces)",
                pieces.len()
            ),
        ));
    }

    let mut raw = Vec::with_capacity(metadata_size);
    for piece in 0..num_pieces {
        let data = pieces
            .get(&piece)
            .ok_or_else(|| MetadataError::new("metadata_incomplete", "pièce BEP-9 manquante"))?;
        raw.extend_from_slice(data);
    }
    if raw.len() != metadata_size {
        return Err(MetadataError::new(
            "metadata_invalid",
            "taille finale des métadonnées incorrecte",
        ));
    }
    Ok(raw)
}

fn random_peer_id(hash: [u8; 20]) -> [u8; 20] {
    let mut id = [0u8; 20];
    id[..8].copy_from_slice(b"-DF0001-");
    let mut hasher = Sha1::new();
    hasher.update(hash);
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|duration| duration.as_nanos())
        .unwrap_or_default();
    hasher.update(nanos.to_le_bytes());
    hasher.update(std::process::id().to_le_bytes());
    let digest = hasher.finalize();
    id[8..].copy_from_slice(&digest[..12]);
    id
}

fn build_handshake(hash: &[u8; 20], peer_id: &[u8; 20]) -> [u8; 68] {
    let mut buffer = [0u8; 68];
    buffer[0] = 19;
    buffer[1..20].copy_from_slice(b"BitTorrent protocol");
    buffer[25] = 0x10;
    buffer[28..48].copy_from_slice(hash);
    buffer[48..68].copy_from_slice(peer_id);
    buffer
}

async fn send_ext_msg(
    stream: &mut TcpStream,
    ext_id: u8,
    payload: &[u8],
) -> Result<(), MetadataError> {
    let length = 2usize
        .checked_add(payload.len())
        .filter(|length| *length <= u32::MAX as usize)
        .ok_or_else(|| MetadataError::new("metadata_too_large", "message BEP-10 trop grand"))?;
    let mut message = Vec::with_capacity(6 + payload.len());
    message.extend_from_slice(&(length as u32).to_be_bytes());
    message.push(20);
    message.push(ext_id);
    message.extend_from_slice(payload);
    stream
        .write_all(&message)
        .await
        .map_err(|error| MetadataError::new("network_error", error.to_string()))
}

async fn read_message(stream: &mut TcpStream) -> Result<(u8, Vec<u8>), MetadataError> {
    loop {
        let mut length_bytes = [0u8; 4];
        stream
            .read_exact(&mut length_bytes)
            .await
            .map_err(|error| MetadataError::new("network_error", error.to_string()))?;
        let length = u32::from_be_bytes(length_bytes) as usize;
        if length == 0 {
            continue;
        }
        if length > MAX_CONTROL_MESSAGE_BYTES {
            return Err(MetadataError::new(
                "protocol",
                format!("message pair trop grand ({length} octets)"),
            ));
        }
        let mut payload = vec![0u8; length];
        stream
            .read_exact(&mut payload)
            .await
            .map_err(|error| MetadataError::new("network_error", error.to_string()))?;
        let message_id = payload[0];
        return Ok((message_id, payload[1..].to_vec()));
    }
}

fn parse_ext_handshake(data: &[u8]) -> Option<(u8, usize)> {
    let value = decode_exact(data).ok()?;
    let dict = as_dict(&value)?;
    let metadata = dict_get(dict, "m")?;
    let mapping = as_dict(metadata)?;
    let ut_id = match dict_get(mapping, "ut_metadata")? {
        BValue::Int(value) if (1..=255).contains(value) => *value as u8,
        _ => return None,
    };
    let size = match dict_get(dict, "metadata_size")? {
        BValue::Int(value) if *value > 0 => *value as usize,
        _ => return None,
    };
    Some((ut_id, size))
}

enum UtResponse {
    Data {
        piece: usize,
        data_offset: usize,
        total_size: Option<usize>,
    },
    Reject,
}

fn parse_ut_metadata_response(data: &[u8]) -> Result<Option<UtResponse>, MetadataError> {
    let (value, end) = decode_prefix(data, 0, 0)?;
    let dict = as_dict(&value).ok_or_else(|| {
        MetadataError::new("metadata_invalid", "réponse ut_metadata non dictionnaire")
    })?;
    let message_type = match dict_get(dict, "msg_type") {
        Some(BValue::Int(value)) => *value,
        _ => {
            return Err(MetadataError::new(
                "metadata_invalid",
                "msg_type ut_metadata absent",
            ));
        }
    };
    match message_type {
        1 => {
            let piece = match dict_get(dict, "piece") {
                Some(BValue::Int(value)) if *value >= 0 => *value as usize,
                _ => {
                    return Err(MetadataError::new(
                        "metadata_invalid",
                        "numéro de pièce ut_metadata invalide",
                    ));
                }
            };
            let total_size = match dict_get(dict, "total_size") {
                Some(BValue::Int(value)) if *value >= 0 => Some(*value as usize),
                Some(_) => {
                    return Err(MetadataError::new(
                        "metadata_invalid",
                        "total_size ut_metadata invalide",
                    ));
                }
                None => None,
            };
            Ok(Some(UtResponse::Data {
                piece,
                data_offset: end,
                total_size,
            }))
        }
        2 => Ok(Some(UtResponse::Reject)),
        _ => Ok(None),
    }
}

// ── Minimal, bounded bencode decoder ─────────────────────────────────────────

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum BValue {
    Int(i64),
    Bytes(Vec<u8>),
    List(Vec<BValue>),
    Dict(BTreeMap<Vec<u8>, BValue>),
}

fn decode_exact(data: &[u8]) -> Result<BValue, MetadataError> {
    let (value, end) = decode_prefix(data, 0, 0)?;
    if end != data.len() {
        return Err(MetadataError::new(
            "metadata_invalid",
            "octets bencode après la valeur racine",
        ));
    }
    Ok(value)
}

fn decode_prefix(
    data: &[u8],
    position: usize,
    depth: usize,
) -> Result<(BValue, usize), MetadataError> {
    if depth > MAX_BENCODE_DEPTH || position >= data.len() {
        return Err(MetadataError::new(
            "metadata_invalid",
            "bencode invalide ou trop profond",
        ));
    }
    match data[position] {
        b'i' => {
            let end = data[position + 1..]
                .iter()
                .position(|byte| *byte == b'e')
                .map(|offset| position + 1 + offset)
                .ok_or_else(|| {
                    MetadataError::new("metadata_invalid", "entier bencode incomplet")
                })?;
            let raw = &data[position + 1..end];
            if raw.is_empty()
                || raw == b"-0"
                || (raw.len() > 1 && raw[0] == b'0')
                || (raw.len() > 1 && raw[0] == b'-' && raw[1] == b'0')
            {
                return Err(MetadataError::new(
                    "metadata_invalid",
                    "entier bencode invalide",
                ));
            }
            let text = std::str::from_utf8(raw)
                .map_err(|_| MetadataError::new("metadata_invalid", "entier bencode invalide"))?;
            let value = text
                .parse::<i64>()
                .map_err(|_| MetadataError::new("metadata_invalid", "entier bencode invalide"))?;
            Ok((BValue::Int(value), end + 1))
        }
        b'l' => {
            let mut cursor = position + 1;
            let mut values = Vec::new();
            loop {
                if cursor >= data.len() {
                    return Err(MetadataError::new(
                        "metadata_invalid",
                        "liste bencode incomplète",
                    ));
                }
                if data[cursor] == b'e' {
                    return Ok((BValue::List(values), cursor + 1));
                }
                let (value, next) = decode_prefix(data, cursor, depth + 1)?;
                values.push(value);
                cursor = next;
            }
        }
        b'd' => {
            let mut cursor = position + 1;
            let mut values = BTreeMap::new();
            loop {
                if cursor >= data.len() {
                    return Err(MetadataError::new(
                        "metadata_invalid",
                        "dictionnaire bencode incomplet",
                    ));
                }
                if data[cursor] == b'e' {
                    return Ok((BValue::Dict(values), cursor + 1));
                }
                let (key, next) = decode_prefix(data, cursor, depth + 1)?;
                let BValue::Bytes(key) = key else {
                    return Err(MetadataError::new(
                        "metadata_invalid",
                        "clé bencode non textuelle",
                    ));
                };
                if values.contains_key(&key) {
                    return Err(MetadataError::new(
                        "metadata_invalid",
                        "clé bencode dupliquée",
                    ));
                }
                let (value, next) = decode_prefix(data, next, depth + 1)?;
                values.insert(key, value);
                cursor = next;
            }
        }
        b'0'..=b'9' => {
            let colon = data[position..]
                .iter()
                .position(|byte| *byte == b':')
                .map(|offset| position + offset)
                .ok_or_else(|| MetadataError::new("metadata_invalid", "chaîne bencode invalide"))?;
            let length_bytes = &data[position..colon];
            if length_bytes.is_empty()
                || (length_bytes.len() > 1 && length_bytes[0] == b'0')
                || !length_bytes.iter().all(|byte| byte.is_ascii_digit())
            {
                return Err(MetadataError::new(
                    "metadata_invalid",
                    "longueur bencode invalide",
                ));
            }
            let length = std::str::from_utf8(length_bytes)
                .ok()
                .and_then(|text| text.parse::<usize>().ok())
                .ok_or_else(|| {
                    MetadataError::new("metadata_invalid", "longueur bencode invalide")
                })?;
            let start = colon + 1;
            let end = start
                .checked_add(length)
                .filter(|end| *end <= data.len())
                .ok_or_else(|| MetadataError::new("metadata_invalid", "chaîne bencode tronquée"))?;
            Ok((BValue::Bytes(data[start..end].to_vec()), end))
        }
        _ => Err(MetadataError::new(
            "metadata_invalid",
            "type bencode inconnu",
        )),
    }
}

fn as_dict(value: &BValue) -> Option<&BTreeMap<Vec<u8>, BValue>> {
    if let BValue::Dict(dict) = value {
        Some(dict)
    } else {
        None
    }
}

fn dict_get<'a>(dict: &'a BTreeMap<Vec<u8>, BValue>, key: &str) -> Option<&'a BValue> {
    dict.get(key.as_bytes())
}

fn get_text(dict: &BTreeMap<Vec<u8>, BValue>, key: &str) -> Option<String> {
    match dict_get(dict, key) {
        Some(BValue::Bytes(value)) => Some(String::from_utf8_lossy(value).into_owned()),
        _ => None,
    }
}

fn get_int(dict: &BTreeMap<Vec<u8>, BValue>, key: &str) -> Option<i64> {
    match dict_get(dict, key) {
        Some(BValue::Int(value)) => Some(*value),
        _ => None,
    }
}

fn parse_info_dict(raw: &[u8], info_hash: &str) -> Result<Metadata, MetadataError> {
    let value = decode_exact(raw)?;
    let dict = as_dict(&value).ok_or_else(|| {
        MetadataError::new("metadata_invalid", "dictionnaire info bencode absent")
    })?;
    let name = get_text(dict, "name")
        .map(|value| value.trim().chars().take(500).collect::<String>())
        .filter(|value| !value.is_empty())
        .unwrap_or_else(|| info_hash.to_string());

    let mut files = Vec::new();
    let mut total_size = 0i64;
    if let Some(value) = dict_get(dict, "files") {
        let list = match value {
            BValue::List(list) => list,
            _ => {
                return Err(MetadataError::new(
                    "metadata_invalid",
                    "champ files torrent invalide",
                ));
            }
        };
        if list.len() > MAX_FILES {
            return Err(MetadataError::new(
                "metadata_too_many_files",
                format!("torrent avec plus de {MAX_FILES} fichiers"),
            ));
        }
        for (index, entry) in list.iter().enumerate() {
            let file = match entry {
                BValue::Dict(file) => file,
                _ => continue,
            };
            let Some(size) = get_int(file, "length") else {
                continue;
            };
            if size < 0 {
                continue;
            }
            let Some(path) = extract_file_path(file) else {
                continue;
            };
            if path.is_empty() {
                continue;
            }
            let total = total_size.checked_add(size).ok_or_else(|| {
                MetadataError::new("metadata_invalid", "taille totale du torrent invalide")
            })?;
            total_size = total;
            let is_video = is_video_path(&path);
            files.push(FileEntry {
                file_index: index as i32,
                path,
                size,
                is_video,
            });
        }
    } else {
        let size = get_int(dict, "length").ok_or_else(|| {
            MetadataError::new("metadata_invalid", "taille du fichier torrent absente")
        })?;
        if size < 0 {
            return Err(MetadataError::new(
                "metadata_invalid",
                "taille du fichier torrent invalide",
            ));
        }
        files.push(FileEntry {
            file_index: 0,
            path: name.clone(),
            size,
            is_video: is_video_path(&name),
        });
        total_size = size;
    }

    if files.is_empty() {
        return Err(MetadataError::new(
            "metadata_invalid",
            "le dictionnaire info ne contient aucun fichier valide",
        ));
    }

    Ok(Metadata {
        info_hash: info_hash.to_ascii_lowercase(),
        name,
        total_size,
        files,
        selected: None,
    })
}

fn extract_file_path(file: &BTreeMap<Vec<u8>, BValue>) -> Option<String> {
    let parts = match dict_get(file, "path") {
        Some(BValue::List(parts)) => parts,
        Some(BValue::Bytes(part)) => {
            let path = String::from_utf8_lossy(part).replace('\\', "/");
            return Some(path.chars().take(MAX_PATH_CHARS).collect());
        }
        _ => return None,
    };
    let mut values = Vec::with_capacity(parts.len());
    for part in parts {
        let BValue::Bytes(part) = part else {
            continue;
        };
        let value = String::from_utf8_lossy(part).replace('\\', "/");
        if !value.is_empty() {
            values.push(value);
        }
    }
    let path = values.join("/");
    if path.is_empty() {
        None
    } else {
        Some(path.chars().take(MAX_PATH_CHARS).collect())
    }
}

pub fn is_video_path(path: &str) -> bool {
    let lower = path.to_ascii_lowercase();
    [
        ".mkv", ".mp4", ".m4v", ".avi", ".mov", ".wmv", ".webm", ".ts", ".m2ts", ".mpg", ".mpeg",
    ]
    .iter()
    .any(|extension| lower.ends_with(extension))
}

fn basename(path: &str) -> &str {
    path.rsplit(['/', '\\']).next().unwrap_or(path)
}

pub fn select_file(
    files: &[FileEntry],
    season: Option<i32>,
    episode: Option<i32>,
    filename: Option<&str>,
    requested_index: Option<i32>,
) -> Option<SelectedFile> {
    let videos: Vec<&FileEntry> = files.iter().filter(|file| file.is_video).collect();
    if videos.is_empty() {
        return None;
    }

    let selected = |file: &FileEntry, reason: &str| SelectedFile {
        file_index: file.file_index,
        path: file.path.clone(),
        size: file.size,
        is_video: file.is_video,
        reason: reason.to_string(),
    };

    if let Some(index) = requested_index {
        if let Some(file) = videos.iter().find(|file| file.file_index == index) {
            return Some(selected(file, "requested"));
        }
    }

    if let Some(wanted) = filename.map(str::trim).filter(|value| !value.is_empty()) {
        if let Some(file) = videos
            .iter()
            .find(|file| basename(&file.path).eq_ignore_ascii_case(wanted))
        {
            return Some(selected(file, "filename"));
        }
    }

    if let (Some(season), Some(episode)) = (season, episode) {
        for file in &videos {
            let parsed = crate::parser::parse_title(basename(&file.path));
            if parsed.seasons.first() == Some(&season) && parsed.episodes.first() == Some(&episode)
            {
                return Some(selected(file, "season_episode"));
            }
        }
    }

    videos
        .iter()
        .max_by_key(|file| file.size)
        .map(|file| selected(file, "largest_video"))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn file(index: i32, path: &str, size: i64) -> FileEntry {
        FileEntry {
            file_index: index,
            path: path.to_string(),
            size,
            is_video: is_video_path(path),
        }
    }

    #[test]
    fn bencode_rejects_trailing_duplicate_and_malformed_values() {
        assert!(decode_exact(b"i42e").is_ok());
        assert!(decode_exact(b"i42eX").is_err());
        assert!(decode_exact(b"d1:ai1e1:ai2ee").is_err());
        assert!(decode_exact(b"i01e").is_err());
        assert!(decode_exact(b"3:abc").is_ok());
        assert!(decode_exact(b"4:abc").is_err());
        assert!(decode_exact(b"l").is_err());
        assert!(decode_exact(b"d1:ae").is_err());
    }

    #[test]
    fn parses_single_file_info_with_name_and_size() {
        let raw = b"d6:lengthi1048576e4:name8:test.mkve";
        let parsed = parse_info_dict(raw, "0123456789abcdef0123456789abcdef01234567")
            .expect("info dictionary");
        assert_eq!(parsed.name, "test.mkv");
        assert_eq!(parsed.total_size, 1_048_576);
        assert_eq!(parsed.files.len(), 1);
        assert_eq!(parsed.files[0].file_index, 0);
        assert_eq!(parsed.files[0].path, "test.mkv");
        assert!(parsed.files[0].is_video);
    }

    #[test]
    fn parses_multi_file_info_with_original_indexes() {
        let raw = b"d5:filesld6:lengthi100e4:pathl5:video7:foo.mkvee\
d6:lengthi50e4:pathl4:subs7:foo.srteee4:name3:fooe";
        let parsed = parse_info_dict(raw, "0123456789abcdef0123456789abcdef01234567")
            .expect("info dictionary");
        assert_eq!(parsed.name, "foo");
        assert_eq!(parsed.total_size, 150);
        assert_eq!(parsed.files.len(), 2);
        assert_eq!(parsed.files[0].file_index, 0);
        assert_eq!(parsed.files[0].path, "video/foo.mkv");
        assert_eq!(parsed.files[1].file_index, 1);
        assert!(!parsed.files[1].is_video);
    }

    #[test]
    fn rejects_invalid_file_list_and_oversized_collection() {
        assert!(parse_info_dict(b"d5:filesi1e4:name1:xee", "0".repeat(40).as_str()).is_err());
        assert!(parse_info_dict(b"d5:filesle4:name1:xe", "0".repeat(40).as_str()).is_err());
        assert!(
            parse_info_dict(b"d4:name5:x.mkve", "0".repeat(40).as_str()).is_err(),
            "un torrent mono-fichier sans length doit être rejeté"
        );
    }

    #[test]
    fn selects_explicit_filename_episode_and_largest_video() {
        let files = vec![
            file(0, "Pack/Show.S01E01.mkv", 100),
            file(1, "Pack/Show.S01E02.mkv", 200),
            file(2, "Pack/notes.nfo", 10_000),
            file(3, "Pack/Show.S01E02.srt", 5),
        ];
        assert_eq!(
            select_file(&files, Some(1), Some(2), None, None)
                .expect("episode")
                .file_index,
            1
        );
        assert_eq!(
            select_file(&files, None, None, Some("Show.S01E01.mkv"), None)
                .expect("filename")
                .file_index,
            0
        );
        assert_eq!(
            select_file(&files, None, None, None, Some(1))
                .expect("requested")
                .reason,
            "requested"
        );
        assert_eq!(
            select_file(&files, None, None, None, Some(99))
                .expect("fallback")
                .file_index,
            1
        );
        assert!(select_file(&[file(0, "readme.txt", 10)], None, None, None, None).is_none());
    }

    #[test]
    fn handshake_sets_extension_bit_and_hashes_peer_fields() {
        let hash = [0xabu8; 20];
        let peer = [0x01u8; 20];
        let handshake = build_handshake(&hash, &peer);
        assert_eq!(handshake.len(), 68);
        assert_eq!(handshake[0], 19);
        assert_eq!(&handshake[1..20], b"BitTorrent protocol");
        assert_eq!(handshake[25], 0x10);
        assert_eq!(&handshake[28..48], &hash);
        assert_eq!(&handshake[48..68], &peer);
    }

    #[test]
    fn parses_bep10_and_bep9_messages() {
        assert_eq!(
            parse_ext_handshake(b"d13:metadata_sizei32768e1:md11:ut_metadatai2eee"),
            Some((2, 32768))
        );
        let payload = b"d8:msg_typei1e5:piecei0e10:total_sizei512eeRAW";
        let parsed = parse_ut_metadata_response(payload)
            .expect("message")
            .expect("data");
        match parsed {
            UtResponse::Data {
                piece,
                data_offset,
                total_size,
            } => {
                assert_eq!(piece, 0);
                assert_eq!(data_offset, payload.len() - 3);
                assert_eq!(total_size, Some(512));
            }
            UtResponse::Reject => panic!("expected data"),
        }
    }
}
