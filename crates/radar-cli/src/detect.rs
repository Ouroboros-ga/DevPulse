use radar_core::{
    models::MetricTick,
    stutter::{slow_ms, SLOW_MS},
};
use std::collections::VecDeque;

pub fn millis(t: &MetricTick) -> i64 {
    chrono::DateTime::parse_from_rfc3339(&t.ts).map_or(0, |d| d.timestamp_millis())
}

#[derive(Clone)]
pub struct Segment {
    pub start: String,
    pub end: String,
    pub last: i64,
    pub peak: MetricTick,
    pub count: usize,
    pub ambiguous: usize,
}
impl Segment {
    fn new(t: &MetricTick) -> Self {
        Self {
            start: t.ts.clone(),
            end: t.ts.clone(),
            last: millis(t),
            peak: t.clone(),
            count: 0,
            ambiguous: 0,
        }
    }
}

#[derive(Default)]
pub struct Detector {
    pub ui: Option<Segment>,
    pub pressure: Option<Segment>,
    history: VecDeque<(i64, f64)>,
    pressure_since: Option<i64>,
    pub gaps: usize,
    previous: Option<i64>,
}

impl Detector {
    // Rolling segments use wall-clock timestamps, not a fixed count of samples.
    pub fn step(&mut self, t: &mut MetricTick, threshold: f32) -> [Option<Segment>; 2] {
        let now = millis(t);
        let gap = self
            .previous
            .is_some_and(|prev| !(0..=10_000).contains(&(now - prev)));
        self.previous = Some(now);
        if gap {
            self.gaps += 1;
            self.history.clear();
            self.pressure_since = None;
        }
        while self.history.front().is_some_and(|x| now - x.0 > 30_000) {
            self.history.pop_front();
        }
        if t.metrics.commit_limit_gb > 0. {
            let gb = t.metrics.commit_used_gb;
            self.history.push_back((now, gb));
            t.commit_growth_mb_s = self.history.front().and_then(|(at, base)| {
                (now - *at >= 5000).then(|| (gb - base) * 1_024_000. / (now - *at) as f64)
            });
        }
        let high = t.pressure_score.is_some_and(|v| v >= threshold);
        if !high {
            self.pressure_since = None;
        }
        t.pressure_secs =
            high.then(|| (now - *self.pressure_since.get_or_insert(now)) as f64 / 1000.);
        let slow = slow_ms(t).is_some_and(|v| v >= SLOW_MS);
        let mut done = [None, None];
        for (i, (slot, hit)) in [(&mut self.ui, slow), (&mut self.pressure, high)]
            .into_iter()
            .enumerate()
        {
            if slot.as_ref().is_some_and(|g| {
                gap || now - g.last > 15_000
                    || (i == 0 && hit && g.peak.metrics.fg_pid != t.metrics.fg_pid)
            }) {
                done[i] = slot.take();
            }
            if !hit {
                continue;
            }
            let g = slot.get_or_insert_with(|| Segment::new(t));
            g.count += 1;
            if t.metrics.fg_probe.is_none() && t.metrics.fg_ui_latency_ms == Some(250.) {
                g.ambiguous += 1;
            }
            g.end = t.ts.clone();
            g.last = now;
            let rank = |x: &MetricTick| {
                if i == 0 {
                    slow_ms(x).unwrap_or(0.)
                } else {
                    x.pressure_score.unwrap_or(0.) as f64
                }
            };
            if rank(t) > rank(&g.peak) {
                g.peak = t.clone();
            }
        }
        done
    }
    pub fn finish(&mut self) -> [Option<Segment>; 2] {
        [self.ui.take(), self.pressure.take()]
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use radar_core::stutter::assess;
    fn tick(sec: u32, lat: f64) -> MetricTick {
        let mut t = MetricTick {
            ts: format!("2026-12-27T12:00:{sec:02}Z"),
            ..Default::default()
        };
        t.metrics.fg_ui_latency_ms = Some(lat);
        t.metrics.fg_pid = Some(1);
        t.metrics.commit_limit_gb = 40.;
        t.metrics.commit_used_gb = 34.;
        t.metrics.commit_pct = 85.;
        assess(&mut t, 0);
        t
    }
    #[test]
    fn pressure_is_not_a_slow_window() {
        let mut t = tick(0, 0.24);
        t.metrics.cpu_total_pct = 96.;
        assess(&mut t, 0);
        let mut d = Detector::default();
        d.step(&mut t, 28.);
        assert!(d.ui.is_none() && d.pressure.is_some());
    }
    #[test]
    fn slow_keeps_later_peak_and_respects_pid() {
        let mut d = Detector::default();
        d.step(&mut tick(0, 50.), 28.);
        d.step(&mut tick(8, 220.), 28.);
        let mut next = tick(9, 80.);
        next.metrics.fg_pid = Some(2);
        let [Some(s), None] = d.step(&mut next, 28.) else {
            panic!()
        };
        assert_eq!(s.count, 2);
        assert_eq!(slow_ms(&s.peak), Some(220.));
        assert_eq!(d.ui.as_ref().unwrap().count, 1);
    }
    #[test]
    fn missing_and_failed_probe_never_score_as_timeout() {
        let mut t = tick(0, 250.);
        for kind in ["failed", "no_window", "timeout"] {
            t.metrics.fg_probe = Some(kind.into());
            t.metrics.fg_ui_latency_ms = None;
            assess(&mut t, 0);
            assert_eq!(t.interaction_score.is_some(), kind == "timeout");
        }
    }
    #[test]
    fn gap_and_growth() {
        let mut d = Detector::default();
        d.step(&mut tick(0, 60.), 28.);
        let mut t = tick(6, 70.);
        t.metrics.commit_used_gb += 1.;
        d.step(&mut t, 28.);
        assert!(t.commit_growth_mb_s.unwrap() > 170.);
        let mut after = tick(18, 70.);
        assert!(d.step(&mut after, 28.)[0].is_some());
        assert!(after.commit_growth_mb_s.is_none());
    }
}
