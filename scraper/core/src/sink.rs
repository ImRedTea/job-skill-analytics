use async_trait::async_trait;

use crate::types::RawVacancy;

/// Single write path for sources into storage. Implementations own
/// dedup/upsert semantics and (from Stage 1) buffering + retry; a `Source`
/// just calls `store` and never thinks about persistence failures itself.
#[async_trait]
pub trait Sink: Send + Sync {
    /// Errors here mean both the primary store and the local fallback buffer
    /// are unavailable (e.g. disk full) — callers should treat this as fatal.
    async fn store(&self, vacancy: RawVacancy) -> anyhow::Result<()>;
}
