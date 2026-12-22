use super::*;
use async_trait::async_trait;
use scraper_core::{RawVacancy, SourceError};
use tokio::{sync::mpsc, time::timeout};

struct FakeSource {
    name: &'static str,
    sent: bool,
    block: bool,
}

#[async_trait]
impl Source for FakeSource {
    fn name(&self) -> &'static str {
        self.name
    }
    async fn fetch_next(&mut self) -> Result<Vec<RawVacancy>, SourceError> {
        if self.sent {
            if self.block {
                std::future::pending::<()>().await;
            }
            return Ok(vec![]);
        }
        self.sent = true;
        Ok(vec![RawVacancy {
            source: self.name.into(),
            external_id: "1".into(),
            fetched_at: chrono::Utc::now(),
            payload: serde_json::json!({}),
        }])
    }
}

struct Events(mpsc::UnboundedSender<String>);
#[async_trait]
impl Sink for Events {
    async fn store(&self, vacancy: RawVacancy) -> anyhow::Result<()> {
        self.0.send(vacancy.source)?;
        Ok(())
    }
}

fn task(name: &'static str, block: bool) -> Arc<Task> {
    Arc::new(Task {
        name: name.into(),
        factory: Box::new(move || {
            Ok(Box::new(FakeSource {
                name,
                sent: false,
                block,
            }))
        }),
        slot: Semaphore::new(1),
    })
}

#[tokio::test]
async fn cron_runs_sources_independently_and_skips_overlaps() -> anyhow::Result<()> {
    let (tx, mut rx) = mpsc::unbounded_channel();
    let sink = Arc::new(Events(tx));
    let (shutdown, stop) = watch::channel(false);
    let mut scheduler = JobScheduler::new().await?;
    let slow = task("slow", true);
    let fast = task("fast", false);
    for task in [&slow, &fast] {
        scheduler
            .add(task.job("* * * * * *", sink.clone(), stop.clone())?)
            .await?;
    }
    scheduler.start().await?;
    let mut slow_count = 0;
    let mut fast_count = 0;
    timeout(Duration::from_secs(8), async {
        while fast_count < 3 {
            match rx.recv().await.as_deref() {
                Some("slow") => slow_count += 1,
                Some("fast") => fast_count += 1,
                _ => panic!("unexpected event"),
            }
        }
    })
    .await?;
    assert_eq!(slow_count, 1);
    assert_eq!(slow.slot.available_permits(), 0);
    shutdown.send_replace(true);
    scheduler.shutdown().await?;
    let permit = timeout(Duration::from_secs(1), slow.slot.acquire()).await??;
    drop(permit);
    slow.run(sink.as_ref(), stop).await?;
    assert!(rx.try_recv().is_err());
    Ok(())
}

#[tokio::test]
async fn validates_schedules_without_contacting_sources() {
    let (_shutdown, stop) = watch::channel(false);
    let sink = Arc::new(Events(mpsc::unbounded_channel().0));
    let task = task("test", false);
    assert!(task
        .job("0 0 */12 * * *", sink.clone(), stop.clone())
        .is_ok());
    assert!(task.job("invalid", sink, stop).is_err());
}

#[tokio::test]
async fn failed_run_releases_slot_for_next_tick() {
    let (_shutdown, stop) = watch::channel(false);
    let task = task("test", false);
    let (tx, rx) = mpsc::unbounded_channel();
    drop(rx);
    assert!(task.run(&Events(tx), stop.clone()).await.is_err());
    let (tx, mut rx) = mpsc::unbounded_channel();
    task.run(&Events(tx), stop).await.unwrap();
    assert_eq!(rx.try_recv().unwrap(), "test");
}

#[tokio::test]
async fn once_runs_each_source_once_and_reports_failure() {
    let (shutdown, stop) = watch::channel(false);
    let (tx, mut rx) = mpsc::unbounded_channel();
    let sink = Arc::new(Events(tx));
    let good = task("good", false);
    let bad = Arc::new(Task {
        name: "bad".into(),
        factory: Box::new(|| anyhow::bail!("unavailable")),
        slot: Semaphore::new(1),
    });
    let result = run_once(vec![good, bad], sink, &shutdown, stop).await;
    assert!(result.is_err());
    assert_eq!(rx.try_recv().unwrap(), "good");
    assert!(rx.try_recv().is_err());
}

#[test]
fn habr_defaults_to_cards_and_keeps_rss_records_separate() {
    let mut config = settings::SourceSettings {
        schedule_cron: "0 30 */12 * * *".into(),
        rate_limit_per_sec: 0.5,
        params: Default::default(),
    };
    assert_eq!(sources::build("habr", &config).unwrap().name(), "habr");
    config.params.insert("mode".into(), "rss".into());
    assert_eq!(sources::build("habr", &config).unwrap().name(), "habr_rss");
    config.params.insert("mode".into(), "invalid".into());
    assert!(sources::build("habr", &config).is_err());
}

#[test]
fn queries_override_text_and_must_not_be_blank() {
    let mut config = settings::SourceSettings {
        schedule_cron: "0 0 */12 * * *".into(),
        rate_limit_per_sec: 1.0,
        params: Default::default(),
    };
    config.params.insert("text".into(), "Rust".into());
    config
        .params
        .insert("queries".into(), "Python; Java".into());
    for name in ["trudvsem", "habr", "hh"] {
        assert_eq!(sources::build(name, &config).unwrap().name(), name);
    }
    config.params.insert("queries".into(), " ; ".into());
    assert!(sources::build("trudvsem", &config).is_err());
}

#[test]
fn parses_run_mode() {
    let parse = |args: &[&str]| {
        let args: Vec<_> = args.iter().map(|arg| arg.to_string()).collect();
        Mode::parse(&args)
    };
    assert_eq!(parse(&[]).unwrap(), Mode::Scheduled);
    assert_eq!(parse(&["--once"]).unwrap(), Mode::Once);
    assert_eq!(parse(&["--check"]).unwrap(), Mode::Check);
    assert!(parse(&["--once", "--check"]).is_err());
    assert!(parse(&["--unknown"]).is_err());
}
