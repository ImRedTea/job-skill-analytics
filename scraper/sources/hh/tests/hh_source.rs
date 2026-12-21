use std::sync::atomic::{AtomicUsize, Ordering};
use std::time::Instant;

use scraper_core::Source;
use serde_json::json;
use source_hh::{HhSource, HhSourceConfig};
use wiremock::matchers::{method, path};
use wiremock::{Mock, MockServer, Request, Respond, ResponseTemplate};

/// Simulates hh.ru: rate-limits the very first request for page 0, then
/// serves two pages of one vacancy each.
struct HhResponder {
    page0_attempts: AtomicUsize,
}

impl Respond for HhResponder {
    fn respond(&self, request: &Request) -> ResponseTemplate {
        let page = request
            .url
            .query_pairs()
            .find(|(k, _)| k == "page")
            .map(|(_, v)| v.into_owned())
            .unwrap_or_default();

        match page.as_str() {
            "0" => {
                if self.page0_attempts.fetch_add(1, Ordering::SeqCst) == 0 {
                    ResponseTemplate::new(429).insert_header("Retry-After", "1")
                } else {
                    ResponseTemplate::new(200).set_body_json(json!({
                        "items": [{"id": "v1", "name": "Rust developer"}],
                        "pages": 2,
                        "page": 0,
                    }))
                }
            }
            "1" => ResponseTemplate::new(200).set_body_json(json!({
                "items": [{"id": "v2", "name": "Senior Rust developer"}],
                "pages": 2,
                "page": 1,
            })),
            other => panic!("unexpected page requested: {other}"),
        }
    }
}

#[tokio::test]
async fn paginates_retries_rate_limits_and_maps_to_raw_vacancy() {
    let server = MockServer::start().await;

    Mock::given(method("GET"))
        .and(path("/vacancies"))
        .respond_with(HhResponder {
            page0_attempts: AtomicUsize::new(0),
        })
        .mount(&server)
        .await;

    let config = HhSourceConfig {
        text: Some("Rust".to_string()),
        per_page: 50,
        rate_limit_per_sec: 1000.0,
        ..Default::default()
    };
    let mut source =
        HhSource::with_base_url(config, format!("{}/vacancies", server.uri())).unwrap();

    let started = Instant::now();
    let page0 = source.fetch_next().await.unwrap();
    assert!(
        started.elapsed().as_millis() >= 900,
        "expected the Retry-After: 1 to be honored before the page-0 batch came back"
    );
    assert_eq!(page0.len(), 1);
    assert_eq!(page0[0].source, "hh");
    assert_eq!(page0[0].external_id, "v1");
    assert_eq!(page0[0].payload["name"], "Rust developer");

    let page1 = source.fetch_next().await.unwrap();
    assert_eq!(page1.len(), 1);
    assert_eq!(page1[0].external_id, "v2");

    let done = source.fetch_next().await.unwrap();
    assert!(done.is_empty(), "no more pages left after page 1 of 2");
}
