//! Minimal endpoint configuration copied from MediaFusion's user data model.

use std::collections::HashMap;

use serde::{Deserialize, Serialize};

#[derive(Debug, Default, Deserialize, Serialize, Clone)]
pub struct TorznabEndpoint {
    pub id: String,
    pub name: String,
    pub url: String,
    pub headers: Option<HashMap<String, String>>,
    pub categories: Vec<i64>,
    pub timeout_ms: Option<u64>,
}
