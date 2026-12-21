use std::{collections::HashSet, time::Duration};

use async_trait::async_trait;
use chrono::Utc;
use scraper_core::{RawVacancy, Source, SourceError};
use serde_json::Value;
use tokio::time::Instant;

pub const TRUDVSEM_API_BASE_URL: &str = "https://opendata.trudvsem.ru/api/v1/vacancies";
const MAX_RETRIES: u32 = 3;

#[derive(Debug, Clone)]
pub struct TrudvsemSourceConfig {
    pub text: Option<String>,
    pub region: Option<String>,
    pub request_timeout: Duration,
    pub limit: u32,
    pub rate_limit_per_sec: f64,
}

impl Default for TrudvsemSourceConfig {
    fn default() -> Self {
        Self {
            text: None,
            region: None,
            request_timeout: Duration::from_secs(90),
            limit: 100,
            rate_limit_per_sec: 1.0,
        }
    }
}

pub struct TrudvsemSource {
    client: reqwest::Client,
    url: String,
    config: TrudvsemSourceConfig,
    page: u64,
    done: bool,
    seen_ids: HashSet<String>,
    last_request: Option<Instant>,
}

impl TrudvsemSource {
    pub fn new(config: TrudvsemSourceConfig) -> anyhow::Result<Self> {
        Self::with_base_url(config, TRUDVSEM_API_BASE_URL)
    }

    pub fn with_base_url(
        config: TrudvsemSourceConfig,
        base_url: impl Into<String>,
    ) -> anyhow::Result<Self> {
        anyhow::ensure!(
            (1..=100).contains(&config.limit),
            "trudvsem limit must be in 1..=100"
        );
        anyhow::ensure!(
            config.rate_limit_per_sec.is_finite() && config.rate_limit_per_sec >= 0.001,
            "trudvsem rate_limit_per_sec must be finite and at least 0.001"
        );
        anyhow::ensure!(
            !config.request_timeout.is_zero(),
            "trudvsem request_timeout must be positive"
        );
        let mut url = reqwest::Url::parse(&base_url.into())?;
        if let Some(region) = &config.region {
            anyhow::ensure!(
                !region.is_empty() && region.bytes().all(|b| b.is_ascii_digit()),
                "trudvsem region must be numeric"
            );
            url.path_segments_mut()
                .map_err(|_| anyhow::anyhow!("invalid base URL"))?
                .pop_if_empty()
                .push("region")
                .push(region);
        }
        Ok(Self {
            client: reqwest::Client::builder()
                .user_agent("job-skill-analytics-scraper/0.1")
                .timeout(config.request_timeout)
                .build()?,
            url: url.into(),
            config,
            page: 0,
            done: false,
            seen_ids: HashSet::new(),
            last_request: None,
        })
    }

