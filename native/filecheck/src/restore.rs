//! Putting back a formula that was typed over or cleared, as a new file.
//!
//! `propose`: for each place where a formula looks lost (see cells.rs), the formula its
//! neighbours agree on, moved to that cell.  `apply`: write a new xlsx where the chosen
//! cells hold those formulas.  The original is never changed; nothing is run.  A formula is
//! offered only when the nearest formula on each side gives the same formula for the cell
//! (kind "typed" for a value, "empty" for a cleared cell); a plain number right next to a
//! run of three or more formulas that all agree is offered on that evidence alone (kind
//! "edge").  The formula is always worked out again here: the caller says which cells,
//! never what to write.

use std::collections::HashMap;

use crate::cells::{self, Dir};
use crate::inflate::crc32;
use crate::report::quoted;
use crate::zip::{self, Entry};

pub const PROPOSALS_MAX: usize = 200;
const SHEETS_MAX: usize = 64;
const COLUMN_MAX: i64 = 16_384;
const ROW_MAX: i64 = 1_048_576;
const OUTPUT_MAX: usize = 64 * 1024 * 1024;
const REACH: u32 = 70;               // cells to look along a line for the formula on each side

// ── cells with their text ──────────────────────────────────────────────────

pub struct Formula {
    text: String,
    shared: Option<String>,          // the si of a shared formula
    plain: bool,                     // not an array or table formula
}

pub struct Cell {
    pub column: u32,
    pub row: u32,
    formula: Option<Formula>,
    value: bool,                     // holds a value (and no formula)
    plain: bool,                     // ... of a kind that may be replaced: number, text
    number: bool,                    // ... a plain number
}

fn unescape(text: &str) -> Option<String> {
    if !text.contains('&') {
        return Some(text.to_string());
    }
    if text.contains("&#") {
        return None;
    }
    Some(text.replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", "\"").replace("&apos;", "'").replace("&amp;", "&"))
}

fn escape(text: &str) -> String {
    text.replace('&', "&amp;").replace('<', "&lt;").replace('>', "&gt;")
}

/// The end of the start tag that begins at `start` (the index of its '>'), not fooled by a '>'
/// inside a quoted value.
fn tag_end(text: &str, start: usize) -> Option<usize> {
    let mut quote = false;
    text[start..].bytes().position(|b| match b {
        b'"' => {
            quote = !quote;
            false
        }
        b'>' => !quote,
        _ => false,
    }).map(|i| start + i)
}

pub fn cells_of(sheet: &str) -> Option<Vec<Cell>> {
    let mut found = Vec::new();
    let mut from = 0usize;
    while let Some(at) = sheet[from..].find("<c ") {
        let start = from + at;
        let end_of_tag = tag_end(sheet, start)?;
        let tag = &sheet[start..=end_of_tag];
        if tag.ends_with("/>") {
            from = end_of_tag + 1;
            continue;
        }
        let after = &sheet[end_of_tag + 1..];
        let close = after.find("</c>")?;
        let body = &after[..close];
        from = end_of_tag + 1 + close + 4;
        let reference = cells::attribute(tag, "r")?;
        let (column, row) = cells::place(reference)?;
        let kind = cells::attribute(tag, "t").unwrap_or("");
        let has_f = body.find("<f").is_some_and(|i| matches!(body.as_bytes().get(i + 2), Some(b'>' | b' ' | b'/')));
        let formula = if has_f {
            let i = body.find("<f")?;
            let f_rest = &body[i..];
            let f_tag_end = f_rest.find('>')?;
            let f_tag = &f_rest[..=f_tag_end];
            let text = if f_tag.ends_with("/>") {
                String::new()
            } else {
                let inner = &f_rest[f_tag_end + 1..];
                unescape(&inner[..inner.find("</f>")?])?
            };
            let f_kind = cells::attribute(f_tag, "t").unwrap_or("normal");
            Some(Formula {
                text,
                shared: (f_kind == "shared").then(|| cells::attribute(f_tag, "si").unwrap_or("").to_string()),
                plain: matches!(f_kind, "normal" | "shared"),
            })
        } else {
            None
        };
        let value = !has_f && (body.contains("<v>") || body.contains("<v ") || body.contains("<is>"));
        found.push(Cell {
            column, row, formula, value,
            plain: value && matches!(kind, "" | "n" | "s" | "str" | "inlineStr"),
            number: value && (kind.is_empty() || kind == "n"),
        });
        if found.len() > cells::CELLS_MAX {
            return None;
        }
    }
    Some(found)
}

