use std::time::{Duration, Instant};

use async_trait::async_trait;
use chrono::Utc;
use scraper_core::{RawVacancy, Source, SourceError};
use tracing::warn;

use crate::config::HhSourceConfig;

pub const HH_API_BASE_URL: &str = "https://api.hh.ru/vacancies";
const USER_AGENT: &str = "job-skill-analytics-scraper/0.1";
const DEFAULT_RETRY_AFTER: Duration = Duration::from_secs(10);
const MAX_RATE_LIMIT_RETRIES: u32 = 5;

pub struct HhSource {
    client: reqwest::Client,
    base_url: String,
    config: HhSourceConfig,
    next_page: u32,
    total_pages: Option<u32>,
    last_request_at: Option<Instant>,
}

impl HhSource {
    pub fn new(config: HhSourceConfig) -> anyhow::Result<Self> {
        Self::with_base_url(config, HH_API_BASE_URL)
    }

    /// Lets tests point this at a local mock server instead of api.hh.ru.
    pub fn with_base_url(
        config: HhSourceConfig,
        base_url: impl Into<String>,
    ) -> anyhow::Result<Self> {
        let client = reqwest::Client::builder()
            .user_agent(USER_AGENT)
            .timeout(Duration::from_secs(30))
            .build()?;

        Ok(Self {
            client,
            base_url: base_url.into(),
            config,
            next_page: 0,
            total_pages: None,
            last_request_at: None,
        })
    }

    async fn throttle(&mut self) {
        let interval = self.config.min_request_interval();
        if interval.is_zero() {
            return;
        }
        if let Some(last) = self.last_request_at {
            let elapsed = last.elapsed();
            if elapsed < interval {
                tokio::time::sleep(interval - elapsed).await;
            }
        }
        self.last_request_at = Some(Instant::now());
    }

    fn build_request(&self) -> reqwest::RequestBuilder {
        let mut query = vec![
            ("page".to_string(), self.next_page.to_string()),
            ("per_page".to_string(), self.config.per_page.to_string()),
        ];
        if let Some(text) = &self.config.text {
            query.push(("text".to_string(), text.clone()));
        }
        if let Some(area) = &self.config.area {
            query.push(("area".to_string(), area.clone()));
        }
        if let Some(role) = &self.config.professional_role {
            query.push(("professional_role".to_string(), role.clone()));
        }

        self.client.get(&self.base_url).query(&query)
    }
}

#[derive(serde::Deserialize)]
struct HhSearchResponse {
    items: Vec<serde_json::Value>,
    pages: u32,
}

#[async_trait]
impl Source for HhSource {
    fn name(&self) -> &'static str {
        "hh"
    }

    async fn fetch_next(&mut self) -> Result<Vec<RawVacancy>, SourceError> {
        if let Some(total) = self.total_pages {
            if self.next_page >= total {
                return Ok(vec![]);
            }
        }

        for attempt in 0..=MAX_RATE_LIMIT_RETRIES {
            self.throttle().await;

            let response = self
                .build_request()
                .send()
                .await
                .map_err(|e| SourceError::Transient(e.into()))?;

            if response.status() == reqwest::StatusCode::TOO_MANY_REQUESTS {
                let retry_after = response
                    .headers()
                    .get(reqwest::header::RETRY_AFTER)
                    .and_then(|v| v.to_str().ok())
                    .and_then(|v| v.parse::<u64>().ok())
                    .map(Duration::from_secs)
                    .unwrap_or(DEFAULT_RETRY_AFTER);

                warn!(
                    attempt,
                    delay_secs = retry_after.as_secs(),
                    "hh.ru rate-limited us, backing off"
                );
                tokio::time::sleep(retry_after).await;
                continue;
            }

            if response.status().is_server_error() {
                return Err(SourceError::Transient(anyhow::anyhow!(
                    "hh.ru returned {}",
                    response.status()
                )));
            }

            if !response.status().is_success() {
                let status = response.status();
                let body = response.text().await.unwrap_or_default();
                return Err(SourceError::Permanent(anyhow::anyhow!(
                    "hh.ru returned {status}: {body}"
                )));
            }

            let body: HhSearchResponse = response
                .json()
                .await
                .map_err(|e| SourceError::Permanent(e.into()))?;

            self.total_pages = Some(body.pages);

            let vacancies = body
                .items
                .into_iter()
                .filter_map(|item| {
                    let external_id = item.get("id")?.as_str()?.to_string();
                    Some(RawVacancy {
                        source: "hh".to_string(),
                        external_id,
                        fetched_at: Utc::now(),
                        payload: item,
                    })
                })
                .collect();

            self.next_page += 1;
            return Ok(vacancies);
        }

        Err(SourceError::Transient(anyhow::anyhow!(
            "hh.ru kept rate-limiting us after {MAX_RATE_LIMIT_RETRIES} retries"
        )))
    }
}