    async fn fetch_page(&mut self) -> Result<Value, SourceError> {
        for attempt in 0..=MAX_RETRIES {
            if let Some(last) = self.last_request {
                tokio::time::sleep_until(
                    last + Duration::from_secs_f64(1.0 / self.config.rate_limit_per_sec),
                )
                .await;
            }
            let started = Instant::now();
            self.last_request = Some(started);
            let mut request = self.client.get(&self.url).query(&[
                ("offset", self.page.to_string()),
                ("limit", self.config.limit.to_string()),
            ]);
            if let Some(text) = &self.config.text {
                request = request.query(&[("text", text)]);
            }
            let mut http_status = None;
            let result = async {
                let response = request
                    .send()
                    .await
                    .map_err(|e| (SourceError::Transient(e.into()), None))?;
                let status = response.status();
                http_status = Some(status.as_u16());
                let delay = response
                    .headers()
                    .get(reqwest::header::RETRY_AFTER)
                    .and_then(|v| v.to_str().ok())
                    .and_then(|v| v.parse::<u64>().ok())
                    .map(Duration::from_secs);
                if status == reqwest::StatusCode::TOO_MANY_REQUESTS || status.is_server_error() {
                    return Err((
                        SourceError::Transient(anyhow::anyhow!("trudvsem returned HTTP {status}")),
                        delay,
                    ));
                }
                if !status.is_success() {
                    return Err((
                        SourceError::Permanent(anyhow::anyhow!("trudvsem returned HTTP {status}")),
                        None,
                    ));
                }
                let bytes = response
                    .bytes()
                    .await
                    .map_err(|e| (SourceError::Transient(e.into()), None))?;
                let body: Value = serde_json::from_slice(&bytes)
                    .map_err(|e| (SourceError::Permanent(e.into()), None))?;
                let code = number(&body["status"]).ok_or_else(|| {
                    (
                        SourceError::Permanent(anyhow::anyhow!(
                            "missing or invalid trudvsem status"
                        )),
                        None,
                    )
                })?;
                if code != 200 {
                    let error = anyhow::anyhow!("trudvsem API status {code}");
                    return Err((
                        if code == 429 || (500..600).contains(&code) {
                            SourceError::Transient(error)
                        } else {
                            SourceError::Permanent(error)
                        },
                        delay,
                    ));
                }
                Ok(body)
            }
            .await;
            tracing::info!(
                source = "trudvsem",
                page = self.page,
                attempt = attempt + 1,
                elapsed_ms = started.elapsed().as_millis() as u64,
                http_status,
                success = result.is_ok(),
                "vacancy request completed"
            );
            match result {
                Ok(body) => return Ok(body),
                Err((SourceError::Transient(error), delay)) if attempt < MAX_RETRIES => {
                    let delay = delay.unwrap_or_else(|| Duration::from_secs(1 << attempt));
                    tracing::warn!(source = "trudvsem", page = self.page, attempt = attempt + 1, delay_secs = delay.as_secs(), error = %error, "retrying vacancy page");
                    tokio::time::sleep(delay).await;
                }
                Err((error, _)) => return Err(error),
            }
        }
        unreachable!()
    }
}

fn number(value: &Value) -> Option<u64> {
    value.as_u64().or_else(|| value.as_str()?.parse().ok())
}

#[async_trait]
impl Source for TrudvsemSource {
    fn name(&self) -> &'static str {
        "trudvsem"
    }

    async fn fetch_next(&mut self) -> Result<Vec<RawVacancy>, SourceError> {
        while !self.done {
            let body = self.fetch_page().await?;
            let invalid =
                || SourceError::Permanent(anyhow::anyhow!("invalid trudvsem vacancy response"));
            let total = number(&body["meta"]["total"]).ok_or_else(invalid)?;
            let items = body["results"]["vacancies"]
                .as_array()
                .ok_or_else(invalid)?;
            let mut vacancies = items
                .iter()
                .map(|item| {
                    let payload = item
                        .get("vacancy")
                        .filter(|v| v.is_object())
                        .ok_or_else(invalid)?;
                    let external_id = payload["id"]
                        .as_str()
                        .filter(|id| !id.is_empty())
                        .ok_or_else(invalid)?
                        .to_owned();
                    Ok(RawVacancy {
                        source: self.name().into(),
                        external_id,
                        fetched_at: Utc::now(),
                        payload: payload.clone(),
                    })
                })
                .collect::<Result<Vec<_>, SourceError>>()?;
            // offset is a zero-based PAGE number, not a count of records.
            self.page += 1;
            self.done = items.is_empty() || self.page * u64::from(self.config.limit) >= total;
            // Validate the entire page before committing any IDs. An empty batch
            // signals EOF to the scheduler, so skip pages containing only repeats.
            vacancies.retain(|v| self.seen_ids.insert(v.external_id.clone()));
            if vacancies.len() < items.len() {
                tracing::warn!(
                    source = "trudvsem",
                    page = self.page - 1,
                    duplicates = items.len() - vacancies.len(),
                    "skipped repeated vacancy IDs"
                );
            }
            if !vacancies.is_empty() {
                return Ok(vacancies);
            }
        }
        Ok(Vec::new())
    }
}