fn merged_areas(sheet: &str) -> Vec<(u32, u32, u32, u32)> {
    let mut found = Vec::new();
    for piece in sheet.split("<mergeCell ").skip(1) {
        let probe = format!(" {}", piece.split('>').next().unwrap_or(""));
        let Some(area) = cells::attribute(&probe, "ref") else { continue };
        let (first, last) = area.split_once(':').unwrap_or((area, area));
        if let (Some((c1, r1)), Some((c2, r2))) = (cells::place(first), cells::place(last)) {
            found.push((c1, r1, c2, r2));
        }
    }
    found
}

// ── moving a formula ───────────────────────────────────────────────────────

fn word_end(bytes: &[u8], mut at: usize) -> usize {
    while at < bytes.len() && (bytes[at].is_ascii_alphanumeric() || matches!(bytes[at], b'_' | b'$' | b'.')) {
        at += 1;
    }
    at
}

fn is_bare_columns(word: &str) -> bool {
    let w = word.strip_prefix('$').unwrap_or(word);
    (1..=3).contains(&w.len()) && w.bytes().all(|b| b.is_ascii_uppercase())
}

fn is_bare_rows(word: &str) -> bool {
    let w = word.strip_prefix('$').unwrap_or(word);
    !w.is_empty() && w.len() <= 7 && w.bytes().all(|b| b.is_ascii_digit())
}

/// "$B$7" -> shifted.  None when it is not a cell reference; Some(None) when it leaves the sheet.
fn shift_word(word: &str, columns: i64, rows: i64) -> Option<Option<String>> {
    let b = word.as_bytes();
    let mut i = 0;
    let column_fixed = b.first() == Some(&b'$');
    if column_fixed {
        i += 1;
    }
    let letters = b[i..].iter().take_while(|c| c.is_ascii_uppercase()).count();
    if !(1..=3).contains(&letters) {
        return None;
    }
    let letters_at = i;
    i += letters;
    let row_fixed = b.get(i) == Some(&b'$');
    if row_fixed {
        i += 1;
    }
    let digits = &word[i..];
    if digits.is_empty() || digits.len() > 7 || !digits.bytes().all(|c| c.is_ascii_digit()) || digits.starts_with('0') {
        return None;
    }
    let column = word[letters_at..letters_at + letters].bytes().fold(0i64, |sum, c| sum * 26 + i64::from(c - b'A' + 1));
    let row: i64 = digits.parse().ok()?;
    let (column, row) = (if column_fixed { column } else { column + columns }, if row_fixed { row } else { row + rows });
    if !(1..=COLUMN_MAX).contains(&column) || !(1..=ROW_MAX).contains(&row) {
        return Some(None);
    }
    Some(Some(format!("{}{}{}{}", if column_fixed { "$" } else { "" }, cells::column_letters(column as u32),
                      if row_fixed { "$" } else { "" }, row)))
}

/// The end (one past the closing bracket) of a table reference that starts at `at`, if it is whole.
fn bracket_end(formula: &str, at: usize) -> Option<usize> {
    let mut depth = 0i32;
    for (i, c) in formula[at..].char_indices() {
        match c {
            '[' => depth += 1,
            ']' => {
                depth -= 1;
                if depth == 0 {
                    return Some(at + i + 1);
                }
            }
            _ if depth > 3 => return None,
            _ => {}
        }
        if depth > 3 {
            return None;
        }
    }
    None
}

