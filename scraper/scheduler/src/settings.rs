use std::collections::HashMap;
use std::path::PathBuf;

use serde::Deserialize;
use storage::MongoConfig;

#[derive(Debug, Deserialize)]
pub struct Settings {
    pub mongo: MongoConfig,
    pub log: LogSettings,
    #[serde(default)]
    pub sources: HashMap<String, SourceSettings>,
}

#[derive(Debug, Deserialize)]
pub struct LogSettings {
    pub dir: PathBuf,
    #[serde(default = "default_log_level")]
    pub level: String,
}

fn default_log_level() -> String {
    "info".to_string()
}

#[derive(Debug, Deserialize)]
pub struct SourceSettings {
    pub schedule_cron: String,
    pub rate_limit_per_sec: f64,
}

impl Settings {
    pub fn load() -> anyhow::Result<Self> {
        let settings = config::Config::builder()
            .add_source(config::File::with_name("config/config"))
            .add_source(config::File::with_name("config/config.local").required(false))
            .add_source(config::Environment::with_prefix("SCRAPER").separator("__"))
            .build()?;

        Ok(settings.try_deserialize()?)
    }
}
