use std::io::{BufRead, BufReader, Write};
use std::io::Read;
use std::net::{TcpListener, TcpStream};
use std::process::{Child, ChildStdin, ChildStdout, Command, Stdio};
use std::thread;
use std::time::{Duration, Instant};

use serde_json::{Value, json};
use sha1::{Digest, Sha1};

struct Worker {
    child: Child,
    stdin: ChildStdin,
    stdout: BufReader<ChildStdout>,
}

impl Worker {
    fn start() -> Self {
        let mut child = Command::new(env!("CARGO_BIN_EXE_mediafusion-worker"))
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn()
            .expect("worker must start");
        let stdin = child.stdin.take().expect("stdin");
        let stdout = BufReader::new(child.stdout.take().expect("stdout"));
        Self {
            child,
            stdin,
            stdout,
        }
    }

    fn raw(&mut self, line: &str) -> Value {
        writeln!(self.stdin, "{line}").expect("write request");
        self.stdin.flush().expect("flush request");
        let mut response = String::new();
        self.stdout.read_line(&mut response).expect("read response");
        serde_json::from_str(&response).expect("stdout must stay valid JSON")
    }

    fn request(&mut self, request: Value) -> Value {
        self.raw(&request.to_string())
    }

    fn shutdown(mut self) {
        let response = self.request(json!({"id": "bye", "op": "shutdown"}));
        assert_eq!(response["ok"], true);
        let status = self.child.wait().expect("wait for worker");
        assert!(status.success());
    }
}

#[test]
fn handles_multiple_requests_and_three_fixture_scrapers() {
    let mut worker = Worker::start();

    let ping = worker.request(json!({"id": 1, "op": "ping"}));
    assert_eq!(ping["ok"], true);

    let torrentio = worker.request(json!({
        "id": 2,
        "op": "fixture",
        "source": "torrentio",
        "payload": include_str!("../fixtures/torrentio.json")
    }));
    assert_eq!(torrentio["ok"], true);
    assert_eq!(torrentio["streams"].as_array().unwrap().len(), 2);

    let zilean = worker.request(json!({
        "id": 3,
        "op": "fixture",
        "source": "zilean",
        "media_type": "movie",
        "info_hash": "abcdefabcdefabcdefabcdefabcdefabcdefabcd",
        "payload": include_str!("../fixtures/zilean.json")
    }));
    assert_eq!(zilean["ok"], true);
    assert_eq!(zilean["streams"].as_array().unwrap().len(), 1);

    let torznab = worker.request(json!({
        "id": 4,
        "op": "fixture",
        "source": "torznab",
        "payload": include_str!("../fixtures/torznab.xml")
    }));
    assert_eq!(torznab["ok"], true);
    assert_eq!(torznab["streams"].as_array().unwrap().len(), 3);
    assert_eq!(torznab["streams"][0]["seeders"], 321);
    assert_eq!(torznab["streams"][0]["resolution"], "2160p");

    worker.shutdown();
}

#[test]
fn zilean_hash_without_title_is_rejected_explicitly() {
    let mut worker = Worker::start();
    let response = worker.request(json!({
        "id": "hash",
        "op": "search",
        "source": "zilean_hash",
        "base_url": "http://127.0.0.1:9",
        "info_hash": "0123456789abcdef0123456789abcdef01234567"
    }));
    assert_eq!(response["ok"], false);
    assert_eq!(response["error"]["code"], "unsupported_hash_lookup");
    worker.shutdown();
}

#[test]
fn malformed_json_still_returns_structured_error() {
    let mut worker = Worker::start();
    let response = worker.raw("{not json");
    assert_eq!(response["ok"], false);
    assert_eq!(response["error"]["code"], "invalid_json");
    worker.shutdown();
}

#[test]
fn unreachable_live_request_respects_timeout() {
    let mut worker = Worker::start();
    let response = worker.request(json!({
        "id": "timeout",
        "op": "search",
        "source": "torrentio",
        "base_url": "http://192.0.2.1",
        "imdb_id": "tt15239678",
        "title": "Dune: Part Two",
        "timeout_ms": 50
    }));
    assert_eq!(response["ok"], false);
    assert_eq!(response["error"]["code"], "timeout");
    worker.shutdown();
}