/// The formula as it reads one cell further along: relative references move.  A reference
/// to a table by name ("Lines[[#This Row],[Qty]]") is by name, so it does not move.
/// None when the formula has something this does not handle.
pub fn shift(formula: &str, columns: i64, rows: i64) -> Option<String> {
    let bytes = formula.as_bytes();
    let mut out = String::with_capacity(formula.len());
    let mut at = 0usize;
    while at < bytes.len() {
        let c = bytes[at];
        match c {
            b'"' | b'\'' => {                                   // a text, or a sheet name in quotes
                let mut end = at + 1;
                loop {
                    let close = formula[end..].find(c as char)? + end;
                    if bytes.get(close + 1) == Some(&c) {
                        end = close + 2;
                    } else {
                        end = close + 1;
                        break;
                    }
                }
                out.push_str(&formula[at..end]);
                at = end;
            }
            b'[' => {
                let end = bracket_end(formula, at)?;
                let inner = &formula[at + 1..end - 1];
                if inner.bytes().all(|b| b.is_ascii_digit()) {  // [1]: another workbook
                    return None;
                }
                out.push_str(&formula[at..end]);
                at = end;
            }
            b'#' | b'@' => return None,                          // error values, implicit intersection
            c if c.is_ascii_alphanumeric() || c == b'_' || c == b'$' || c == b'.' => {
                let end = word_end(bytes, at);
                let word = &formula[at..end];
                let next = bytes.get(end).copied();
                if next == Some(b'(') || next == Some(b'!') || next == Some(b'[') {
                    out.push_str(word);                         // a function, a sheet name, a table name
                    at = end;
                    continue;
                }
                if next == Some(b':') && shift_word(word, 0, 0).is_none() && (is_bare_columns(word) || is_bare_rows(word)) {
                    // A whole column or row (A:A, 1:1) is fine as long as it does not move.
                    let right = word_end(bytes, end + 1);
                    let other = &formula[end + 1..right];
                    let by_column = is_bare_columns(word) && is_bare_columns(other);
                    let by_row = is_bare_rows(word) && is_bare_rows(other);
                    if !((by_column && columns == 0) || (by_row && rows == 0)) {
                        return None;
                    }
                    out.push_str(&formula[at..right]);
                    at = right;
                    continue;
                }
                match shift_word(word, columns, rows) {
                    Some(Some(moved)) => out.push_str(&moved),
                    Some(None) => return None,
                    None => out.push_str(word),
                }
                at = end;
            }
            _ => {
                let width = formula[at..].chars().next()?.len_utf8();
                out.push_str(&formula[at..at + width]);
                at += width;
            }
        }
    }
    Some(out)
}

// ── what each cell's formula is ────────────────────────────────────────────

pub fn formula_at(all: &[Cell], index: usize) -> Option<String> {
    let cell = &all[index];
    let f = cell.formula.as_ref().filter(|f| f.plain)?;
    if !f.text.is_empty() {
        return Some(f.text.clone());
    }
    let si = f.shared.as_ref()?;
    let master = all.iter().find(|m| m.formula.as_ref().is_some_and(|g| g.shared.as_ref() == Some(si) && !g.text.is_empty()))?;
    let text = &master.formula.as_ref()?.text;
    shift(text, i64::from(cell.column) - i64::from(master.column), i64::from(cell.row) - i64::from(master.row))
}

#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Kind {
    Typed,                           // a value between formulas that agree
    Empty,                           // nothing between formulas that agree
    Edge,                            // a number next to a run of formulas that agree
}

impl Kind {
    pub fn name(self) -> &'static str {
        match self {
            Kind::Typed => "typed",
            Kind::Empty => "empty",
            Kind::Edge => "edge",
        }
    }
}

pub struct Proposal {
    pub column: u32,
    pub row: u32,
    pub formula: String,
    pub kind: Kind,
}

pub struct Skipped {
    pub column: u32,
    pub row: u32,
    pub why: &'static str,
}

fn step(dir: Dir) -> (i64, i64) {
    if dir == Dir::Column { (0, 1) } else { (1, 0) }
}

