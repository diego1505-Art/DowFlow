//! Database-free subset of MediaFusion's `KeywordFilterCache`.
//!
//! The matching algorithm is copied from `backend/src/state.rs` at commit
//! f01aba8; only the SQLx/Fred-backed fields and methods are omitted.

#[derive(Debug, Default, Clone)]
pub struct KeywordFilterCache {
    pub stream_keywords: Vec<String>,
    pub whitelist: Vec<String>,
}

impl KeywordFilterCache {
    pub fn matches_blocked_keyword(&self, text: &str) -> bool {
        !Self::matched_in_list(&self.stream_keywords, &self.whitelist, text).is_empty()
    }

    pub fn is_stream_text_blocked(&self, name: &str, filename: Option<&str>) -> bool {
        if self.matches_blocked_keyword(name) {
            return true;
        }
        filename.is_some_and(|value| self.matches_blocked_keyword(value))
    }

    fn matched_in_list(keywords: &[String], whitelist: &[String], text: &str) -> Vec<String> {
        if text.is_empty() || keywords.is_empty() {
            return Vec::new();
        }
        let lower = text.to_lowercase();
        if whitelist
            .iter()
            .any(|phrase| lower.contains(phrase.as_str()))
        {
            return Vec::new();
        }
        let mut matched: Vec<String> = keywords
            .iter()
            .filter(|kw| lower.contains(kw.as_str()))
            .cloned()
            .collect();
        matched.sort();
        matched.dedup();
        matched
    }
}
