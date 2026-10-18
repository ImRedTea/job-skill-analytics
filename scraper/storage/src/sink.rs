use async_trait::async_trait;
use mongodb::bson::doc;
use scraper_core::{RawVacancy, Sink};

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
}

#[async_trait]
impl Sink for MongoSink {
    async fn store(&self, vacancy: RawVacancy) -> anyhow::Result<()> {
        let collection = self
            .store
            .client
            .database(&self.store.db_name)
            .collection::<RawVacancy>(&self.collection);

        collection
            .update_one(
                doc! { "source": &vacancy.source, "external_id": &vacancy.external_id },
                doc! { "$set": mongodb::bson::to_document(&vacancy)? },
            )
            .upsert(true)
            .await?;

        Ok(())
    }
}
