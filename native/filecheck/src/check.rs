//! What can be wrong with a file, layer by layer: its real kind, its structure,
//! then what is inside.  Nothing in the file is ever run or followed.

use crate::report::{Report, Severity};
use crate::{cells, restore, xml, zip};

const OFFICE: [(&str, &str); 6] = [("xlsx", "xl/workbook.xml"), ("xlsm", "xl/workbook.xml"),
    ("docx", "word/document.xml"), ("docm", "word/document.xml"), ("pptx", "ppt/presentation.xml"),
    ("pptm", "ppt/presentation.xml")];
const TEXT: [&str; 6] = ["csv", "txt", "log", "tsv", "json", "xml"];

fn kind_of(data: &[u8]) -> &'static str {
    match data {
        [b'P', b'K', 3, 4, ..] | [b'P', b'K', 5, 6, ..] => "zip",
        [0xd0, 0xcf, 0x11, 0xe0, 0xa1, 0xb1, 0x1a, 0xe1, ..] => "ole",
        [b'%', b'P', b'D', b'F', b'-', ..] => "pdf",
        [0x89, b'P', b'N', b'G', ..] => "png",
        [0xff, 0xd8, 0xff, ..] => "jpeg",
        [b'M', b'Z', ..] => "program",
        _ if data.iter().take(4096).all(|&b| b >= 32 || b == 9 || b == 10 || b == 13 || b == 12) => "text",
        _ => "unknown",
    }
}

fn contains(data: &[u8], wanted: &[u8]) -> bool {
    data.windows(wanted.len()).any(|w| w == wanted)
}

/// `extension` is what the file's name claims, lower case, without the dot.
pub fn run(data: &[u8], extension: &str) -> Report {
    let mut report = Report { kind: kind_of(data), ..Report::default() };
    if data.is_empty() {
        report.add(Severity::Bad, "empty_file", "");
        return report;
    }
    if data.iter().take(65536).all(|&b| b == 0) {
        report.add(Severity::Bad, "all_zero", "");
        return report;
    }
    let office = OFFICE.iter().find(|(name, _)| *name == extension);
    let expected = if office.is_some() || extension == "zip" {
        "zip"
    } else if matches!(extension, "xls" | "doc" | "ppt" | "msg") {
        "ole"
    } else if extension == "pdf" {
        "pdf"
    } else if extension == "png" {
        "png"
    } else if matches!(extension, "jpg" | "jpeg") {
        "jpeg"
    } else if TEXT.contains(&extension) {
        "text"
    } else {
        ""
    };
    if report.kind == "program" && expected != "" {
        report.add(Severity::Bad, "program_in_disguise", "");
        return report;
    }
    if report.kind == "ole" && office.is_some() {
        // A password-protected Office file is wrapped in this older container.
        report.add(Severity::Warn, "password_or_old_format", "");
        return report;
    }
    if !expected.is_empty() && expected != "text" && report.kind != expected {
        report.add(Severity::Bad, "wrong_kind", report.kind);
    }
    match report.kind {
        "zip" => archive(data, office.map(|(_, main)| *main), &mut report),
        "pdf" => pdf(data, &mut report),
        "ole" => report.add(Severity::Info, "old_format", ""),
        "png" if !contains(&data[data.len().saturating_sub(16)..], b"IEND") => {
            report.add(Severity::Bad, "cut_short", "");
        }
        "jpeg" if !contains(&data[data.len().saturating_sub(64)..], &[0xff, 0xd9]) => {
            report.add(Severity::Warn, "cut_short", "");
        }
        _ if expected == "text" => text(data, extension, &mut report),
        _ => {}
    }
    report
}

fn part_code(problem: zip::Part) -> (Severity, &'static str) {
    match problem {
        zip::Part::Truncated => (Severity::Bad, "part_cut_short"),
        zip::Part::Damaged => (Severity::Bad, "part_damaged"),
        zip::Part::BadChecksum => (Severity::Bad, "part_checksum"),
        zip::Part::TooLarge => (Severity::Warn, "part_too_large"),
        zip::Part::Encrypted => (Severity::Warn, "part_encrypted"),
        zip::Part::Unsupported => (Severity::Warn, "part_unsupported"),
    }
}

