//! What was found, written out as one JSON object.

pub const FINDINGS_MAX: usize = 60;

#[derive(Clone, Copy)]
pub enum Severity {
    Bad,
    Warn,
    Info,
}

pub struct Finding {
    pub severity: Severity,
    pub code: &'static str,
    pub part: String,
    pub count: usize,
}

#[derive(Default)]
pub struct Report {
    pub kind: &'static str,
    pub findings: Vec<Finding>,
    pub more: usize,
    pub parts_total: usize,
    pub parts_whole: usize,
    pub recoverable: Vec<String>,
}

impl Report {
    pub fn add(&mut self, severity: Severity, code: &'static str, part: &str) {
        self.counted(severity, code, part, 0);
    }

    pub fn counted(&mut self, severity: Severity, code: &'static str, part: &str, count: usize) {
        if self.findings.len() >= FINDINGS_MAX {
            self.more += 1;
            return;
        }
        self.findings.push(Finding { severity, code, part: part.chars().take(120).collect(), count });
    }

    pub fn json(&self, size: usize) -> String {
        let mut out = format!("{{\"v\":1,\"kind\":{},\"size\":{size},\"findings\":[", quoted(self.kind));
        for (n, found) in self.findings.iter().enumerate() {
            if n > 0 {
                out.push(',');
            }
            let severity = match found.severity {
                Severity::Bad => "bad",
                Severity::Warn => "warn",
                Severity::Info => "info",
            };
            out.push_str(&format!("{{\"severity\":\"{severity}\",\"code\":{},\"part\":{},\"count\":{}}}",
                quoted(found.code), quoted(&found.part), found.count));
        }
        out.push_str(&format!("],\"more\":{},\"parts_total\":{},\"parts_whole\":{},\"recoverable\":[",
            self.more, self.parts_total, self.parts_whole));
        let names: Vec<String> = self.recoverable.iter().take(50).map(|n| quoted(n)).collect();
        out.push_str(&names.join(","));
        out.push_str("]}");
        out
    }
}

pub fn quoted(text: &str) -> String {
    let mut out = String::from("\"");
    for c in text.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            c if (c as u32) < 32 || c == '\u{7f}' => out.push_str(&format!("\\u{:04x}", c as u32)),
            // Characters that reorder or hide text are shown as a space.
            '\u{200b}'..='\u{200f}' | '\u{2028}'..='\u{202e}' | '\u{2060}'..='\u{2069}' | '\u{feff}' => out.push(' '),
            c => out.push(c),
        }
    }
    out.push('"');
    out
}
