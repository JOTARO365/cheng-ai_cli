//! Cells of a worksheet that look like a formula was typed over.
//!
//! In a column (or row) where the cells are formulas, a plain value sitting
//! between two formula cells is often what is left after someone typed over a
//! formula.  It can also be an input on purpose, so this only points at cells:
//! it never says what the formula was.  Needs the sheet to be well formed XML
//! (the caller checks that first).  Looks at no more than CELLS_MAX cells.

pub const CELLS_MAX: usize = 400_000;
const ROW_MAX: u32 = 1_048_576;
const COLUMN_MAX: u32 = 16_384;
const NEAR: u32 = 2;             // rows or columns apart, at most, to count as neighbours
const RUN_MIN: usize = 3;        // formulas needed in the line before it is trusted

#[derive(Clone, Copy, PartialEq)]
enum Kind {
    Formula,
    Value,
}

struct Cell {
    column: u32,
    row: u32,
    kind: Kind,
}

/// "B7" -> (2, 7).  Letters A-Z only, as Excel writes them.
fn place(reference: &str) -> Option<(u32, u32)> {
    let letters = reference.bytes().take_while(|b| b.is_ascii_uppercase()).count();
    if !(1..=3).contains(&letters) || letters == reference.len() {
        return None;
    }
    let digits = &reference[letters..];
    if digits.len() > 7 || !digits.bytes().all(|b| b.is_ascii_digit()) || digits.starts_with('0') {
        return None;
    }
    let column = reference[..letters].bytes().fold(0u32, |sum, b| sum * 26 + (b - b'A' + 1) as u32);
    let row: u32 = digits.parse().ok()?;
    (column <= COLUMN_MAX && row <= ROW_MAX).then_some((column, row))
}

pub fn name(column: u32, row: u32) -> String {
    let mut letters = Vec::new();
    let mut rest = column;
    while rest > 0 {
        letters.push(b'A' + ((rest - 1) % 26) as u8);
        rest = (rest - 1) / 26;
    }
    letters.reverse();
    format!("{}{row}", String::from_utf8_lossy(&letters))
}

/// The value of one attribute inside a start tag, if it is there.
fn attribute<'a>(tag: &'a str, wanted: &str) -> Option<&'a str> {
    let mut from = 0;
    while let Some(found) = tag[from..].find(wanted) {
        let start = from + found;
        let after = &tag[start + wanted.len()..];
        let before_ok = start > 0 && tag.as_bytes()[start - 1].is_ascii_whitespace();
        if before_ok && after.starts_with("=\"") {
            let value = &after[2..];
            return value.find('"').map(|end| &value[..end]);
        }
        from = start + wanted.len();
    }
    None
}

fn cells(sheet: &str) -> Option<Vec<Cell>> {
    let mut found = Vec::new();
    let mut rest = sheet;
    while let Some(at) = rest.find("<c ") {
        rest = &rest[at + 1..];
        // The end of the start tag, not fooled by a ">" inside a quoted value.
        let mut quote = false;
        let end = rest.bytes().position(|b| match b {
            b'"' => {
                quote = !quote;
                false
            }
            b'>' => !quote,
            _ => false,
        })?;
        let tag = &rest[..end];
        rest = &rest[end + 1..];
        if tag.ends_with('/') {
            continue;                                  // an empty cell
        }
        let body = &rest[..rest.find("</c>")?];
        let formula = body.find("<f").is_some_and(|i| matches!(body.as_bytes().get(i + 2), Some(b'>' | b' ' | b'/')));
        let value = body.contains("<v>") || body.contains("<v ") || body.contains("<is>");
        let kind = if formula {
            Kind::Formula
        } else if value {
            Kind::Value
        } else {
            continue;
        };
        if let Some((column, row)) = attribute(tag, "r").and_then(place) {
            if found.len() >= CELLS_MAX {
                return None;
            }
            found.push(Cell { column, row, kind });
        }
    }
    Some(found)
}

/// Along one line (cells sorted by position): values whose nearest cell on both
/// sides is a formula close by, in a line that has enough formulas.
fn along(line: &[(u32, u32, Kind)], out: &mut Vec<(u32, u32)>, at: impl Fn(u32, u32) -> (u32, u32)) {
    if line.iter().filter(|c| c.2 == Kind::Formula).count() < RUN_MIN {
        return;
    }
    for n in 1..line.len().saturating_sub(1) {
        let (before, here, after) = (line[n - 1], line[n], line[n + 1]);
        if here.2 == Kind::Value && before.2 == Kind::Formula && after.2 == Kind::Formula
            && here.1 - before.1 <= NEAR && after.1 - here.1 <= NEAR {
            out.push(at(here.0, here.1));
        }
    }
}

/// Places of values among formulas, in reading order; None when the sheet is too
/// big to look through or is not what was expected.
pub fn overwritten(sheet: &[u8]) -> Option<Vec<(u32, u32)>> {
    let all = cells(std::str::from_utf8(sheet).ok()?)?;
    let mut out = Vec::new();
    let mut by_column: Vec<(u32, u32, Kind)> = all.iter().map(|c| (c.column, c.row, c.kind)).collect();
    by_column.sort_by_key(|c| (c.0, c.1));
    by_column.dedup_by_key(|c| (c.0, c.1));
    for group in by_column.chunk_by(|a, b| a.0 == b.0) {
        along(group, &mut out, |column, row| (column, row));
    }
    let mut by_row: Vec<(u32, u32, Kind)> = all.iter().map(|c| (c.row, c.column, c.kind)).collect();
    by_row.sort_by_key(|c| (c.0, c.1));
    by_row.dedup_by_key(|c| (c.0, c.1));
    for group in by_row.chunk_by(|a, b| a.0 == b.0) {
        along(group, &mut out, |row, column| (column, row));
    }
    out.sort_by_key(|&(column, row)| (row, column));
    out.dedup();
    Some(out)
}
