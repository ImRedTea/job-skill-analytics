use std::fmt;
use std::path::Path;

use tracing_subscriber::field::RecordFields;
use tracing_subscriber::fmt::format::{DefaultFields, Writer};
use tracing_subscriber::fmt::{self as tfmt, FormatFields};
use tracing_subscriber::{layer::SubscriberExt, util::SubscriberInitExt, EnvFilter};

use crate::settings::LogSettings;

/// A distinct type from `DefaultFields` so the file layer gets its own
/// per-span `FormattedFields` cache entry. Without this, both layers would
/// share the cache slot keyed by field-formatter type, and whichever layer
/// formats a span's fields first "wins" — e.g. baking the stdout layer's
/// ANSI escape codes into what the file layer writes.
struct PlainFields(DefaultFields);

impl<'writer> FormatFields<'writer> for PlainFields {
    fn format_fields<R: RecordFields>(&self, writer: Writer<'writer>, fields: R) -> fmt::Result {
        self.0.format_fields(writer, fields)
    }
}

/// Returns the file-appender guard; it must be held for the process lifetime
/// or buffered log lines are dropped on exit.
pub fn init(settings: &LogSettings) -> anyhow::Result<tracing_appender::non_blocking::WorkerGuard> {
    std::fs::create_dir_all(&settings.dir)?;

    let file_appender = tracing_appender::rolling::daily(&settings.dir as &Path, "scheduler.log");
    let (non_blocking, guard) = tracing_appender::non_blocking(file_appender);

    let filter = EnvFilter::try_new(&settings.level).unwrap_or_else(|_| EnvFilter::new("info"));

    let stdout_layer = tfmt::layer().with_target(false);
    let file_layer = tfmt::layer()
        .with_target(false)
        .with_ansi(false)
        .with_writer(non_blocking)
        .fmt_fields(PlainFields(DefaultFields::new()));

    tracing_subscriber::registry()
        .with(filter)
        .with(stdout_layer)
        .with(file_layer)
        .init();

    Ok(guard)
}
