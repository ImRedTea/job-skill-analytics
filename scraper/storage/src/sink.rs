use async_trait::async_trait;
use mongodb::bson::doc;
use mongodb::error::{ErrorKind, RETRYABLE_ERROR, RETRYABLE_WRITE_ERROR};
use scraper_core::{ClassifiedError, ClassifyingStore, RawVacancy};

use crate::MongoStore;

pub struct MongoSink {
    store: MongoStore,
    collection: String,
}

impl MongoSink {
    pub fn new(store: MongoStore, collection: impl Into<String>) -> Self {
        Self {
            store,
            collection: collection.into(),
        }
    }

    async fn upsert(&self, vacancy: &RawVacancy) -> Result<(), ClassifiedError> {
        let document = mongodb::bson::to_document(vacancy)
            .map_err(|e| ClassifiedError::Permanent(e.into()))?;

        let collection = self
            .store
            .client
            .database(&self.store.db_name)
            .collection::<RawVacancy>(&self.collection);

        collection
            .update_one(
                doc! { "source": &vacancy.source, "external_id": &vacancy.external_id },
                doc! { "$set": document },
            )
            .upsert(true)
            .await
            .map_err(|err| {
                if is_transient(&err) {
                    ClassifiedError::Transient(err.into())
                } else {
                    ClassifiedError::Permanent(err.into())
                }
            })?;

        Ok(())
    }
}

#[async_trait]
impl ClassifyingStore for MongoSink {
    async fn store(&self, vacancy: RawVacancy) -> Result<(), ClassifiedError> {
        self.upsert(&vacancy).await
    }
}

/// `mongodb::error::Error`'s own retryability helpers (`is_network_error`,
/// `is_write_retryable`, ...) are crate-private, so we classify via the
/// public `kind`/`labels` surface instead.
fn is_transient(err: &mongodb::error::Error) -> bool {
    if err.contains_label(RETRYABLE_WRITE_ERROR) || err.contains_label(RETRYABLE_ERROR) {
        return true;
    }

    matches!(
        err.kind.as_ref(),
        ErrorKind::Io(_)
            | ErrorKind::ServerSelection { .. }
            | ErrorKind::ConnectionPoolCleared { .. }
            | ErrorKind::DnsResolve { .. }
    )
}
