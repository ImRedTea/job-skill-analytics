use super::*;
use wiremock::{
    matchers::{method, query_param},
    Mock, MockServer, ResponseTemplate,
};

fn feed(ids: impl Iterator<Item = u32>) -> String {
    let items = ids.map(|id| format!("<item><guid>{id}</guid><title>A &amp; B</title><author>Team</author><description><![CDATA[Skills: #C#, #C++, #Node.js.]]></description></item>")).collect::<String>();
    format!("<rss><channel>{items}</channel></rss>")
}

fn source(server: &MockServer) -> HabrSource {
    let mut source = HabrSource::new_rss(HabrSourceConfig {
        text: Some("Rust".into()),
        max_pages: Some(3),
        ..Default::default()
    })
    .unwrap();
    source.base_url = Url::parse(&server.uri()).unwrap();
    source.config.rate_limit_per_sec = 1000.0;
    source
}

#[tokio::test]
async fn pagination_and_restart() {
    let server = MockServer::start().await;
    for (page, ids) in [(1, 1..51), (2, 1..51), (3, 50..52)] {
        Mock::given(method("GET"))
            .and(wiremock::matchers::path("/vacancies/rss"))
            .and(query_param("q", "Rust"))
            .and(query_param("page", page.to_string()))
            .and(query_param("per_page", "50"))
            .respond_with(ResponseTemplate::new(200).set_body_string(feed(ids)))
            .expect(2)
            .mount(&server)
            .await;
    }
    for _ in 0..2 {
        let mut src = source(&server);
        let first = src.fetch_next().await.unwrap();
        assert_eq!(first.len(), 50);
        assert_eq!(first[0].source, "habr_rss");
        assert_eq!(first[0].payload["title"], "A & B");
        assert_eq!(first[0].payload["skills"], json!(["C#", "C++", "Node.js"]));
        let next = src.fetch_next().await.unwrap();
        assert_eq!(next.len(), 1);
        assert_eq!(next[0].external_id, "51");
        assert!(src.fetch_next().await.unwrap().is_empty());
    }
}

#[tokio::test]
async fn bounded_retries_leave_page_unchanged() {
    let server = MockServer::start().await;
    Mock::given(query_param("page", "1"))
        .respond_with(ResponseTemplate::new(429).insert_header("Retry-After", "0"))
        .up_to_n_times(4)
        .with_priority(1)
        .expect(4)
        .mount(&server)
        .await;
    Mock::given(query_param("page", "1"))
        .respond_with(ResponseTemplate::new(200).set_body_string(feed(1..2)))
        .expect(1)
        .mount(&server)
        .await;
    let mut src = source(&server);
    assert!(matches!(
        src.fetch_next().await,
        Err(SourceError::Transient(_))
    ));
    assert_eq!(src.fetch_next().await.unwrap().len(), 1);
    assert!(src.fetch_next().await.unwrap().is_empty());
}

#[test]
fn rejects_bad_input() {
    assert!(HabrSource::new_rss(HabrSourceConfig {
        max_pages: Some(0),
        ..Default::default()
    })
    .is_err());
    assert!(HabrSource::new_rss(HabrSourceConfig {
        rate_limit_per_sec: 0.0,
        ..Default::default()
    })
    .is_err());
    for doc in [
        "<html/>",
        "<rss/>",
        "<rss><channel><item/></channel></rss>",
        "<rss>",
    ] {
        assert!(parse_feed(doc).is_err());
    }
}

#[tokio::test]
#[ignore = "requires network access to Habr RSS"]
async fn live_rss() {
    let mut src = HabrSource::new_rss(HabrSourceConfig {
        rate_limit_per_sec: 0.5,
        ..Default::default()
    })
    .unwrap();
    let mut ids = HashSet::new();
    for _ in 0..2 {
        let rows = src.fetch_next().await.unwrap();
        assert!(!rows.is_empty());
        eprintln!(
            "{} vacancies, {} with skills",
            rows.len(),
            rows.iter()
                .filter(|v| !v.payload["skills"].as_array().unwrap().is_empty())
                .count()
        );
        for v in rows {
            assert_eq!(v.payload["guid"], v.external_id);
            assert!(ids.insert(v.external_id));
        }
    }
    assert!(src.fetch_next().await.unwrap().is_empty());
}

#[tokio::test]
async fn server_failure_recovers_and_page_cap_stops_fetching() {
    let server = MockServer::start().await;
    Mock::given(query_param("page", "1"))
        .respond_with(ResponseTemplate::new(503).insert_header("Retry-After", "0"))
        .with_priority(1)
        .up_to_n_times(1)
        .expect(1)
        .mount(&server)
        .await;
    Mock::given(query_param("page", "1"))
        .respond_with(ResponseTemplate::new(200).set_body_string(feed(1..51)))
        .expect(1)
        .mount(&server)
        .await;
    let mut src = source(&server);
    src.config.max_pages = Some(1);
    assert_eq!(src.fetch_next().await.unwrap().len(), PAGE_SIZE);
    assert!(src.fetch_next().await.unwrap().is_empty());
}
