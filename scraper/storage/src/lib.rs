mod buffered_sink;
mod config;
mod sink;

pub use buffered_sink::BufferedSink;
pub use config::MongoConfig;
pub use sink::MongoSink;

use anyhow::Context;
use mongodb::{
    bson::{doc, Document},
    options::{ClientOptions, IndexOptions},
    Client, IndexModel,
};

#[derive(Clone)]
pub struct MongoStore {
    pub client: Client,
    pub db_name: String,
}

impl MongoStore {
    pub async fn connect(cfg: &MongoConfig) -> anyhow::Result<Self> {
        let mut options = ClientOptions::parse(&cfg.uri)
            .await
            .context("parsing MongoDB connection string")?;
        options.tls = cfg.tls_options()?;

        let client = Client::with_options(options).context("building MongoDB client")?;

        Ok(Self {
            client,
            db_name: cfg.database.clone(),
        })
    }

    /// Fails if the server is unreachable or auth/TLS is misconfigured.
    pub async fn ping(&self) -> anyhow::Result<()> {
        self.client
            .database(&self.db_name)
            .run_command(doc! { "ping": 1 })
            .await
            .context("pinging MongoDB")?;
        Ok(())
    }

    pub async fn ensure_key_index(&self, collection: &str) -> anyhow::Result<()> {
        let index = IndexModel::builder()
            .keys(doc! { "source": 1, "external_id": 1 })
            .options(IndexOptions::builder().unique(true).build())
            .build();
        self.client
            .database(&self.db_name)
            .collection::<Document>(collection)
            .create_index(index)
            .await
            .with_context(|| format!("creating unique index on {collection}"))?;
        Ok(())
    }
}
