use super::*;
use serde_json::json;

const PAGE_SIZE: usize = 50;

impl HabrSource {
    pub fn new_rss(mut config: HabrSourceConfig) -> anyhow::Result<Self> {
        ensure!(
            config.rate_limit_per_sec <= 1.0,
            "habr RSS rate must not exceed 1 request per second"
        );
        config.max_pages.get_or_insert(2);
        let mut source = Self::new(config)?;
        source.mode = Mode::Rss;
        Ok(source)
    }

    pub(super) async fn fetch_rss(&mut self) -> Result<Vec<RawVacancy>, SourceError> {
        while let Some(page) = self.next_page {
            let mut url = self
                .base_url
                .join("/vacancies/rss")
                .map_err(|e| SourceError::Permanent(e.into()))?;
            url.query_pairs_mut()
                .append_pair("page", &page.to_string())
                .append_pair("per_page", &PAGE_SIZE.to_string());
            if let Some(text) = &self.config.text {
                url.query_pairs_mut().append_pair("q", text);
            }
            let xml = self
                .fetch_text(&url)
                .await?
                .ok_or_else(|| SourceError::Permanent(anyhow!("habr RSS page {page} not found")))?;
            let items = parse_feed(&xml).map_err(SourceError::Permanent)?;
            self.next_page = (items.len() >= PAGE_SIZE
                && self.config.max_pages.is_some_and(|max| page < max))
            .then(|| page + 1);
            let mut batch = Vec::new();
            for (id, vacancy) in items {
                if self.seen_ids.insert(id) {
                    batch.push(vacancy);
                }
            }
            if !batch.is_empty() {
                return Ok(batch);
            }
        }
        Ok(Vec::new())
    }
}

fn parse_feed(xml: &str) -> anyhow::Result<Vec<(u64, RawVacancy)>> {
    let doc = roxmltree::Document::parse(xml)?;
    let root = doc.root_element();
    anyhow::ensure!(root.has_tag_name("rss"), "expected RSS");
    let channel = root
        .children()
        .find(|n| n.has_tag_name("channel"))
        .ok_or_else(|| anyhow::anyhow!("missing RSS channel"))?;
    let fetched_at = Utc::now();
    channel
        .children()
        .filter(|n| n.has_tag_name("item"))
        .map(|item| {
            let field = |name: &str| {
                item.children()
                    .find(|n| n.has_tag_name(name))
                    .and_then(|n| n.text())
            };
            let id = field("guid").unwrap_or_default().trim();
            anyhow::ensure!(
                !id.is_empty() && id.bytes().all(|b| b.is_ascii_digit()),
                "invalid vacancy guid"
            );
            let description = field("description").unwrap_or_default();
            let skills: Vec<_> = description
                .split_whitespace()
                .filter_map(|s| s.strip_prefix('#'))
                .map(|s| s.trim_end_matches([',', '.']))
                .filter(|s| !s.is_empty())
                .collect();
            Ok((
                id.parse()?,
                RawVacancy {
                    source: "habr_rss".into(),
                    external_id: id.into(),
                    fetched_at,
                    payload: json!({
                        "guid": id,
                        "title": field("title"),
                        "author": field("author"),
                        "link": field("link"),
                        "pubDate": field("pubDate"),
                        "image": field("image"),
                        "description": description,
                        "skills": skills,
                    }),
                },
            ))
        })
        .collect()
}

#[cfg(test)]
mod tests;
