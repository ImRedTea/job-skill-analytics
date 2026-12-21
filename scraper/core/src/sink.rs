use async_trait::async_trait;

use crate::types::RawVacancy;

/// Single write path for sources into storage. Implementations own
/// dedup/upsert semantics and buffering + retry; a `Source` just calls
/// `store` and never thinks about persistence failures itself.
#[async_trait]
pub trait Sink: Send + Sync {
    /// Errors here mean both the primary store and the local fallback buffer
    /// are unavailable (e.g. disk full) — callers should treat this as fatal.
    async fn store(&self, vacancy: RawVacancy) -> anyhow::Result<()>;
}

/// A write failure, labeled by whether retrying it could ever succeed.
/// Network/availability failures are `Transient`; data/schema problems are
/// `Permanent` since no amount of retrying fixes them.
#[derive(Debug, thiserror::Error)]
pub enum ClassifiedError {
    #[error(transparent)]
    Transient(anyhow::Error),
    #[error(transparent)]
    Permanent(anyhow::Error),
}

/// Implemented by storage backends that know how to tell their own transient
/// failures from permanent ones (e.g. by inspecting a driver-specific error
/// type). `BufferedSink` wraps a `ClassifyingStore` to add buffering + retry
/// without needing to understand any backend's error types itself.
#[async_trait]
pub trait ClassifyingStore: Send + Sync {
    async fn store(&self, vacancy: RawVacancy) -> Result<(), ClassifiedError>;
}
