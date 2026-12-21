use std::collections::HashMap;
use std::path::PathBuf;

use serde::Deserialize;
use storage::MongoConfig;

#[derive(Debug, Deserialize)]
pub struct Settings {
    pub mongo: MongoConfig,
    pub log: LogSettings,
    pub buffer: BufferSettings,
    #[serde(default)]
    pub sources: HashMap<String, SourceSettings>,
}

#[derive(Debug, Deserialize)]
pub struct BufferSettings {
    pub dir: PathBuf,
}

impl BufferSettings {
    pub fn pending_path(&self) -> PathBuf {
        self.dir.join("pending.jsonl")
    }

    pub fn dead_letter_path(&self) -> PathBuf {
        self.dir.join("dead-letter.jsonl")
    }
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
    /// Source-specific query knobs (e.g. hh's `text`/`area`/`professional_role`);
    /// kept generic here since each source needs different ones.
    #[serde(default)]
    pub params: HashMap<String, String>,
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
