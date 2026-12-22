use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use async_trait::async_trait;
use chrono::Utc;
use scraper_core::{ClassifiedError, ClassifyingStore, RawVacancy, Sink};
use storage::BufferedSink;

/// A fake backend standing in for Mongo: returns `Transient` while
/// `healthy` is false, succeeds (recording the vacancy) once it's true, and
/// always rejects a chosen external_id as `Permanent`.
struct FlakyStore {
    healthy: Arc<AtomicBool>,
    permanent_id: Option<String>,
    stored: Arc<Mutex<Vec<RawVacancy>>>,
    call_count: AtomicUsize,
}

impl FlakyStore {
    fn new(healthy: Arc<AtomicBool>) -> Self {
        Self {
            healthy,
            permanent_id: None,
            stored: Arc::new(Mutex::new(Vec::new())),
            call_count: AtomicUsize::new(0),
        }
    }

    fn with_permanent_id(mut self, id: impl Into<String>) -> Self {
        self.permanent_id = Some(id.into());
        self
    }
}

#[async_trait]
impl ClassifyingStore for FlakyStore {
    async fn store(&self, vacancy: RawVacancy) -> Result<(), ClassifiedError> {
        self.call_count.fetch_add(1, Ordering::SeqCst);

        if self.permanent_id.as_deref() == Some(vacancy.external_id.as_str()) {
            return Err(ClassifiedError::Permanent(anyhow::anyhow!(
                "simulated invalid-data error"
            )));
        }

        if !self.healthy.load(Ordering::SeqCst) {
            return Err(ClassifiedError::Transient(anyhow::anyhow!(
                "simulated mongo outage"
            )));
        }

        self.stored.lock().unwrap().push(vacancy);
        Ok(())
    }
}

fn test_vacancy(external_id: &str) -> RawVacancy {
    RawVacancy {
        source: "hh".to_string(),
        external_id: external_id.to_string(),
        fetched_at: Utc::now(),
        payload: serde_json::json!({ "title": "Rust developer" }),
    }
}

fn scratch_dir(label: &str) -> PathBuf {
    let dir = std::env::temp_dir().join(format!(
        "scraper-buffered-sink-test-{label}-{}",
        rand_suffix()
    ));
    std::fs::create_dir_all(&dir).unwrap();
    dir
}

fn rand_suffix() -> u64 {
    use std::hash::{Hash, Hasher};
    let mut hasher = std::collections::hash_map::DefaultHasher::new();
    std::time::SystemTime::now().hash(&mut hasher);
    std::thread::current().id().hash(&mut hasher);
    hasher.finish()
}

async fn wait_until(mut condition: impl FnMut() -> bool, timeout: Duration) -> bool {
    let start = std::time::Instant::now();
    while start.elapsed() < timeout {
        if condition() {
            return true;
        }
        tokio::time::sleep(Duration::from_millis(50)).await;
    }
    condition()
}

#[tokio::test]
async fn transient_failures_buffer_and_drain_once_healthy() {
    let dir = scratch_dir("drain");
    let buffer_path = dir.join("buffer.jsonl");
    let dead_letter_path = dir.join("dead-letter.jsonl");

    let healthy = Arc::new(AtomicBool::new(false));
    let backend = FlakyStore::new(healthy.clone());
    let stored = backend.stored.clone();

    let sink = Arc::new(BufferedSink::new(backend, &buffer_path, &dead_letter_path));

    // Mongo is "down": both writes should be accepted (buffered), not lost or errored.
    sink.store(test_vacancy("v1")).await.unwrap();
    sink.store(test_vacancy("v2")).await.unwrap();

    assert!(
        buffer_path.exists(),
        "expected failed writes to land in the buffer file"
    );
    let buffered = std::fs::read_to_string(&buffer_path).unwrap();
    assert_eq!(buffered.lines().count(), 2);
    assert_eq!(
        stored.lock().unwrap().len(),
        0,
        "nothing should reach the store while unhealthy"
    );

    // Mongo "comes back"; the background retry loop should drain the buffer on its own.
    healthy.store(true, Ordering::SeqCst);
    let _handle = Arc::clone(&sink).spawn_retry_loop();

    let drained = wait_until(|| stored.lock().unwrap().len() == 2, Duration::from_secs(5)).await;
    assert!(
        drained,
        "buffer should have drained into the store once it recovered"
    );

    let ids: Vec<_> = stored
        .lock()
        .unwrap()
        .iter()
        .map(|v| v.external_id.clone())
        .collect();
    assert_eq!(ids, vec!["v1", "v2"]);

    wait_until(|| !buffer_path.exists(), Duration::from_secs(2)).await;
    assert!(
        !buffer_path.exists(),
        "buffer file should be removed once fully drained"
    );
    assert!(!dead_letter_path.exists());

    std::fs::remove_dir_all(&dir).ok();
}