/// For every place in one sheet where a formula seems to be lost.
pub fn proposals(sheet: &str) -> Option<(Vec<Proposal>, Vec<Skipped>, Vec<Cell>)> {
    let all = cells_of(sheet)?;
    let index: HashMap<(u32, u32), usize> = all.iter().enumerate().map(|(i, c)| ((c.column, c.row), i)).collect();
    let marks: Vec<(u32, u32, bool)> = all.iter().filter(|c| c.formula.is_some() || c.value)
        .map(|c| (c.column, c.row, c.formula.is_some())).collect();
    let mut wanted: Vec<(u32, u32, Dir, Kind)> = cells::holes(&marks).into_iter().map(|(c, r, d)| (c, r, d, Kind::Typed)).collect();
    // An empty place is a lost formula only when something else in its row (or column, along a row) is
    // there: a whole blank row or column is a separator.
    let rows_used: std::collections::HashSet<u32> = marks.iter().map(|m| m.1).collect();
    let columns_used: std::collections::HashSet<u32> = marks.iter().map(|m| m.0).collect();
    wanted.extend(cells::gaps(&marks, &merged_areas(sheet)).into_iter()
        .filter(|(c, r, _)| !index.contains_key(&(*c, *r)))
        .filter(|(c, r, d)| if *d == Dir::Column { rows_used.contains(r) } else { columns_used.contains(c) })
        .map(|(c, r, d)| (c, r, d, Kind::Empty)));

    let formula_here = |column: i64, row: i64| -> Option<(usize, String)> {
        if !(1..=COLUMN_MAX).contains(&column) || !(1..=ROW_MAX).contains(&row) {
            return None;
        }
        let i = *index.get(&(column as u32, row as u32))?;
        Some((i, formula_at(&all, i)?))
    };
    // The nearest cell holding a formula along a line from (column, row), going `sign` steps.
    let along = |column: u32, row: u32, dir: Dir, sign: i64| -> Option<(i64, i64, usize)> {
        let (dc, dr) = step(dir);
        for k in 1..=i64::from(REACH) {
            let (c, r) = (i64::from(column) + dc * sign * k, i64::from(row) + dr * sign * k);
            if !(1..=COLUMN_MAX).contains(&c) || !(1..=ROW_MAX).contains(&r) {
                return None;
            }
            if let Some(&i) = index.get(&(c as u32, r as u32)) {
                if all[i].formula.is_some() {
                    return Some((c, r, i));
                }
            }
        }
        None
    };

    let mut found: Vec<Proposal> = Vec::new();
    let mut skipped: Vec<Skipped> = Vec::new();
    let mut seen: std::collections::HashSet<(u32, u32)> = std::collections::HashSet::new();
    for &(column, row, dir, kind) in &wanted {
        if !seen.insert((column, row)) {
            continue;
        }
        if kind == Kind::Typed && !index.get(&(column, row)).is_some_and(|&i| all[i].plain) {
            skipped.push(Skipped { column, row, why: "not_plain" });
            continue;
        }
        let moved = |side: Option<(i64, i64, usize)>| -> Option<String> {
            let (c, r, i) = side?;
            shift(&formula_at(&all, i)?, i64::from(column) - c, i64::from(row) - r)
        };
        match (moved(along(column, row, dir, -1)), moved(along(column, row, dir, 1))) {
            (Some(a), Some(b)) if a == b => found.push(Proposal { column, row, formula: a, kind }),
            (Some(_), Some(_)) => skipped.push(Skipped { column, row, why: "neighbours_differ" }),
            _ => skipped.push(Skipped { column, row, why: "not_supported" }),
        }
        if found.len() + skipped.len() >= PROPOSALS_MAX {
            return Some((found, skipped, all));
        }
    }

    // A number with a run of three formulas that all agree on exactly one side of it.
    let taken: std::collections::HashSet<(u32, u32)> = found.iter().map(|p| (p.column, p.row)).collect();
    let mut edges: Vec<Proposal> = Vec::new();
    for (&(column, row), &i) in &index {
        if !all[i].number || taken.contains(&(column, row)) {
            continue;
        }
        let mut sides: Vec<String> = Vec::new();
        for dir in [Dir::Column, Dir::Row] {
            let (dc, dr) = step(dir);
            for sign in [1i64, -1] {
                let at = |k: i64| formula_here(i64::from(column) + dc * sign * k, i64::from(row) + dr * sign * k);
                let (Some((_, f1)), Some((_, f2)), Some((_, f3))) = (at(1), at(2), at(3)) else { continue };
                let toward = |f: &str| shift(f, -dc * sign, -dr * sign);        // one cell closer to this one
                if toward(&f2).as_deref() == Some(f1.as_str()) && toward(&f3).as_deref() == Some(f2.as_str()) {
                    if let Some(formula) = toward(&f1) {
                        sides.push(formula);
                    }
                }
            }
        }
        if let [only] = sides.as_slice() {
            edges.push(Proposal { column, row, formula: only.clone(), kind: Kind::Edge });
        }
    }
    let room = PROPOSALS_MAX.saturating_sub(found.len());
    edges.truncate(room);
    let edged: std::collections::HashSet<(u32, u32)> = edges.iter().map(|p| (p.column, p.row)).collect();
    skipped.retain(|s| !edged.contains(&(s.column, s.row)));
    found.extend(edges);
    found.sort_by_key(|p| (p.row, p.column));
    Some((found, skipped, all))
}