#[test]
fn worker_crash_is_observable_and_restart_works() {
    let mut worker = Worker::start();
    assert_eq!(worker.request(json!({"id": 1, "op": "ping"}))["ok"], true);
    worker.child.kill().expect("kill worker");
    worker.child.wait().expect("wait killed worker");

    let mut response = String::new();
    let count = worker
        .stdout
        .read_line(&mut response)
        .expect("read after crash");
    assert_eq!(count, 0, "host sees EOF after worker crash");

    let mut restarted = Worker::start();
    assert_eq!(
        restarted.request(json!({"id": 2, "op": "ping"}))["ok"],
        true
    );
    restarted.shutdown();
}

#[test]
fn unavailable_binary_is_a_spawn_error() {
    let result = Command::new("mediafusion-worker-does-not-exist")
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn();
    assert!(result.is_err(), "host must handle worker spawn failure");
}

fn bencode(value: &Value) -> Vec<u8> {
    match value {
        Value::String(text) => {
            let bytes = text.as_bytes();
            let mut encoded = format!("{}:", bytes.len()).into_bytes();
            encoded.extend_from_slice(bytes);
            encoded
        }
        Value::Number(number) => format!("i{}e", number).into_bytes(),
        Value::Array(items) => {
            let mut encoded = vec![b'l'];
            for item in items {
                encoded.extend_from_slice(&bencode(item));
            }
            encoded.push(b'e');
            encoded
        }
        Value::Object(values) => {
            let mut keys: Vec<&String> = values.keys().collect();
            keys.sort();
            let mut encoded = vec![b'd'];
            for key in keys {
                encoded.extend_from_slice(&bencode(&Value::String(key.clone())));
                encoded.extend_from_slice(&bencode(&values[key]));
            }
            encoded.push(b'e');
            encoded
        }
        _ => panic!("unsupported bencode test value"),
    }
}

fn read_exact(stream: &mut TcpStream, size: usize) -> Vec<u8> {
    let mut data = vec![0u8; size];
    stream.read_exact(&mut data).expect("peer read");
    data
}

fn read_message(stream: &mut TcpStream) -> Vec<u8> {
    let length = u32::from_be_bytes(
        read_exact(stream, 4)
            .try_into()
            .expect("length bytes"),
    ) as usize;
    read_exact(stream, length)
}

fn write_message(stream: &mut TcpStream, payload: &[u8]) {
    stream
        .write_all(&(payload.len() as u32).to_be_bytes())
        .expect("peer length");
    stream.write_all(payload).expect("peer payload");
}

