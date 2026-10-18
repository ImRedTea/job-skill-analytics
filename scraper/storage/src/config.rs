use std::path::PathBuf;

use mongodb::options::{Tls, TlsOptions};
use serde::Deserialize;

#[derive(Debug, Clone, Deserialize)]
pub struct MongoConfig {
    pub uri: String,
    pub database: String,
    pub tls_ca_file: Option<PathBuf>,
    pub tls_cert_key_file: Option<PathBuf>,
}

impl MongoConfig {
    pub fn tls_options(&self) -> anyhow::Result<Option<Tls>> {
        let (Some(ca_file), Some(cert_key_file)) =
            (self.tls_ca_file.as_ref(), self.tls_cert_key_file.as_ref())
        else {
            return Ok(None);
        };

        Ok(Some(Tls::Enabled(
            TlsOptions::builder()
                .ca_file_path(ca_file.clone())
                .cert_key_file_path(cert_key_file.clone())
                .build(),
        )))
    }
}