// ── sheets and their names ─────────────────────────────────────────────────

fn sheet_names(parts: &[(Entry, Vec<u8>)]) -> Vec<(String, String)> {
    let text = |name: &str| parts.iter().find(|(e, _)| e.name == name).and_then(|(_, c)| String::from_utf8(c.clone()).ok());
    let (Some(book), Some(rels)) = (text("xl/workbook.xml"), text("xl/_rels/workbook.xml.rels")) else { return Vec::new() };
    let mut targets = Vec::new();
    for piece in rels.split("<Relationship ").skip(1) {
        let piece = piece.split('>').next().unwrap_or("");
        let probe = format!(" {piece}");
        if let (Some(id), Some(target)) = (cells::attribute(&probe, "Id"), cells::attribute(&probe, "Target")) {
            targets.push((id.to_string(), target.trim_start_matches('/').trim_start_matches("xl/").to_string()));
        }
    }
    let mut found = Vec::new();
    for piece in book.split("<sheet ").skip(1) {
        let piece = piece.split('>').next().unwrap_or("");
        let probe = format!(" {piece}");
        let (Some(name), Some(id)) = (cells::attribute(&probe, "name"), cells::attribute(&probe, "r:id")) else { continue };
        if let Some((_, target)) = targets.iter().find(|(i, _)| i == id) {
            found.push((format!("xl/{target}"), unescape(name).unwrap_or_default()));
        }
    }
    found
}

fn unpack(data: &[u8]) -> Option<(Vec<Entry>, Vec<(Entry, Vec<u8>)>)> {
    let entries = zip::directory(data)?;
    let mut budget = zip::TOTAL_MAX;
    let mut parts = Vec::new();
    for entry in &entries {
        if entry.name.ends_with('/') || !(entry.name.starts_with("xl/worksheets/sheet") || entry.name == "xl/workbook.xml"
            || entry.name == "xl/_rels/workbook.xml.rels") {
            continue;
        }
        parts.push((entry.clone(), zip::read(data, entry, &mut budget).ok()?));
    }
    Some((entries, parts))
}

/// JSON: what could be put back, sheet by sheet.
pub fn propose(data: &[u8]) -> Option<String> {
    let (_, parts) = unpack(data)?;
    let names = sheet_names(&parts);
    let mut out = String::from("{\"v\":1,\"sheets\":[");
    let mut first = true;
    let mut counted = 0usize;
    for (entry, content) in parts.iter().filter(|(e, _)| e.name.starts_with("xl/worksheets/sheet")).take(SHEETS_MAX) {
        let Ok(text) = std::str::from_utf8(content) else { continue };
        let Some((found, skipped, all)) = proposals(text) else { continue };
        if found.is_empty() && skipped.is_empty() {
            continue;
        }
        counted += found.len();
        let label = names.iter().find(|(p, _)| *p == entry.name).map(|(_, n)| n.as_str()).unwrap_or("");
        if !first {
            out.push(',');
        }
        first = false;
        out.push_str(&format!("{{\"part\":{},\"name\":{},\"proposals\":[", quoted(&entry.name), quoted(label)));
        let list: Vec<String> = found.iter().map(|p| {
            let value = all.iter().position(|c| c.column == p.column && c.row == p.row)
                .map(|i| shown_value(text, &all[i])).unwrap_or_default();
            format!("{{\"cell\":{},\"formula\":{},\"value\":{},\"kind\":{}}}", quoted(&cells::name(p.column, p.row)),
                    quoted(&p.formula), quoted(&value), quoted(p.kind.name()))
        }).collect();
        out.push_str(&list.join(","));
        out.push_str("],\"skipped\":[");
        let list: Vec<String> = skipped.iter().map(|s| format!("{{\"cell\":{},\"why\":{}}}", quoted(&cells::name(s.column, s.row)), quoted(s.why))).collect();
        out.push_str(&list.join(","));
        out.push_str("]}");
    }
    out.push_str(&format!("],\"proposed\":{counted}}}"));
    Some(out)
}

