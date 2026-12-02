//! Where in a worksheet a formula may have been lost.
//!
//! In a column (or row) where the cells are formulas, plain values sitting between two
//! formula cells are often what is left after someone typed over a formula; empty cells
//! between two formula cells are what is left after someone cleared them.  Both can be on
//! purpose, so this only points at places: restore.rs decides which ones have a formula
//! that both sides agree on.  Works on (column, row, is-a-formula) lists, in any order.

pub const CELLS_MAX: usize = 400_000;
const NEAR: u32 = 2;             // rows or columns apart, at most, to count as neighbours
const RUN_MIN: usize = 3;        // formulas needed in the line before it is trusted
pub const RUN_MAX: usize = 60;   // values in a row between two formulas
pub const GAP_MAX: u32 = 20;     // empty cells in a row between two formulas

#[derive(Clone, Copy, PartialEq)]
enum Kind {
    Formula,
    Value,
}

#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Dir {
    Column,
    Row,
}

/// "B7" -> (2, 7).  Letters A-Z only, as Excel writes them.
pub fn place(reference: &str) -> Option<(u32, u32)> {
    const ROW_MAX: u32 = 1_048_576;
    const COLUMN_MAX: u32 = 16_384;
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

pub fn column_letters(column: u32) -> String {
    let mut letters = Vec::new();
    let mut rest = column;
    while rest > 0 {
        letters.push(b'A' + ((rest - 1) % 26) as u8);
        rest = (rest - 1) / 26;
    }
    letters.reverse();
    String::from_utf8_lossy(&letters).into_owned()
}

pub fn name(column: u32, row: u32) -> String {
    format!("{}{row}", column_letters(column))
}

/// The value of one attribute inside a start tag, if it is there.
pub fn attribute<'a>(tag: &'a str, wanted: &str) -> Option<&'a str> {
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

/// Lines of a list: every column's cells top to bottom, then every row's left to right.
fn lines(all: &[(u32, u32, bool)]) -> Vec<(Dir, Vec<(u32, u32, Kind)>)> {
    let kind = |f: bool| if f { Kind::Formula } else { Kind::Value };
    let mut found = Vec::new();
    for (dir, key, pos) in [(Dir::Column, 0usize, 1usize), (Dir::Row, 1, 0)] {
        let mut cells: Vec<(u32, u32, Kind)> = all.iter()
            .map(|c| if key == 0 { (c.0, c.1, kind(c.2)) } else { (c.1, c.0, kind(c.2)) }).collect();
        let _ = pos;
        cells.sort_by_key(|c| (c.0, c.1));
        cells.dedup_by_key(|c| (c.0, c.1));
        for group in cells.chunk_by(|a, b| a.0 == b.0) {
            found.push((dir, group.to_vec()));
        }
    }
    found
}

fn at(dir: Dir, line: u32, position: u32) -> (u32, u32) {
    if dir == Dir::Column { (line, position) } else { (position, line) }
}

/// Values among formulas, in a list of (column, row, is a formula): one or more values in a
/// row (up to RUN_MAX) with a formula close on each side.  In reading order.
pub fn holes(all: &[(u32, u32, bool)]) -> Vec<(u32, u32, Dir)> {
    let mut out: Vec<(u32, u32, Dir)> = Vec::new();
    for (dir, line) in lines(all) {
        if line.iter().filter(|c| c.2 == Kind::Formula).count() < RUN_MIN {
            continue;
        }
        let mut i = 1usize;
        while i + 1 < line.len() {
            if line[i].2 == Kind::Value && line[i - 1].2 == Kind::Formula && line[i].1 - line[i - 1].1 <= NEAR {
                let mut j = i;
                while j + 1 < line.len() && line[j + 1].2 == Kind::Value && line[j + 1].1 - line[j].1 <= NEAR
                    && j - i < RUN_MAX {
                    j += 1;
                }
                if j + 1 < line.len() && line[j + 1].2 == Kind::Formula && line[j + 1].1 - line[j].1 <= NEAR {
                    for cell in &line[i..=j] {
                        let (column, row) = at(dir, cell.0, cell.1);
                        out.push((column, row, dir));
                    }
                }
                i = j + 1;
            } else {
                i += 1;
            }
        }
    }
    out.sort_by_key(|&(column, row, dir)| (row, column, dir == Dir::Row));
    out.dedup_by_key(|c| (c.0, c.1));
    out
}

/// Empty places between two formulas that follow each other in a line with nothing else
/// between them (at most GAP_MAX empty cells), except inside a merged area
/// (first column, first row, last column, last row).
pub fn gaps(all: &[(u32, u32, bool)], merged: &[(u32, u32, u32, u32)]) -> Vec<(u32, u32, Dir)> {
    let mut out: Vec<(u32, u32, Dir)> = Vec::new();
    for (dir, line) in lines(all) {
        if line.iter().filter(|c| c.2 == Kind::Formula).count() < RUN_MIN {
            continue;
        }
        for pair in line.windows(2) {
            let ((a, b), spread) = ((pair[0], pair[1]), pair[1].1 - pair[0].1);
            if a.2 != Kind::Formula || b.2 != Kind::Formula || !(2..=GAP_MAX + 1).contains(&spread) {
                continue;
            }
            for position in a.1 + 1..b.1 {
                let (column, row) = at(dir, a.0, position);
                if !merged.iter().any(|&(c1, r1, c2, r2)| (c1..=c2).contains(&column) && (r1..=r2).contains(&row)) {
                    out.push((column, row, dir));
                }
            }
        }
    }
    out.sort_by_key(|&(column, row, dir)| (row, column, dir == Dir::Row));
    out.dedup_by_key(|c| (c.0, c.1));
    out
}
