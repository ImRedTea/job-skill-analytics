use std::sync::atomic::{AtomicUsize, Ordering};
use std::time::{Duration, Instant};

use scraper_core::{Source, SourceError};
use serde_json::{json, Value};
use source_habr::{HabrSource, HabrSourceConfig};
use wiremock::matchers::{method, path, query_param};
use wiremock::{Mock, MockServer, Request, ResponseTemplate};

fn config() -> HabrSourceConfig {
    HabrSourceConfig {
        text: Some("Rust + Linux".into()),
        rate_limit_per_sec: 1000.0,
        ..Default::default()
    }
}

fn state(body: Value) -> ResponseTemplate {
    ResponseTemplate::new(200).set_body_raw(
        format!(
            r#"<html><script type="application/json" data-ssr-state="true">{body}</script></html>"#
        ),
        "text/html; charset=utf-8",
    )
}

fn listing(page: u32, total_pages: u32, ids: &[u64]) -> ResponseTemplate {
    let list: Vec<_> = ids.iter().map(|id| json!({"id": id})).collect();
    state(json!({
        "vacancies": {
            "list": list,
            "meta": {"currentPage": page, "totalPages": total_pages}
        }
    }))
}

fn vacancy(id: u64) -> ResponseTemplate {
    state(json!({
        "vacancy": {
            "id": id,
            "href": format!("/vacancies/{id}"),
            "title": "Разработчик",
            "description": "<p>Нужен опыт с Rust &amp; Linux.</p>",
            "skills": [{"title": "Rust"}],
            "salary": {"from": 180000, "to": null, "currency": "rur"},
            "qualification": "Middle",
            "remoteWork": true
        },
        "visitor": {"ignored": true}
    }))
}

#[tokio::test]
async fn reads_full_vacancies_and_skips_pages_with_only_gone_or_repeated_ids() {
    let server = MockServer::start().await;
    for (page, ids) in [
        (1, vec![101, 101]),
        (2, vec![101, 102]),
        (3, vec![103, 104]),
    ] {
        Mock::given(method("GET"))
            .and(path("/vacancies"))
            .and(query_param("q", "Rust + Linux"))
            .and(query_param("page", page.to_string()))
            .respond_with(listing(page, 3, &ids))
            .expect(1)
            .mount(&server)
            .await;
    }
    for id in [101, 103] {
        Mock::given(path(format!("/vacancies/{id}")))
            .respond_with(vacancy(id))
            .expect(1)
            .mount(&server)
            .await;
    }
    Mock::given(path("/vacancies/102"))
        .respond_with(ResponseTemplate::new(410))
        .expect(1)
        .mount(&server)
        .await;
    Mock::given(path("/vacancies/104"))
        .respond_with(state(json!({"vacancy": {"id": 104, "archived": true}})))
        .expect(1)
        .mount(&server)
        .await;

    let mut source = HabrSource::with_base_url(config(), &server.uri()).unwrap();
    let first = source.fetch_next().await.unwrap();
    assert_eq!(first.len(), 1);
    assert_eq!(first[0].source, "habr");
    assert_eq!(first[0].external_id, "101");
    assert_eq!(
        first[0].payload["description"],
        "<p>Нужен опыт с Rust &amp; Linux.</p>"
    );
    assert_eq!(first[0].payload["skills"][0]["title"], "Rust");
    assert_eq!(first[0].payload["salary"]["from"], 180000);
    assert!(first[0].payload.get("visitor").is_none());
    let last = source.fetch_next().await.unwrap();
    assert_eq!(last.len(), 1);
    assert_eq!(last[0].external_id, "103");
    assert!(source.fetch_next().await.unwrap().is_empty());
}

