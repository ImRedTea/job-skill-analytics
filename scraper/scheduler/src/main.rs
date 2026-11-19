mod logging;
mod queries;
mod settings;
mod sources;

use std::{sync::Arc, time::Duration};

use anyhow::Context;
use scraper_core::{Sink, Source};
use settings::Settings;
use storage::{BufferedSink, MongoSink, MongoStore};
use tokio::{
    sync::{watch, Semaphore},
    task::JoinSet,
    time::{interval, Instant, MissedTickBehavior},
};
use tokio_cron_scheduler::{Job, JobScheduler};
use tracing::{error, info, info_span, warn, Instrument};
use uuid::Uuid;

const COLLECTION: &str = "vacancies";

#[derive(Debug, Clone, Copy, PartialEq)]
enum Mode {
    Scheduled,
    Once,
    Check,
}

impl Mode {
    fn parse(args: &[String]) -> anyhow::Result<Self> {
        match args {
            [] => Ok(Self::Scheduled),
            [arg] if arg == "--once" => Ok(Self::Once),
            [arg] if arg == "--check" => Ok(Self::Check),
            _ => anyhow::bail!("usage: scheduler [--once | --check]"),
        }
    }
}

type Factory = dyn Fn() -> anyhow::Result<Box<dyn Source>> + Send + Sync;

struct Task {
    name: String,
    factory: Box<Factory>,
    slot: Semaphore,
}

impl Task {
    async fn run(&self, sink: &dyn Sink, mut stop: watch::Receiver<bool>) -> anyhow::Result<()> {
        let Ok(_guard) = self.slot.try_acquire() else {
            warn!(source = %self.name, "previous run still active, skipping tick");
            return Ok(());
        };
        if *stop.borrow() {
            return Ok(());
        }

        async {
            let started = Instant::now();
            let mut processed = 0usize;
            info!("collection started");
            let result: anyhow::Result<()> = async {
                let mut source = (self.factory)()?;
                loop {
                    // Cancel network waits on shutdown, but finish storing a fetched batch.
                    let batch = tokio::select! {
                        biased;
                        _ = stop.changed() => break,
                        result = source.fetch_next() => result?,
                    };
                    if batch.is_empty() {
                        break;
                    }
                    for vacancy in batch {
                        sink.store(vacancy).await?;
                        processed += 1;
                    }
                }
                Ok(())
            }
            .await;
            let elapsed_ms = started.elapsed().as_millis() as u64;
            match &result {
                Ok(()) => info!(
                    processed,
                    elapsed_ms,
                    stopping = *stop.borrow(),
                    "collection finished"
                ),
                Err(err) => error!(processed, elapsed_ms, error = ?err, "collection failed"),
            }
            result
        }
        .instrument(info_span!("run", source = %self.name, run_id = %Uuid::new_v4()))
        .await
    }

    fn job(
        self: &Arc<Self>,
        cron: &str,
        sink: Arc<dyn Sink>,
        stop: watch::Receiver<bool>,
    ) -> anyhow::Result<Job> {
        let task = self.clone();
        let mut job = Job::new_async(cron, move |_, _| {
            let (task, sink, stop) = (task.clone(), sink.clone(), stop.clone());
            Box::pin(async move {
                let _ = task.run(sink.as_ref(), stop).await;
            })
        })
        .with_context(|| format!("invalid schedule_cron for {}: {cron}", self.name))?;
        anyhow::ensure!(
            job.job_data()?.next_tick > 0,
            "schedule for {} has no future runs",
            self.name
        );
        Ok(job)
    }
}

#[tokio::main]
async fn main() -> anyhow::Result<()> {
    let args: Vec<_> = std::env::args().skip(1).collect();
    let mode = Mode::parse(&args)?;
    let settings = Settings::load()?;
    let _log_guard = logging::init(&settings.log)?;
    anyhow::ensure!(!settings.sources.is_empty(), "no sources configured");
    let store = MongoStore::connect(&settings.mongo).await?;
    let sink = Arc::new(BufferedSink::new(
        MongoSink::new(store.clone(), COLLECTION),
        settings.buffer.pending_path(),
        settings.buffer.dead_letter_path(),
    ));
    let (shutdown, stop) = watch::channel(false);
    let mut tasks = Vec::new();
    let mut jobs = Vec::new();
    for (name, config) in settings.sources {
        sources::build(&name, &config).with_context(|| format!("invalid source {name}"))?;
        let cron = config.schedule_cron.clone();
        let task = Arc::new(Task {
            name: name.clone(),
            factory: Box::new(move || sources::build(&name, &config)),
            slot: Semaphore::new(1),
        });
        if mode != Mode::Once {
            jobs.push(task.job(&cron, sink.clone(), stop.clone())?);
            info!(source = %task.name, %cron, timezone = "UTC", "configured schedule");
        }
        tasks.push(task);
    }
    if mode == Mode::Check {
        info!(sources = tasks.len(), "configuration is valid");
        return Ok(());
    }
    store.ping().await?;
    info!(database = %settings.mongo.database, "connected to MongoDB");
    if let Err(err) = store.ensure_key_index(COLLECTION).await {
        warn!(error = ?err, "continuing without a unique vacancy index");
    }
    let mut retry_stop = stop.clone();
    let worker = sink.clone();
    let retry = tokio::spawn(async move { worker.retry_until(retry_stop.changed()).await });
    let result = if mode == Mode::Once {
        run_once(tasks, sink, &shutdown, stop).await
    } else {
        run_scheduled(tasks, jobs, &shutdown).await
    };
    shutdown.send_replace(true);
    retry.await?;
    info!("scheduler stopped");
    result
}

async fn run_once(
    tasks: Vec<Arc<Task>>,
    sink: Arc<dyn Sink>,
    shutdown: &watch::Sender<bool>,
    stop: watch::Receiver<bool>,
) -> anyhow::Result<()> {
    let mut runs = JoinSet::new();
    for task in tasks {
        let (sink, stop) = (sink.clone(), stop.clone());
        runs.spawn(async move { task.run(sink.as_ref(), stop).await });
    }
    let mut failed = false;
    let signal = wait_for_shutdown();
    tokio::pin!(signal);
    while !runs.is_empty() {
        tokio::select! {
            _ = &mut signal, if !*stop.borrow() => { shutdown.send_replace(true); failed = true; }
            result = runs.join_next() => {
                if !matches!(result, Some(Ok(Ok(())))) { failed = true; }
            }
        }
    }
    anyhow::ensure!(
        !failed,
        "one or more collections failed or were interrupted"
    );
    Ok(())
}

async fn run_scheduled(
    tasks: Vec<Arc<Task>>,
    jobs: Vec<Job>,
    shutdown: &watch::Sender<bool>,
) -> anyhow::Result<()> {
    let mut scheduler = JobScheduler::new().await?;
    for job in jobs {
        scheduler.add(job).await?;
    }
    scheduler.start().await?;
    let mut heartbeat = interval(Duration::from_secs(60));
    heartbeat.set_missed_tick_behavior(MissedTickBehavior::Skip);
    let signal = wait_for_shutdown();
    tokio::pin!(signal);
    loop {
        tokio::select! {
            _ = &mut signal => break,
            _ = heartbeat.tick() => {
                let running = tasks.iter().filter(|task| task.slot.available_permits() == 0).count();
                info!(sources = tasks.len(), running, "scheduler heartbeat");
            }
        }
    }
    shutdown.send_replace(true);
    let result = scheduler.shutdown().await;
    for task in tasks {
        let _guard = task.slot.acquire().await?;
    }
    result?;
    Ok(())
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

#[cfg(test)]
mod tests;