/// The value a cell shows now: a number as written; text is not shown (it is a number in a string table).
fn shown_value(text: &str, cell: &Cell) -> String {
    if !cell.number {
        return String::new();
    }
    let Some((start, end, _)) = locate(text, cell.column, cell.row) else { return String::new() };
    text[start..end].split("<v>").nth(1).and_then(|v| v.split("</v>").next()).unwrap_or("").to_string()
}

// ── editing the sheet text ─────────────────────────────────────────────────

/// Where the element of one cell is: (start, end, is empty-element).
fn locate(sheet: &str, column: u32, row: u32) -> Option<(usize, usize, bool)> {
    let wanted = cells::name(column, row);
    let mut from = 0usize;
    while let Some(at) = sheet[from..].find("<c ") {
        let start = from + at;
        let end_of_tag = tag_end(sheet, start)?;
        let tag = &sheet[start..=end_of_tag];
        let empty = tag.ends_with("/>");
        let end = if empty { end_of_tag + 1 } else { end_of_tag + 1 + sheet[end_of_tag + 1..].find("</c>")? + 4 };
        if cells::attribute(tag, "r") == Some(wanted.as_str()) {
            return Some((start, end, empty));
        }
        from = end;
    }
    None
}

fn without_attribute(tag: &str, name: &str) -> String {
    let marker = format!(" {name}=\"");
    match tag.find(&marker) {
        Some(at) => {
            let value_start = at + marker.len();
            match tag[value_start..].find('"') {
                Some(close) => format!("{}{}", &tag[..at], &tag[value_start + close + 1..]),
                None => tag.to_string(),
            }
        }
        None => tag.to_string(),
    }
}

/// Put a cell element in its place in the row, making the row when it is not there.
fn insert_cell(sheet: &mut String, column: u32, row: u32, element: &str) -> Result<(), &'static str> {
    let mut from = 0usize;
    let mut next_row: Option<usize> = None;
    while let Some(at) = sheet[from..].find("<row ") {
        let start = from + at;
        let end_of_tag = tag_end(sheet, start).ok_or("not_readable")?;
        let tag = &sheet[start..=end_of_tag];
        let number: u32 = cells::attribute(tag, "r").and_then(|r| r.parse().ok()).ok_or("not_readable")?;
        let empty = tag.ends_with("/>");
        let end = if empty { end_of_tag + 1 } else { end_of_tag + 1 + sheet[end_of_tag + 1..].find("</row>").ok_or("not_readable")? + 6 };
        if number == row {
            if empty {
                let opened = format!("{}>", &tag[..tag.len() - 2]);
                sheet.replace_range(start..end, &format!("{opened}{element}</row>"));
                return Ok(());
            }
            // before the first cell to the right of this one, else at the end of the row
            let inner_start = end_of_tag + 1;
            let inner_end = end - 6;
            let mut spot = inner_end;
            let mut cursor = inner_start;
            while let Some(c) = sheet[cursor..inner_end].find("<c ") {
                let c_start = cursor + c;
                let c_tag_end = tag_end(sheet, c_start).ok_or("not_readable")?;
                let c_tag = &sheet[c_start..=c_tag_end];
                let there = cells::attribute(c_tag, "r").and_then(cells::place).ok_or("not_readable")?;
                if there.0 == column {
                    return Err("stale");
                }
                if there.0 > column {
                    spot = c_start;
                    break;
                }
                cursor = if c_tag.ends_with("/>") { c_tag_end + 1 } else {
                    c_tag_end + 1 + sheet[c_tag_end + 1..].find("</c>").ok_or("not_readable")? + 4
                };
            }
            sheet.insert_str(spot, element);
            return Ok(());
        }
        if number > row && next_row.is_none() {
            next_row = Some(start);
        }
        from = end;
    }
    let made = format!("<row r=\"{row}\">{element}</row>");
    match next_row {
        Some(spot) => sheet.insert_str(spot, &made),
        None => {
            let spot = sheet.find("</sheetData>").ok_or("not_supported")?;
            sheet.insert_str(spot, &made);
        }
    }
    Ok(())
}