/// The path a relationship points to, from the folder that holds the .rels file.
fn target_path(rels: &str, target: &str) -> String {
    let mut parts: Vec<&str> = Vec::new();
    if !target.starts_with('/') {
        let folder = rels.rsplit_once("_rels/").map_or("", |(folder, _)| folder);
        parts.extend(folder.split('/').filter(|p| !p.is_empty()));
    }
    for piece in target.split(['#', '?']).next().unwrap_or("").split('/') {
        match piece {
            "" | "." => {}
            ".." => {
                parts.pop();
            }
            other => parts.push(other),
        }
    }
    parts.join("/")
}

fn archive(data: &[u8], main: Option<&str>, report: &mut Report) {
    let (entries, complete) = match zip::directory(data) {
        Some(entries) => (entries, true),
        None => {
            report.add(Severity::Bad, "contents_table_missing", "");
            (zip::from_the_start(data), false)
        }
    };
    report.parts_total = entries.len();
    if entries.is_empty() {
        report.add(Severity::Bad, "no_parts", "");
        return;
    }
    let names: std::collections::HashSet<&str> = entries.iter().map(|e| e.name.as_str()).collect();
    let mut budget = zip::TOTAL_MAX;
    let (mut external, mut missing_refs) = (0usize, 0usize);
    for entry in &entries {
        if entry.name.ends_with('/') {
            report.parts_whole += 1;
            continue;
        }
        if entry.name.starts_with('/') || entry.name.split(['/', '\\']).any(|p| p == "..") {
            report.add(Severity::Bad, "path_escapes", &entry.name);
            continue;
        }
        let content = match zip::read(data, entry, &mut budget) {
            Ok(content) => content,
            Err(problem) => {
                let (severity, code) = part_code(problem);
                report.add(severity, code, &entry.name);
                continue;
            }
        };
        let lower = entry.name.to_ascii_lowercase();
        let is_rels = lower.ends_with(".rels");
        let mut whole = true;
        if main.is_some() && (lower.ends_with(".xml") || is_rels) {
            let mut broken_refs = Vec::new();
            let checked = xml::check(&content, &mut |tag, attributes| {
                if !is_rels || !tag.ends_with("Relationship") {
                    return;
                }
                let value = |wanted: &str| attributes.iter().find(|(k, _)| *k == wanted).map(|(_, v)| *v);
                if value("TargetMode") == Some("External") {
                    external += 1;
                } else if let Some(target) = value("Target") {
                    if !target.starts_with('#') && !target.contains('%') && !target.contains('&') {
                        broken_refs.push(target_path(&entry.name, target));
                    }
                }
            });
            if let Err(problem) = checked {
                whole = false;
                report.add(Severity::Bad, match problem {
                    xml::Problem::Broken => "xml_broken",
                    xml::Problem::Doctype => "xml_doctype",
                    xml::Problem::NotUtf8 => "xml_encoding",
                }, &entry.name);
            }
            for wanted in broken_refs {
                if !wanted.is_empty() && wanted != "NULL" && !names.contains(wanted.as_str()) {
                    let needed = wanted.starts_with("xl/worksheets/") || wanted == "xl/sharedStrings.xml" || wanted == "xl/styles.xml";
                    report.add(if needed { Severity::Bad } else { Severity::Warn }, "reference_missing", &wanted);
                }
            }
            if lower.starts_with("xl/worksheets/") && whole {
                missing_refs += content.windows(5).filter(|w| *w == b"#REF!").count();
                if let Some((found, _, _)) = std::str::from_utf8(&content).ok().and_then(restore::proposals) {
                    for (kind, code) in [(restore::Kind::Typed, "formula_typed_over"), (restore::Kind::Empty, "formula_cleared"),
                                         (restore::Kind::Edge, "formula_maybe_typed_over")] {
                        let places: Vec<&restore::Proposal> = found.iter().filter(|p| p.kind == kind).collect();
                        if places.is_empty() {
                            continue;
                        }
                        let shown: Vec<String> = places.iter().take(8).map(|p| cells::name(p.column, p.row)).collect();
                        let more = if places.len() > shown.len() { " ..." } else { "" };
                        report.counted(Severity::Warn, code, &format!("{} {}{more}", entry.name, shown.join(" ")), places.len());
                    }
                }
            }
        }
        if whole {
            report.parts_whole += 1;
            if lower.starts_with("xl/worksheets/sheet") || lower == "xl/sharedstrings.xml" || lower == "word/document.xml"
                || lower.starts_with("ppt/slides/slide") {
                report.recoverable.push(entry.name.clone());
            }
        }
        if lower.ends_with("vbaproject.bin") {
            report.add(Severity::Warn, "has_macros", &entry.name);
        }
    }
    if let Some(main) = main {
        for needed in ["[Content_Types].xml", "_rels/.rels", main] {
            if !names.contains(needed) {
                // Without the table of contents the part may only not have been reached.
                report.add(Severity::Bad, if complete { "part_missing" } else { "part_not_found" }, needed);
            }
        }
        if external > 0 {
            report.counted(Severity::Warn, "external_links", "", external);
        }
        if missing_refs > 0 {
            report.counted(Severity::Warn, "formula_ref_errors", "", missing_refs);
        }
    }
    // Only worth saying when something is wrong.
    if report.findings.iter().all(|f| !matches!(f.severity, Severity::Bad)) {
        report.recoverable.clear();
    }
}