#[tokio::test]
async fn permanent_failures_skip_the_buffer_and_go_to_dead_letter() {
    let dir = scratch_dir("dead-letter");
    let buffer_path = dir.join("buffer.jsonl");
    let dead_letter_path = dir.join("dead-letter.jsonl");

    let healthy = Arc::new(AtomicBool::new(true));
    let backend = FlakyStore::new(healthy).with_permanent_id("bad-record");
    let sink = BufferedSink::new(backend, &buffer_path, &dead_letter_path);

    sink.store(test_vacancy("bad-record")).await.unwrap();

    assert!(
        !buffer_path.exists(),
        "a permanent error must not enter the retry buffer"
    );
    assert!(
        dead_letter_path.exists(),
        "a permanent error must be recorded in the dead-letter log"
    );
    let dead_letter = std::fs::read_to_string(&dead_letter_path).unwrap();
    assert_eq!(dead_letter.lines().count(), 1);
    assert!(dead_letter.contains("bad-record"));

    std::fs::remove_dir_all(&dir).ok();
}

#[tokio::test]
async fn stopping_retry_worker_finishes_current_drain() {
    let dir = scratch_dir("stop");
    let pending = dir.join("pending.jsonl");
    let store = FlakyStore::new(Arc::new(AtomicBool::new(true)));
    let stored = store.stored.clone();
    let sink = Arc::new(BufferedSink::new(
        store,
        pending.clone(),
        dir.join("dead.jsonl"),
    ));
    let entry = serde_json::to_string(&test_vacancy("1")).unwrap();
    std::fs::write(&pending, format!("{entry}\n")).unwrap();
    let (tx, rx) = tokio::sync::oneshot::channel::<()>();
    let worker = tokio::spawn(sink.retry_until(rx));
    assert!(
        wait_until(
            || !stored.lock().unwrap().is_empty(),
            Duration::from_secs(2)
        )
        .await
    );
    tx.send(()).unwrap();
    tokio::time::timeout(Duration::from_secs(1), worker)
        .await
        .unwrap()
        .unwrap();
    assert!(!pending.exists());
    std::fs::remove_dir(dir).unwrap();
}

#[tokio::test]
async fn damaged_records_do_not_block_or_swallow_valid_ones() {
    let dir = scratch_dir("damaged");
    let pending = dir.join("pending.jsonl");
    let dead_letter = dir.join("dead.jsonl");
    let healthy = Arc::new(AtomicBool::new(false));
    let store = FlakyStore::new(healthy.clone());
    let stored = store.stored.clone();
    let sink = Arc::new(BufferedSink::new(store, &pending, &dead_letter));

    let mut damaged = "{\"source\":\"hh\",\"external_id\":\"Ж".as_bytes().to_vec();
    damaged.pop();
    std::fs::write(&pending, &damaged).unwrap();
    sink.store(test_vacancy("1")).await.unwrap();
    sink.store(test_vacancy("2")).await.unwrap();

    healthy.store(true, Ordering::SeqCst);
    let worker = Arc::clone(&sink).spawn_retry_loop();
    assert!(wait_until(|| !pending.exists(), Duration::from_secs(5)).await);
    worker.abort();

    let ids: Vec<_> = stored
        .lock()
        .unwrap()
        .iter()
        .map(|v| v.external_id.clone())
        .collect();
    assert_eq!(ids, ["1", "2"]);
    let log = std::fs::read_to_string(&dead_letter).unwrap();
    assert_eq!(log.lines().count(), 1);
    let record: serde_json::Value = serde_json::from_str(&log).unwrap();
    assert!(record["unreadable_record"]
        .as_str()
        .unwrap()
        .contains("external_id"));
    std::fs::remove_dir_all(dir).unwrap();
}

struct LimitedStore(AtomicUsize);

#[async_trait]
impl ClassifyingStore for LimitedStore {
    async fn store(&self, _: RawVacancy) -> Result<(), ClassifiedError> {
        if self.0.load(Ordering::SeqCst) == 0 {
            return Err(ClassifiedError::Transient(anyhow::anyhow!(
                "simulated mongo outage"
            )));
        }
        self.0.fetch_sub(1, Ordering::SeqCst);
        Ok(())
    }
}

#[tokio::test]
async fn interrupted_drain_keeps_only_unsent_records() {
    let dir = scratch_dir("partial");
    let pending = dir.join("pending.jsonl");
    let lines: Vec<_> = ["1", "2", "3"]
        .iter()
        .map(|id| serde_json::to_string(&test_vacancy(id)).unwrap())
        .collect();
    std::fs::write(&pending, lines.join("\n") + "\n").unwrap();
    let sink = Arc::new(BufferedSink::new(
        LimitedStore(AtomicUsize::new(1)),
        &pending,
        dir.join("dead.jsonl"),
    ));
    let worker = sink.spawn_retry_loop();
    let expected = lines[1..].join("\n") + "\n";
    assert!(
        wait_until(
            || std::fs::read_to_string(&pending).is_ok_and(|text| text == expected),
            Duration::from_secs(5)
        )
        .await
    );
    worker.abort();
    std::fs::remove_dir_all(dir).unwrap();
}
