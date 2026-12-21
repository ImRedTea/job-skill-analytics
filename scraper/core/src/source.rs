use async_trait::async_trait;

use crate::types::{RawVacancy, SourceError};

/// Common contract every site-specific scraper implements.
/// Sources know nothing about storage or retry; they only produce `RawVacancy` items.
#[async_trait]
pub trait Source: Send + Sync {
    /// Short, stable identifier used in logs, metrics, and `RawVacancy::source`.
    fn name(&self) -> &'static str;

    /// Fetch one batch of vacancies (e.g. one page). Returning `Ok(vec![])` signals
    /// there is nothing left to fetch for the current run.
    async fn fetch_next(&mut self) -> Result<Vec<RawVacancy>, SourceError>;
}
