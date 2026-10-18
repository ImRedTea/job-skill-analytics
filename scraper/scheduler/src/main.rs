mod logging;
mod settings;

use std::sync::Arc;

use settings::Settings;
use storage::{BufferedSink, MongoSink, MongoStore};
use tracing::{info, info_span, Instrument};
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

        wait_for_shutdown().await;
        info!("shutdown signal received, exiting");

        Ok::<_, anyhow::Error>(())
    }
    .instrument(span)
    .await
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
