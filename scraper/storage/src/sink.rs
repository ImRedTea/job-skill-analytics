use async_trait::async_trait;
use mongodb::bson::{doc, Document};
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
                keep_newest(document),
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

fn keep_newest(document: Document) -> Vec<Document> {
    let fetched_at = document.get("fetched_at").cloned();
    vec![doc! {
        "$replaceWith": {
            "$cond": [
                { "$lte": [{ "$ifNull": ["$fetched_at", null] }, { "$literal": fetched_at }] },
                { "$mergeObjects": ["$$ROOT", { "$literal": document }] },
                "$$ROOT",
            ]
        }
    }]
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

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn update_compares_fetch_time_and_keeps_payload_literal() {
        let document = doc! {
            "source": "hh",
            "external_id": "1",
            "fetched_at": "2026-10-21T15:00:00Z",
            "payload": { "name": "$Senior Rust developer" },
        };
        let update = keep_newest(document.clone());
        let branches = update[0]
            .get_document("$replaceWith")
            .unwrap()
            .get_array("$cond")
            .unwrap();
        assert_eq!(
            branches[0].as_document().unwrap(),
            &doc! { "$lte": [
                { "$ifNull": ["$fetched_at", null] },
                { "$literal": "2026-10-21T15:00:00Z" },
            ] }
        );
        assert_eq!(
            branches[1].as_document().unwrap(),
            &doc! { "$mergeObjects": ["$$ROOT", { "$literal": document }] }
        );
        assert_eq!(branches[2].as_str(), Some("$$ROOT"));
    }
}
