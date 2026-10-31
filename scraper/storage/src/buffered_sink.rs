use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::Duration;

use async_trait::async_trait;
use scraper_core::{ClassifiedError, ClassifyingStore, RawVacancy, Sink};
use tokio::fs;
use tokio::io::AsyncWriteExt;
use tokio::sync::Mutex;
use tracing::{info, warn};

const BASE_BACKOFF: Duration = Duration::from_secs(1);
const MAX_BACKOFF: Duration = Duration::from_secs(5 * 60);
const IDLE_POLL_INTERVAL: Duration = Duration::from_secs(5);

/// Wraps a `ClassifyingStore` with a JSONL on-disk buffer: writes that fail
/// transiently go there instead of being lost, and a background task
/// (started via `spawn_retry_loop`) drains it back into the inner store with
/// exponential backoff. Permanent failures skip the buffer entirely and go
/// straight to a dead-letter log, since retrying them would never succeed.
pub struct BufferedSink<S> {
    inner: S,
    buffer_path: PathBuf,
    dead_letter_path: PathBuf,
    io_lock: Mutex<()>,
}

impl<S: ClassifyingStore> BufferedSink<S> {
    pub fn new(
        inner: S,
        buffer_path: impl Into<PathBuf>,
        dead_letter_path: impl Into<PathBuf>,
    ) -> Self {
        Self {
            inner,
            buffer_path: buffer_path.into(),
            dead_letter_path: dead_letter_path.into(),
            io_lock: Mutex::new(()),
        }
    }

    pub fn spawn_retry_loop(self: Arc<Self>) -> tokio::task::JoinHandle<()>
    where
        S: 'static,
    {
        tokio::spawn(self.retry_until(std::future::pending::<()>()))
    }

    /// Stop between drain attempts, never in the middle of rewriting the buffer.
    pub async fn retry_until(self: Arc<Self>, stop: impl std::future::Future) {
        tokio::pin!(stop);
        let mut backoff = BASE_BACKOFF;
        let mut delay = Duration::ZERO;
        loop {
            tokio::select! {
                biased;
                _ = &mut stop => return,
                _ = tokio::time::sleep(delay) => {}
            }
            match self.drain_once().await {
                Ok(0) => {
                    backoff = BASE_BACKOFF;
                    delay = IDLE_POLL_INTERVAL;
                }
                Ok(processed) => {
                    delay = Duration::ZERO;
                    info!(processed, "drained buffer (stored or dead-lettered)");
                    backoff = BASE_BACKOFF;
                }
                Err(err) => {
                    warn!(error = ?err, delay_secs = backoff.as_secs(), "buffer drain attempt failed, backing off");
                    delay = jittered(backoff);
                    backoff = (backoff * 2).min(MAX_BACKOFF);
                }
            }
        }
    }

    /// Attempts to flush every currently buffered record. On the first
    /// transient failure, rewrites the buffer with everything from that
    /// point on (already-processed records are dropped) and returns an
    /// error; those already-flushed/dead-lettered records are not retried.
    async fn drain_once(&self) -> anyhow::Result<usize> {
        let _guard = self.io_lock.lock().await;

        let contents = match fs::read_to_string(&self.buffer_path).await {
            Ok(c) => c,
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(0),
            Err(e) => return Err(e.into()),
        };

        let lines: Vec<&str> = contents.lines().filter(|l| !l.trim().is_empty()).collect();
        if lines.is_empty() {
            return Ok(0);
        }

        for (idx, line) in lines.iter().enumerate() {
            let vacancy: RawVacancy = serde_json::from_str(line)?;

            match self.inner.store(vacancy.clone()).await {
                Ok(()) => {}
                Err(ClassifiedError::Permanent(err)) => {
                    warn!(error = ?err, "permanent error draining buffered vacancy, sending to dead-letter log");
                    Self::append_jsonl(&self.dead_letter_path, &vacancy).await?;
                }
                Err(ClassifiedError::Transient(err)) => {
                    let remaining = lines.len() - idx;
                    Self::rewrite_buffer(&self.buffer_path, &lines[idx..]).await?;
                    return Err(err.context(format!("{remaining} record(s) remain buffered")));
                }
            }
        }

        fs::remove_file(&self.buffer_path).await.or_else(|e| {
            if e.kind() == std::io::ErrorKind::NotFound {
                Ok(())
            } else {
                Err(e)
            }
        })?;

        Ok(lines.len())
    }

    async fn rewrite_buffer(path: &Path, remaining: &[&str]) -> anyhow::Result<()> {
        let mut content = remaining.join("\n");
        if !content.is_empty() {
            content.push('\n');
        }
        fs::write(path, content).await?;
        Ok(())
    }

    async fn append_jsonl(path: &Path, vacancy: &RawVacancy) -> anyhow::Result<()> {
        if let Some(parent) = path.parent() {
            fs::create_dir_all(parent).await?;
        }
        let mut line = serde_json::to_string(vacancy)?;
        line.push('\n');
        let mut file = fs::OpenOptions::new()
            .create(true)
            .append(true)
            .open(path)
            .await?;
        file.write_all(line.as_bytes()).await?;
        Ok(())
    }

    async fn buffer_line_count(path: &Path) -> usize {
        fs::read_to_string(path)
            .await
            .map(|c| c.lines().filter(|l| !l.trim().is_empty()).count())
            .unwrap_or(0)
    }
}

#[async_trait]
impl<S: ClassifyingStore> Sink for BufferedSink<S> {
    async fn store(&self, vacancy: RawVacancy) -> anyhow::Result<()> {
        match self.inner.store(vacancy.clone()).await {
            Ok(()) => Ok(()),
            Err(ClassifiedError::Permanent(err)) => {
                warn!(error = ?err, "permanent error storing vacancy, sending to dead-letter log");
                Self::append_jsonl(&self.dead_letter_path, &vacancy).await
            }
            Err(ClassifiedError::Transient(err)) => {
                let _guard = self.io_lock.lock().await;
                Self::append_jsonl(&self.buffer_path, &vacancy).await?;
                let pending = Self::buffer_line_count(&self.buffer_path).await;
                warn!(error = ?err, pending, "mongo write buffered locally, store appears unreachable");
                Ok(())
            }
        }
    }
}

fn jittered(base: Duration) -> Duration {
    use rand::Rng;
    let jitter_frac: f64 = rand::rng().random_range(0.5..=1.5);
    Duration::from_secs_f64((base.as_secs_f64() * jitter_frac).min(MAX_BACKOFF.as_secs_f64()))
}
