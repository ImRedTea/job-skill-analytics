mod page;
mod rss;

#[derive(Clone, Copy, PartialEq)]
enum Mode {
    Html,
    Rss,
}

use std::collections::HashSet;
use std::time::{Duration, SystemTime};

use anyhow::{anyhow, ensure};
use async_trait::async_trait;
use chrono::Utc;
use reqwest::{StatusCode, Url};
use scraper_core::{RawVacancy, Source, SourceError};
use tokio::time::Instant;

const HABR_BASE_URL: &str = "https://career.habr.com";
const MAX_RETRIES: u32 = 3;

#[derive(Debug, Clone)]
pub struct HabrSourceConfig {
    pub text: Option<String>,
    pub max_pages: Option<u32>,
    pub rate_limit_per_sec: f64,
}

impl Default for HabrSourceConfig {
    fn default() -> Self {
        Self {
            text: None,
            max_pages: None,
            rate_limit_per_sec: 1.0,
        }
    }
}

pub struct HabrSource {
    mode: Mode,
    client: reqwest::Client,
    base_url: Url,
    config: HabrSourceConfig,
    next_page: Option<u32>,
    seen_ids: HashSet<u64>,
    last_request: Option<Instant>,
}

impl HabrSource {
    pub fn new(config: HabrSourceConfig) -> anyhow::Result<Self> {
        Self::with_base_url(config, HABR_BASE_URL)
    }

    /// Points the source at a local HTTP server in tests.
    pub fn with_base_url(config: HabrSourceConfig, base_url: &str) -> anyhow::Result<Self> {
        ensure!(
            config.max_pages != Some(0),
            "habr max_pages must be positive"
        );
        ensure!(
            config.rate_limit_per_sec.is_finite() && config.rate_limit_per_sec >= 0.001,
            "habr rate_limit_per_sec must be finite and at least 0.001"
        );
        let base_url = Url::parse(base_url)?;
        ensure!(
            matches!(base_url.scheme(), "http" | "https") && base_url.has_host(),
            "habr base URL must be an HTTP(S) URL"
        );
        let client = reqwest::Client::builder()
            .user_agent("job-skill-analytics-scraper/0.1")
            .redirect(reqwest::redirect::Policy::none())
            .timeout(Duration::from_secs(30))
            .build()?;
        Ok(Self {
            mode: Mode::Html,
            client,
            base_url,
            config,
            next_page: Some(1),
            seen_ids: HashSet::new(),
            last_request: None,
        })
    }

    async fn fetch_text(&mut self, url: &Url) -> Result<Option<String>, SourceError> {
        let interval = Duration::from_secs_f64(1.0 / self.config.rate_limit_per_sec);
        for attempt in 0..=MAX_RETRIES {
            if let Some(last) = self.last_request {
                tokio::time::sleep_until(last + interval).await;
            }
            self.last_request = Some(Instant::now());

            let request = self.client.get(url.clone());
            let request = match self.mode {
                Mode::Html => request,
                Mode::Rss => request.timeout(Duration::from_secs(60)),
            };
            let started = Instant::now();
            let response = request.send().await;
            tracing::info!(
                source = self.name(),
                path = url.path(),
                attempt = attempt + 1,
                response_ms = started.elapsed().as_millis() as u64,
                http_status = response.as_ref().ok().map(|r| r.status().as_u16()),
                "Habr response headers"
            );
            let (error, retry_after) = match response {
                Ok(response) => {
                    let status = response.status();
                    match status {
                        StatusCode::NOT_FOUND | StatusCode::GONE => return Ok(None),
                        status if status.is_success() => match response.text().await {
                            Ok(html) => return Ok(Some(html)),
                            Err(err) => (err.into(), None),
                        },
                        status
                            if matches!(
                                status,
                                StatusCode::TOO_MANY_REQUESTS | StatusCode::REQUEST_TIMEOUT
                            ) || status.is_server_error() =>
                        {
                            (
                                anyhow!("habr {} returned HTTP {status}", url.path()),
                                response
                                    .headers()
                                    .get(reqwest::header::RETRY_AFTER)
                                    .and_then(|value| value.to_str().ok())
                                    .and_then(retry_after_delay),
                            )
                        }
                        _ => {
                            return Err(SourceError::Permanent(anyhow!(
                                "habr {} returned HTTP {status}",
                                url.path()
                            )));
                        }
                    }
                }
                Err(err) => (err.into(), None),
            };

            if attempt == MAX_RETRIES {
                return Err(SourceError::Transient(error));
            }
            let delay = retry_after.unwrap_or_else(|| Duration::from_secs(1 << attempt));
            tracing::warn!(source = self.name(), path = url.path(), delay_secs = delay.as_secs(), error = %error, "retrying page");
            tokio::time::sleep(delay).await;
        }
        unreachable!()
    }
}

fn retry_after_delay(value: &str) -> Option<Duration> {
    let value = value.trim();
    if let Ok(seconds) = value.parse() {
        return Some(Duration::from_secs(seconds));
    }
    let date = httpdate::parse_http_date(value).ok()?;
    Some(date.duration_since(SystemTime::now()).unwrap_or_default())
}

#[async_trait]
impl Source for HabrSource {
    fn name(&self) -> &'static str {
        match self.mode {
            Mode::Html => "habr",
            Mode::Rss => "habr_rss",
        }
    }

    async fn fetch_next(&mut self) -> Result<Vec<RawVacancy>, SourceError> {
        if self.mode == Mode::Rss {
            return self.fetch_rss().await;
        }
        while let Some(number) = self.next_page {
            let mut list_url = self
                .base_url
                .join("/vacancies")
                .map_err(|err| SourceError::Permanent(err.into()))?;
            list_url
                .query_pairs_mut()
                .append_pair("page", &number.to_string());
            if let Some(text) = &self.config.text {
                list_url.query_pairs_mut().append_pair("q", text);
            }
            let html = self.fetch_text(&list_url).await?.ok_or_else(|| {
                SourceError::Permanent(anyhow!("habr vacancy list page {number} was not found"))
            })?;
            let list = page::parse_listing(&html, number).map_err(SourceError::Permanent)?;

            let mut batch = Vec::new();
            let mut page_ids = HashSet::new();
            for item in list.list {
                if self.seen_ids.contains(&item.id) || !page_ids.insert(item.id) {
                    continue;
                }
                // Use the canonical public URL, never the listing's external apply link.
                let detail_url = self
                    .base_url
                    .join(&format!("/vacancies/{}", item.id))
                    .map_err(|err| SourceError::Permanent(err.into()))?;
                let Some(html) = self.fetch_text(&detail_url).await? else {
                    continue;
                };
                let Some(payload) =
                    page::parse_vacancy(&html, item.id).map_err(SourceError::Permanent)?
                else {
                    continue;
                };
                batch.push(RawVacancy {
                    source: self.name().into(),
                    external_id: item.id.to_string(),
                    fetched_at: Utc::now(),
                    payload,
                });
            }

            // Advance only after the whole page is ready. Some pages may only
            // contain repeated or removed vacancies; they don't signal EOF.
            self.seen_ids.extend(page_ids);
            self.next_page = (number < list.meta.total_pages
                && self.config.max_pages.is_none_or(|max| number < max))
            .then(|| number + 1);
            if !batch.is_empty() {
                return Ok(batch);
            }
        }
        Ok(Vec::new())
    }
}
