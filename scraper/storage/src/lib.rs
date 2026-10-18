mod buffered_sink;
mod config;
mod sink;

pub use buffered_sink::BufferedSink;
pub use config::MongoConfig;
pub use sink::MongoSink;

use anyhow::Context;
use mongodb::{options::ClientOptions, Client};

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
            .run_command(mongodb::bson::doc! { "ping": 1 })
            .await
            .context("pinging MongoDB")?;
        Ok(())
    }
}
