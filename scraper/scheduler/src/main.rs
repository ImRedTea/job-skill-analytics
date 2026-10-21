mod logging;
mod settings;

use std::sync::Arc;

use anyhow::Context;
use scraper_core::Sink;
use settings::Settings;
use source_habr::{HabrSource, HabrSourceConfig};
use source_hh::{HhSource, HhSourceConfig};
use source_trudvsem::{TrudvsemSource, TrudvsemSourceConfig};
use storage::{BufferedSink, MongoSink, MongoStore};
use tracing::{error, info, info_span, Instrument};
use uuid::Uuid;

#[tokio::main]
async fn main() -> anyhow::Result<()> {
    let settings = Settings::load()?;
    let _log_guard = logging::init(&settings.log)?;

    let run_id = Uuid::new_v4();
    let span = info_span!("run", run_id = %run_id);

    async {
        info!("starting up");

        let store = MongoStore::connect(&settings.mongo).await?;
        store.ping().await?;
        info!(database = %settings.mongo.database, "connected to MongoDB");

        let sink = Arc::new(BufferedSink::new(
            MongoSink::new(store, "vacancies"),
            settings.buffer.pending_path(),
            settings.buffer.dead_letter_path(),
        ));
        let _retry_loop = Arc::clone(&sink).spawn_retry_loop();

        if let Some(source_settings) = settings.sources.get("trudvsem") {
            let config = TrudvsemSourceConfig {
                text: source_settings.params.get("text").cloned(),
                request_timeout: source_settings
                    .params
                    .get("timeout_secs")
                    .map(|s| {
                        s.parse::<u32>()
                            .map(|n| std::time::Duration::from_secs(n.into()))
                    })
                    .transpose()?
                    .unwrap_or_else(|| TrudvsemSourceConfig::default().request_timeout),
                region: source_settings.params.get("region").cloned(),
                limit: source_settings
                    .params
                    .get("limit")
                    .map(|v| v.parse())
                    .transpose()?
                    .unwrap_or(100),
                rate_limit_per_sec: source_settings.rate_limit_per_sec,
            };
            let source = TrudvsemSource::new(config)?;
            match run_source_to_completion(source, sink.as_ref()).await {
                Ok(stored) => info!(source = "trudvsem", stored, "Работа России fetch complete"),
                Err(err) => error!(source = "trudvsem", error = ?err, "Работа России fetch failed"),
            }
        }

        if let Some(hh_settings) = settings.sources.get("hh") {
            let config = HhSourceConfig {
                text: hh_settings.params.get("text").cloned(),
                area: hh_settings.params.get("area").cloned(),
                professional_role: hh_settings.params.get("professional_role").cloned(),
                rate_limit_per_sec: hh_settings.rate_limit_per_sec,
                ..HhSourceConfig::default()
            };
            match HhSource::new(config) {
                Ok(source) => match run_source_to_completion(source, sink.as_ref()).await {
                    Ok(stored) => info!(stored, "hh.ru fetch complete"),
                    Err(err) => error!(error = ?err, "hh.ru fetch failed"),
                },
                Err(err) => error!(error = ?err, "failed to build hh.ru source"),
            }
        }

        if let Some(source_settings) = settings.sources.get("habr") {
            let result = async {
                let config = HabrSourceConfig {
                    text: source_settings.params.get("text").cloned(),
                    max_pages: source_settings
                        .params
                        .get("max_pages")
                        .map(|value| value.parse())
                        .transpose()
                        .context("habr max_pages must be a positive integer")?,
                    rate_limit_per_sec: source_settings.rate_limit_per_sec,
                };
                let source = HabrSource::new(config)?;
                run_source_to_completion(source, sink.as_ref()).await
            }
            .await;
            match result {
                Ok(stored) => info!(source = "habr", stored, "Habr Career fetch complete"),
                Err(err) => error!(source = "habr", error = ?err, "Habr Career fetch failed"),
            }
        }

        wait_for_shutdown().await;
        info!("shutdown signal received, exiting");

        Ok::<_, anyhow::Error>(())
    }
    .instrument(span)
    .await
}

/// Runs a `Source` until it reports no more pages, storing everything via
/// `sink`. A one-shot driver for now; Stage 5's cron scheduler will call this
/// per source on its own schedule instead of only once at startup.
async fn run_source_to_completion(
    mut source: impl scraper_core::Source,
    sink: &impl Sink,
) -> anyhow::Result<usize> {
    let mut total = 0usize;
    loop {
        let batch = source.fetch_next().await?;
        if batch.is_empty() {
            break;
        }
        for vacancy in batch {
            sink.store(vacancy).await?;
            total += 1;
        }
    }
    Ok(total)
}

async fn wait_for_shutdown() {
    #[cfg(unix)]
    {
        use tokio::signal::unix::{signal, SignalKind};

        let mut sigterm =
            signal(SignalKind::terminate()).expect("failed to install SIGTERM handler");

        tokio::select! {
            _ = tokio::signal::ctrl_c() => {}
            _ = sigterm.recv() => {}
        }
    }

    #[cfg(not(unix))]
    {
        let _ = tokio::signal::ctrl_c().await;
    }
}
