use anyhow::{bail, ensure, Context};
use scraper::{Html, Selector};
use serde::Deserialize;
use serde_json::Value;

#[derive(Deserialize)]
pub(super) struct Listing {
    pub(super) list: Vec<ListedVacancy>,
    pub(super) meta: Pagination,
}

#[derive(Deserialize)]
pub(super) struct ListedVacancy {
    pub(super) id: u64,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
pub(super) struct Pagination {
    current_page: u32,
    pub(super) total_pages: u32,
}

fn read_state(html: &str, key: &str) -> anyhow::Result<Value> {
    let document = Html::parse_document(html);
    let selector = Selector::parse(r#"script[type="application/json"][data-ssr-state]"#)
        .expect("valid SSR script selector");
    for script in document.select(&selector) {
        // Read the script's text; serializing it as HTML escapes the description.
        let json = script.text().collect::<String>();
        let mut state: Value =
            serde_json::from_str(&json).context("invalid JSON in Habr Career SSR state")?;
        if let Some(value) = state.get_mut(key) {
            return Ok(value.take());
        }
    }
    bail!("missing {key} in Habr Career SSR state");
}

pub(super) fn parse_listing(html: &str, page: u32) -> anyhow::Result<Listing> {
    let parse = || -> anyhow::Result<Listing> {
        let listing: Listing = serde_json::from_value(read_state(html, "vacancies")?)?;
        ensure!(
            listing.meta.current_page == page,
            "response reports page {} instead of {page}",
            listing.meta.current_page
        );
        ensure!(
            listing.list.is_empty() == (page > listing.meta.total_pages),
            "vacancy list and page count disagree"
        );
        ensure!(
            listing.list.iter().all(|vacancy| vacancy.id > 0),
            "invalid vacancy ID"
        );
        Ok(listing)
    };
    parse().with_context(|| format!("invalid Habr Career listing page {page}"))
}

pub(super) fn parse_vacancy(html: &str, id: u64) -> anyhow::Result<Option<Value>> {
    let parse = || -> anyhow::Result<Option<Value>> {
        let vacancy = read_state(html, "vacancy")?;
        ensure!(
            vacancy["id"].as_u64() == Some(id),
            "vacancy ID does not match the requested ID"
        );
        if vacancy["archived"].as_bool() == Some(true) || vacancy["hidden"].as_bool() == Some(true)
        {
            return Ok(None);
        }
        ensure!(
            vacancy["title"]
                .as_str()
                .is_some_and(|title| !title.trim().is_empty())
                && vacancy["description"].is_string(),
            "missing title or description"
        );
        Ok(Some(vacancy))
    };
    parse().with_context(|| format!("invalid Habr Career vacancy {id}"))
}