fn pdf(data: &[u8], report: &mut Report) {
    if !contains(&data[data.len().saturating_sub(2048)..], b"%%EOF") {
        report.add(Severity::Bad, "cut_short", "");
    }
    if contains(data, b"/Encrypt") {
        report.add(Severity::Warn, "password_protected", "");
    }
    if contains(data, b"/JavaScript") || contains(data, b"/Launch") {
        report.add(Severity::Warn, "pdf_active_content", "");
    }
}

fn text(data: &[u8], extension: &str, report: &mut Report) {
    if matches!(data, [0xff, 0xfe, ..] | [0xfe, 0xff, ..]) {
        report.add(Severity::Info, "encoding_utf16", "");
        return;
    }
    if contains(data, &[0]) {
        report.add(Severity::Bad, "binary_inside_text", "");
        return;
    }
    let bom = data.starts_with(&[0xef, 0xbb, 0xbf]);
    let body = if bom { &data[3..] } else { data };
    match std::str::from_utf8(body) {
        Ok(_) if bom => report.add(Severity::Info, "encoding_utf8_bom", ""),
        Ok(_) if body.is_ascii() => {}
        Ok(_) => {
            report.add(Severity::Info, "encoding_utf8", "");
            if extension == "csv" {
                report.add(Severity::Warn, "csv_needs_bom_for_excel", "");
            }
        }
        Err(_) => {
            // Thai Windows text: the bytes above 0x7f fall where Thai letters are.
            let high: Vec<u8> = body.iter().copied().filter(|&b| b >= 0x80).collect();
            let thai = high.iter().filter(|&&b| (0xa1..=0xda).contains(&b) || (0xdf..=0xfb).contains(&b)).count();
            if thai * 10 >= high.len() * 9 {
                report.add(Severity::Info, "encoding_thai_windows", "");
            } else {
                report.add(Severity::Warn, "encoding_unknown", "");
            }
        }
    }
    if extension == "csv" {
        csv(body, report);
    }
}

fn csv(body: &[u8], report: &mut Report) {
    let first: &[u8] = body.split(|&b| b == b'\n').next().unwrap_or(b"");
    let delimiter = [b',', b';', b'\t'].into_iter().max_by_key(|d| first.iter().filter(|&b| b == d).count()).unwrap_or(b',');
    let (mut quoted, mut fields, mut expected, mut odd, mut any) = (false, 1usize, 0usize, 0usize, false);
    for &byte in body.iter().chain(b"\n") {
        match byte {
            b'"' => {
                quoted = !quoted;
                any = true;
            }
            b if b == delimiter && !quoted => {
                fields += 1;
                any = true;
            }
            b'\n' if !quoted => {
                if any {
                    if expected == 0 {
                        expected = fields;
                    } else if fields != expected {
                        odd += 1;
                    }
                }
                fields = 1;
                any = false;
            }
            b'\r' => {}
            _ => any = true,
        }
    }
    if quoted {
        report.add(Severity::Bad, "csv_open_quote", "");
    }
    if odd > 0 {
        report.counted(Severity::Warn, "csv_uneven_rows", "", odd);
    }
}