#[tokio::test]
async fn retries_rate_limits_and_server_errors_then_respects_page_limit() {
    let server = MockServer::start().await;
    let attempts = AtomicUsize::new(0);
    Mock::given(path("/vacancies"))
        .and(query_param("page", "1"))
        .respond_with(
            move |_: &Request| match attempts.fetch_add(1, Ordering::SeqCst) {
                0 => ResponseTemplate::new(429).insert_header("Retry-After", "1"),
                1 => ResponseTemplate::new(503).insert_header("Retry-After", "0"),
                _ => listing(1, 2, &[101]),
            },
        )
        .expect(3)
        .mount(&server)
        .await;
    Mock::given(path("/vacancies"))
        .and(query_param("page", "2"))
        .respond_with(listing(2, 2, &[102]))
        .expect(0)
        .mount(&server)
        .await;
    Mock::given(path("/vacancies/101"))
        .respond_with(vacancy(101))
        .expect(1)
        .mount(&server)
        .await;

    let config = HabrSourceConfig {
        max_pages: Some(1),
        ..config()
    };
    let mut source = HabrSource::with_base_url(config, &server.uri()).unwrap();
    let start = Instant::now();
    assert_eq!(source.fetch_next().await.unwrap()[0].external_id, "101");
    assert!(start.elapsed() >= Duration::from_secs(1));
    assert!(source.fetch_next().await.unwrap().is_empty());
}

#[tokio::test]
async fn detail_error_does_not_skip_the_page_or_lose_the_first_vacancy() {
    let server = MockServer::start().await;
    Mock::given(path("/vacancies"))
        .and(query_param("page", "1"))
        .respond_with(listing(1, 1, &[101, 102]))
        .expect(2)
        .mount(&server)
        .await;
    Mock::given(path("/vacancies/101"))
        .respond_with(vacancy(101))
        .expect(2)
        .mount(&server)
        .await;
    let attempts = AtomicUsize::new(0);
    Mock::given(path("/vacancies/102"))
        .respond_with(move |_: &Request| {
            if attempts.fetch_add(1, Ordering::SeqCst) == 0 {
                vacancy(999)
            } else {
                vacancy(102)
            }
        })
        .expect(2)
        .mount(&server)
        .await;

    let mut source = HabrSource::with_base_url(config(), &server.uri()).unwrap();
    assert!(matches!(
        source.fetch_next().await,
        Err(SourceError::Permanent(_))
    ));
    let batch = source.fetch_next().await.unwrap();
    let ids: Vec<_> = batch.iter().map(|item| item.external_id.as_str()).collect();
    assert_eq!(ids, ["101", "102"]);
    assert!(source.fetch_next().await.unwrap().is_empty());
}

#[tokio::test]
async fn distinguishes_empty_search_from_invalid_html() {
    for (response, is_empty) in [
        (listing(1, 0, &[]), true),
        (listing(1, 1, &[]), false),
        (
            ResponseTemplate::new(200).set_body_string("<html>Unavailable</html>"),
            false,
        ),
    ] {
        let server = MockServer::start().await;
        Mock::given(path("/vacancies"))
            .respond_with(response)
            .expect(1)
            .mount(&server)
            .await;
        let mut source = HabrSource::with_base_url(config(), &server.uri()).unwrap();
        let result = source.fetch_next().await;
        if is_empty {
            assert!(result.unwrap().is_empty());
        } else {
            assert!(matches!(result, Err(SourceError::Permanent(_))));
        }
    }
}

#[tokio::test]
#[ignore = "requires access to career.habr.com"]
async fn live_html_smoke() {
    let mut source = HabrSource::new(HabrSourceConfig {
        text: Some("Rust".into()),
        max_pages: Some(1),
        ..Default::default()
    })
    .unwrap();
    let batch = source.fetch_next().await.unwrap();
    assert!(!batch.is_empty(), "expected some results for Rust");
    for vacancy in batch {
        assert_eq!(vacancy.source, "habr");
        assert_eq!(vacancy.external_id, vacancy.payload["id"].to_string());
        assert!(vacancy.payload["description"].is_string());
    }
    assert!(source.fetch_next().await.unwrap().is_empty());
}
