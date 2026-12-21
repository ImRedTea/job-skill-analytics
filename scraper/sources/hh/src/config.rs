use std::time::Duration;

#[derive(Debug, Clone)]
pub struct HhSourceConfig {
    pub text: Option<String>,
    pub area: Option<String>,
    pub professional_role: Option<String>,
    pub per_page: u32,
    pub rate_limit_per_sec: f64,
}

impl HhSourceConfig {
    pub fn min_request_interval(&self) -> Duration {
        if self.rate_limit_per_sec <= 0.0 {
            Duration::ZERO
        } else {
            Duration::from_secs_f64(1.0 / self.rate_limit_per_sec)
        }
    }
}

impl Default for HhSourceConfig {
    fn default() -> Self {
        Self {
            text: None,
            area: None,
            professional_role: None,
            per_page: 100,
            rate_limit_per_sec: 5.0,
        }
    }
}
