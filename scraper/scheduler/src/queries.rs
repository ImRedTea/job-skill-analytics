use std::{
    collections::{HashSet, VecDeque},
    time::Duration,
};

use anyhow::ensure;
use async_trait::async_trait;
use scraper_core::{RawVacancy, Source, SourceError};

pub fn parse(value: &str) -> anyhow::Result<Vec<String>> {
    let mut seen = HashSet::new();
    let queries: Vec<_> = value
        .split(';')
        .map(str::trim)
        .filter(|query| !query.is_empty() && seen.insert(query.to_lowercase()))
        .map(str::to_owned)
        .collect();
    ensure!(!queries.is_empty(), "queries must not be empty");
    Ok(queries)
}

pub struct QuerySet {
    name: &'static str,
    sources: VecDeque<Box<dyn Source>>,
    pause: Duration,
    seen_ids: HashSet<String>,
}

impl QuerySet {
    pub fn new(sources: Vec<Box<dyn Source>>, pause: Duration) -> anyhow::Result<Self> {
        ensure!(!sources.is_empty(), "query set needs at least one source");
        Ok(Self {
            name: sources[0].name(),
            sources: sources.into(),
            pause,
            seen_ids: HashSet::new(),
        })
    }
}

#[async_trait]
impl Source for QuerySet {
    fn name(&self) -> &'static str {
        self.name
    }

    async fn fetch_next(&mut self) -> Result<Vec<RawVacancy>, SourceError> {
        while let Some(source) = self.sources.front_mut() {
            let mut batch = source.fetch_next().await?;
            if batch.is_empty() {
                self.sources.pop_front();
                if !self.sources.is_empty() {
                    tokio::time::sleep(self.pause).await;
                }
                continue;
            }
            batch.retain(|vacancy| self.seen_ids.insert(vacancy.external_id.clone()));
            if !batch.is_empty() {
                return Ok(batch);
            }
        }
        Ok(Vec::new())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    struct Pages(VecDeque<Vec<&'static str>>);

    #[async_trait]
    impl Source for Pages {
        fn name(&self) -> &'static str {
            "test"
        }

        async fn fetch_next(&mut self) -> Result<Vec<RawVacancy>, SourceError> {
            let ids = self.0.pop_front().unwrap_or_default();
            Ok(ids
                .into_iter()
                .map(|id| RawVacancy {
                    source: "test".into(),
                    external_id: id.into(),
                    fetched_at: chrono::Utc::now(),
                    payload: serde_json::json!({}),
                })
                .collect())
        }
    }

    fn pages(pages: &[&[&'static str]]) -> Box<dyn Source> {
        Box::new(Pages(pages.iter().map(|page| page.to_vec()).collect()))
    }

    #[test]
    fn parses_queries() {
        assert_eq!(
            parse(" Rust; Data Science ;;rust").unwrap(),
            ["Rust", "Data Science"]
        );
        assert!(parse(" ; ").is_err());
    }

    #[tokio::test]
    async fn runs_every_query_and_skips_repeated_vacancies() {
        let sources = vec![
            pages(&[&["1", "2"], &["3"]]),
            pages(&[]),
            pages(&[&["2", "1"], &["3", "4"]]),
        ];
        let mut set = QuerySet::new(sources, Duration::ZERO).unwrap();
        let mut batches = Vec::new();
        loop {
            let batch = set.fetch_next().await.unwrap();
            if batch.is_empty() {
                break;
            }
            batches.push(batch.into_iter().map(|v| v.external_id).collect::<Vec<_>>());
        }
        assert_eq!(batches, [vec!["1", "2"], vec!["3"], vec!["4"]]);
        assert!(set.fetch_next().await.unwrap().is_empty());
    }
}
