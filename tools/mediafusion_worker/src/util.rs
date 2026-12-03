//! HTTP error classification copied from MediaFusion.

pub mod http {
    pub fn transport_error_kind(error: &reqwest::Error) -> &'static str {
        if error.is_timeout() {
            "timeout"
        } else if error.is_connect() {
            "connect"
        } else if error.is_request() {
            "request"
        } else if error.is_body() {
            "body"
        } else if error.is_decode() {
            "decode"
        } else if error.is_redirect() {
            "redirect"
        } else if error.is_builder() {
            "builder"
        } else if error.is_upgrade() {
            "upgrade"
        } else if error.is_status() {
            "status"
        } else {
            "other"
        }
    }
}
