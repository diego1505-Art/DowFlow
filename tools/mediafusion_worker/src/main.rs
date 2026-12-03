//! JSON-lines worker for three MediaFusion scrapers.
//!
//! The process has no network listener: input and output are stdin/stdout,
//! and diagnostics go to stderr. It is intentionally standalone from DowFlow's
//! Python server and UnifiedSearch.

mod db;
mod metadata;
mod models;
mod parser;
mod protocol;
mod ptt;
mod scrapers;
mod state;
mod util;

#[tokio::main]
async fn main() {
    tracing_subscriber::fmt()
        .with_ansi(false)
        .with_writer(std::io::stderr)
        .with_env_filter(
            tracing_subscriber::EnvFilter::try_from_default_env()
                .unwrap_or_else(|_| "mediafusion_worker=debug".into()),
        )
        .init();

    let code = protocol::run().await;
    std::process::exit(code);
}
