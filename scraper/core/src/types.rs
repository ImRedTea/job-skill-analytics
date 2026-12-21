use chrono::{DateTime, Utc};
use serde::{Deserialize, Serialize};

/// A vacancy as fetched from a source, before any normalization.
/// The `payload` carries the source's native JSON/HTML-derived shape as-is;
/// normalization into a common schema is a later layer (not part of Stage 0/1).
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RawVacancy {
    pub source: String,
    pub external_id: String,
    pub fetched_at: DateTime<Utc>,
    pub payload: serde_json::Value,
}

#[derive(Debug, thiserror::Error)]
pub enum SourceError {
    #[error("transient error fetching from source: {0}")]
    Transient(#[source] anyhow::Error),

    #[error("permanent error fetching from source: {0}")]
    Permanent(#[source] anyhow::Error),
}