// ── the new file ───────────────────────────────────────────────────────────

/// *wanted*: "part!CELL" for each cell to put back.  Err: a short reason.
pub fn apply(data: &[u8], wanted: &[(String, String)]) -> Result<(Vec<u8>, usize), &'static str> {
    if wanted.is_empty() || wanted.len() > PROPOSALS_MAX {
        return Err("nothing_chosen");
    }
    let entries = zip::directory(data).ok_or("not_readable")?;
    if entries.iter().any(|e| e.flags & 1 != 0 || e.size >= 0xffff_ffff || e.compressed >= 0xffff_ffff) {
        return Err("not_supported");
    }
    let (_, parts) = unpack(data).ok_or("not_readable")?;
    let mut changed: Vec<(String, Vec<u8>)> = Vec::new();
    let mut done = 0usize;
    for (entry, content) in parts.iter().filter(|(e, _)| e.name.starts_with("xl/worksheets/sheet")) {
        let mine: Vec<&String> = wanted.iter().filter(|(p, _)| *p == entry.name).map(|(_, c)| c).collect();
        if mine.is_empty() {
            continue;
        }
        let text = std::str::from_utf8(content).map_err(|_| "not_readable")?;
        let (found, _, _) = proposals(text).ok_or("not_readable")?;
        let mut next = text.to_string();
        for reference in mine {
            let proposal = found.iter().find(|p| cells::name(p.column, p.row) == *reference).ok_or("stale")?;
            let formula = format!("<f>{}</f>", escape(&proposal.formula));
            match locate(&next, proposal.column, proposal.row) {
                Some((start, end, empty)) => {
                    let element = &next[start..end];
                    let tag_close = tag_end(element, 0).ok_or("not_readable")?;
                    let tag = without_attribute(&element[..=tag_close], "t");
                    let opened = if empty { format!("{}>", &tag[..tag.len() - 2]) } else { tag };
                    next.replace_range(start..end, &format!("{opened}{formula}</c>"));
                }
                None => insert_cell(&mut next, proposal.column, proposal.row,
                                    &format!("<c r=\"{reference}\">{formula}</c>"))?,
            }
            done += 1;
        }
        changed.push((entry.name.clone(), next.into_bytes()));
    }
    if done != wanted.len() {
        return Err("stale");
    }
    // Ask Excel to work every formula out when the file is opened.
    if let Some((_, book)) = parts.iter().find(|(e, _)| e.name == "xl/workbook.xml") {
        let text = std::str::from_utf8(book).map_err(|_| "not_readable")?;
        if let Some(at) = text.find("<calcPr") {
            let end = text[at..].find('>').map(|i| at + i).ok_or("not_readable")?;
            if !text[at..end].contains("fullCalcOnLoad") {
                let mut next = text.to_string();
                next.insert_str(at + "<calcPr".len(), " fullCalcOnLoad=\"1\"");
                changed.push(("xl/workbook.xml".to_string(), next.into_bytes()));
            }
        }
    }

    let mut parts_out: Vec<zip::Out> = Vec::with_capacity(entries.len());
    for entry in &entries {
        let replaced = changed.iter().find(|(n, _)| *n == entry.name).map(|(_, c)| c.as_slice());
        let (method, crc, size, stored): (u16, u32, usize, std::borrow::Cow<[u8]>) = match replaced {
            Some(content) => (0, crc32(content), content.len(), std::borrow::Cow::Borrowed(content)),
            None => (entry.method, entry.crc, entry.size, std::borrow::Cow::Borrowed(zip::raw(data, entry).ok_or("not_readable")?)),
        };
        parts_out.push(zip::Out { name: &entry.name, method, flags: entry.flags, crc, size,
                                  time: entry.time, date: entry.date, stored });
    }
    let out = zip::write(&parts_out, OUTPUT_MAX)?;
    Ok((out, done))
}