/// A real loopback peer speaking the BEP-10 handshake and BEP-9 wire format.
/// This is a fixture, not a public torrent or a real swarm.
fn fake_bep9_peer(info: &[u8], hash: [u8; 20]) -> (String, thread::JoinHandle<()>) {
    let listener = TcpListener::bind("127.0.0.1:0").expect("fake peer bind");
    let address = listener.local_addr().expect("fake peer address").to_string();
    let info = info.to_vec();
    let handle = thread::spawn(move || {
        listener
            .set_nonblocking(true)
            .expect("nonblocking listener");
        let deadline = Instant::now() + Duration::from_secs(8);
        let (mut stream, _) = loop {
            match listener.accept() {
                Ok(value) => break value,
                Err(error) if error.kind() == std::io::ErrorKind::WouldBlock => {
                    if Instant::now() >= deadline {
                        return;
                    }
                    thread::sleep(Duration::from_millis(5));
                }
                Err(_) => return,
            }
        };
        stream
            .set_nonblocking(false)
            .expect("peer blocking socket");
        stream
            .set_read_timeout(Some(Duration::from_secs(5)))
            .expect("peer read timeout");
        let client_handshake = read_exact(&mut stream, 68);
        assert_eq!(&client_handshake[28..48], &hash[..]);

        let mut handshake = [0u8; 68];
        handshake[0] = 19;
        handshake[1..20].copy_from_slice(b"BitTorrent protocol");
        handshake[25] = 0x10;
        handshake[28..48].copy_from_slice(&hash);
        handshake[48..68].copy_from_slice(&[0x42u8; 20]);
        stream.write_all(&handshake).expect("peer handshake");

        // Client extension handshake, then announce ut_metadata id 1.
        let client_ext = read_message(&mut stream);
        assert_eq!(client_ext.first(), Some(&20));
        let extension = bencode(&json!({
            "m": {"ut_metadata": 1},
            "metadata_size": info.len(),
        }));
        let mut ext_payload = vec![20u8, 0u8];
        ext_payload.extend_from_slice(&extension);
        write_message(&mut stream, &ext_payload);

        let pieces = info.len().div_ceil(16 * 1024);
        for _ in 0..pieces {
            let request = read_message(&mut stream);
            assert_eq!(request.first(), Some(&20));
        }
        for piece in 0..pieces {
            let start = piece * 16 * 1024;
            let end = (start + 16 * 1024).min(info.len());
            let chunk = &info[start..end];
            let header = bencode(&json!({
                "msg_type": 1,
                "piece": piece,
                "total_size": info.len(),
            }));
            let mut payload = vec![20u8, 1u8];
            payload.extend_from_slice(&header);
            payload.extend_from_slice(chunk);
            write_message(&mut stream, &payload);
        }
    });
    (address, handle)
}

#[test]
fn metadata_op_fetches_real_bep9_fixture_and_selects_episode() {
    let files = vec![
        json!({"length": 100, "path": ["Show.S01E01.mkv"]}),
        json!({"length": 200, "path": ["Show.S01E02.mkv"]}),
        json!({"length": 50, "path": ["notes.txt"]}),
    ];
    let info = bencode(&json!({
        "files": files,
        "name": "Show Season 1",
        "piece length": 16_384,
        "pieces": "01234567890123456789",
    }));
    let hash: [u8; 20] = Sha1::digest(&info).into();
    let hash_hex = hash.iter().map(|byte| format!("{byte:02x}")).collect::<String>();
    let (peer, handle) = fake_bep9_peer(&info, hash);

    let mut worker = Worker::start();
    let response = worker.request(json!({
        "id": "metadata",
        "op": "metadata",
        "info_hash": hash_hex,
        "peers": [peer],
        "season": 1,
        "episode": 2,
        "timeout_ms": 5_000,
    }));
    handle.join().expect("fake peer thread");
    assert_eq!(response["ok"], true, "worker response: {response}");
    assert_eq!(response["metadata"]["info_hash"], hash_hex);
    assert_eq!(response["metadata"]["files"].as_array().unwrap().len(), 3);
    assert_eq!(response["metadata"]["files"][1]["file_index"], 1);
    assert_eq!(response["metadata"]["files"][1]["size"], 200);
    assert_eq!(response["metadata"]["selected"]["file_index"], 1);
    assert_eq!(response["metadata"]["selected"]["reason"], "season_episode");
    worker.shutdown();
}

#[test]
fn metadata_op_rejects_bad_hash_and_unreachable_peer() {
    let mut worker = Worker::start();
    let bad = worker.request(json!({
        "id": "bad-hash",
        "op": "metadata",
        "info_hash": "not-a-hash",
    }));
    assert_eq!(bad["ok"], false);
    assert_eq!(bad["error"]["code"], "invalid_info_hash");

    let timeout = worker.request(json!({
        "id": "closed-peer",
        "op": "metadata",
        "info_hash": "0123456789abcdef0123456789abcdef01234567",
        "peers": ["127.0.0.1:9"],
        "timeout_ms": 500,
    }));
    assert_eq!(timeout["ok"], false);
    assert!(
        ["network_error", "timeout", "no_peers"].contains(&timeout["error"]["code"].as_str().unwrap()),
        "unexpected error: {timeout}"
    );
    worker.shutdown();
}
