use std::time::Duration;

use anyhow::Context;
use scraper_core::Source;
use source_habr::{HabrSource, HabrSourceConfig};
use source_hh::{HhSource, HhSourceConfig};
use source_trudvsem::{TrudvsemSource, TrudvsemSourceConfig};

use crate::settings::SourceSettings;

/// Each run starts with a fresh pagination cursor and deduplication state.
pub fn build(name: &str, settings: &SourceSettings) -> anyhow::Result<Box<dyn Source>> {
    let params = &settings.params;
    let rate_limit_per_sec = settings.rate_limit_per_sec;
    let text = params.get("text").cloned();
    match name {
        "trudvsem" => {
            let defaults = TrudvsemSourceConfig::default();
            Ok(Box::new(TrudvsemSource::new(TrudvsemSourceConfig {
                text,
                request_timeout: params
                    .get("timeout_secs")
                    .map(|v| v.parse::<u32>())
                    .transpose()
                    .context("invalid timeout_secs")?
                    .map(|s| Duration::from_secs(s.into()))
                    .unwrap_or(defaults.request_timeout),
                region: params.get("region").cloned(),
                limit: params
                    .get("limit")
                    .map(|v| v.parse())
                    .transpose()
                    .context("invalid limit")?
                    .unwrap_or(defaults.limit),
                rate_limit_per_sec,
            })?))
        }
        "habr" => {
            let config = HabrSourceConfig {
                text,
                rate_limit_per_sec,
                max_pages: params
                    .get("max_pages")
                    .map(|v| v.parse())
                    .transpose()
                    .context("invalid max_pages")?,
            };
            let source = match params.get("mode").map(String::as_str).unwrap_or("html") {
                "html" => HabrSource::new(config)?,
                "rss" => HabrSource::new_rss(config)?,
                mode => anyhow::bail!("unknown habr mode {mode}, expected html or rss"),
            };
            Ok(Box::new(source))
        }
        "hh" => Ok(Box::new(HhSource::new(HhSourceConfig {
            text,
            area: params.get("area").cloned(),
            professional_role: params.get("professional_role").cloned(),
            rate_limit_per_sec,
            ..Default::default()
        })?)),
        _ => anyhow::bail!("unknown source {name}"),
    }
}
