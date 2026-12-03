use std::io::{BufRead, BufReader, Write};
use std::process::{Child, ChildStdin, ChildStdout, Command, Stdio};

use serde_json::{Value, json};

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
