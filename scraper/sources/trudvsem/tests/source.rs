use scraper_core::{Source, SourceError};
use serde_json::json;
use source_trudvsem::{TrudvsemSource, TrudvsemSourceConfig};
use wiremock::matchers::{method, path, query_param};
use wiremock::{Mock, MockServer, ResponseTemplate};

fn config() -> TrudvsemSourceConfig {
    TrudvsemSourceConfig {
        text: Some("Rust developer".into()),
        limit: 2,
        rate_limit_per_sec: 1000.0,
        ..Default::default()
    }
}

#[tokio::test]
async fn pagination_filters_payload_and_restart_identity() {
    let server = MockServer::start().await;
    for (page, ids) in [(0, vec!["a", "b"]), (1, vec!["c"])] {
        Mock::given(method("GET")).and(path("/vacancies/region/77"))
            .and(query_param("offset", page.to_string())).and(query_param("limit", "2"))
            .and(query_param("text", "Rust developer"))
            .respond_with(ResponseTemplate::new(200).set_body_json(json!({
                "status": "200", "meta": {"total": "3"}, "results": {"vacancies":
                    ids.iter().map(|id| json!({"vacancy": {"id": id, "job-name": "Rust", "extra": [1,2]}})).collect::<Vec<_>>()}
            }))).expect(if page == 0 { 2 } else { 1 }).mount(&server).await;
    }
    let cfg = TrudvsemSourceConfig {
        region: Some("77".into()),
        ..config()
    };
    let url = format!("{}/vacancies", server.uri());
    let mut source = TrudvsemSource::with_base_url(cfg.clone(), &url).unwrap();
    let first = source.fetch_next().await.unwrap();
    assert_eq!(first.len(), 2);
    assert_eq!(first[0].source, "trudvsem");
    assert_eq!(first[0].external_id, "a");
    assert_eq!(
        first[0].payload,
        json!({"id": "a", "job-name": "Rust", "extra": [1,2]})
    );
    assert_eq!(source.fetch_next().await.unwrap()[0].external_id, "c");
    assert!(source.fetch_next().await.unwrap().is_empty());
    let mut restarted = TrudvsemSource::with_base_url(cfg, url).unwrap();
    assert_eq!(
        restarted.fetch_next().await.unwrap()[0].external_id,
        first[0].external_id
    );
}

#[tokio::test]
async fn retries_rate_limits_and_api_errors_on_same_page() {
    let server = MockServer::start().await;
    Mock::given(query_param("offset", "0"))
        .respond_with(
            ResponseTemplate::new(200).set_body_json(
                json!({"status":"200", "meta":{"total":0}, "results":{"vacancies":[]}}),
            ),
        )
        .expect(1)
        .mount(&server)
        .await;
    Mock::given(query_param("offset", "0"))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({"status":"500"})))
        .with_priority(2)
        .up_to_n_times(1)
        .expect(1)
        .mount(&server)
        .await;
    Mock::given(query_param("offset", "0"))
        .respond_with(ResponseTemplate::new(429).insert_header("Retry-After", "0"))
        .with_priority(1)
        .up_to_n_times(1)
        .expect(1)
        .mount(&server)
        .await;
    let mut source = TrudvsemSource::with_base_url(config(), server.uri()).unwrap();
    assert!(source.fetch_next().await.unwrap().is_empty());
    assert!(source.fetch_next().await.unwrap().is_empty());
}

#[tokio::test]
async fn permanent_errors_do_not_advance_page_or_drop_invalid_items() {
    for response in [ResponseTemplate::new(403), ResponseTemplate::new(200).set_body_json(json!({
        "status":200,"meta":{"total":1},"results":{"vacancies":[{"vacancy":{"job-name":"missing id"}}]}
    })), ResponseTemplate::new(200).set_body_string("not json")] {
        let server = MockServer::start().await;
        Mock::given(query_param("offset", "0")).respond_with(response).expect(2).mount(&server).await;
        let mut source = TrudvsemSource::with_base_url(config(), server.uri()).unwrap();
        for _ in 0..2 { assert!(matches!(source.fetch_next().await, Err(SourceError::Permanent(_)))); }
    }
}

#[tokio::test]
async fn transient_errors_have_bounded_retries() {
    let server = MockServer::start().await;
    Mock::given(query_param("offset", "0"))
        .respond_with(ResponseTemplate::new(503).insert_header("Retry-After", "0"))
        .expect(4)
        .mount(&server)
        .await;
    let mut source = TrudvsemSource::with_base_url(config(), server.uri()).unwrap();
    assert!(matches!(
        source.fetch_next().await,
        Err(SourceError::Transient(_))
    ));
}

#[test]
fn validates_config() {
    for limit in [0, 101] {
        assert!(TrudvsemSource::new(TrudvsemSourceConfig { limit, ..config() }).is_err());
    }
    for rate in [0.0, -1.0, f64::NAN, f64::INFINITY] {
        assert!(TrudvsemSource::new(TrudvsemSourceConfig {
            rate_limit_per_sec: rate,
            ..config()
        })
        .is_err());
    }
}

#[tokio::test]
#[ignore = "requires live API network access"]
async fn live_api_smoke() {
    let mut source = TrudvsemSource::new(TrudvsemSourceConfig {
        text: Some("Rust".into()),
        limit: 2,
        ..Default::default()
    })
    .unwrap();
    let mut ids = std::collections::HashSet::new();
    for _ in 0..3 {
        let batch = source.fetch_next().await.unwrap();
        if batch.is_empty() {
            return;
        }
        for vacancy in batch {
            assert_eq!(vacancy.source, "trudvsem");
            assert_eq!(vacancy.payload["id"], vacancy.external_id);
            assert!(ids.insert(vacancy.external_id), "pages must not overlap");
        }
    }
}
