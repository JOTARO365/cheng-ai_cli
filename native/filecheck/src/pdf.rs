//! What a PDF can carry: actions that run, files inside files, and bytes that are not
//! part of the document.  Nothing is run.  This is not a full PDF reader: it follows the
//! objects as they lie in the file (not the offset table), unpacks only the object streams
//! (where a PDF can keep its dictionaries compressed), and reads names from dictionaries,
//! not from text, so a link or a sentence is not taken for an action.

use std::collections::HashSet;

use crate::inflate::inflate;
use crate::pdftext;
use crate::report::{Report, Severity};

const UNPACK_ONE: usize = 8 * 1024 * 1024;
const UNPACK_ALL: usize = 32 * 1024 * 1024;
const STREAMS_MAX: usize = 4000;
/// Fewer hidden letters than this are the odd mark ordinary writers leave.
const HIDDEN_LETTERS_MIN: usize = 8;
/// Less than this outside any object is the noise ordinary writers leave.
const STRAY_MIN: usize = 32;
const COMMENT_MAX: usize = 100;
const COMMENTS_MAX: usize = 1024;
const TRAILER_MAX: usize = 4096;
const UNUSED_MIN: usize = 1024;
/// For objects that sit inside a string, a comment or a stream, where only an offset leads.
const HIDDEN_ONE: usize = 64 * 1024;
const HIDDEN_ALL: usize = 4 * 1024 * 1024;

fn space(b: u8) -> bool {
    matches!(b, 0 | 9 | 10 | 12 | 13 | 32)
}

fn delimiter(b: u8) -> bool {
    space(b) || matches!(b, b'(' | b')' | b'<' | b'>' | b'[' | b']' | b'{' | b'}' | b'/' | b'%')
}

fn find(data: &[u8], wanted: &[u8], from: usize) -> Option<usize> {
    data.get(from..)?.windows(wanted.len()).position(|w| w == wanted).map(|at| at + from)
}

/// The name that starts after the `/` at `at`, `#xx` escapes undone: `/J#61vaScript` is
/// `JavaScript`.  Returns it and where it ends.
fn name_at(data: &[u8], mut at: usize) -> (Vec<u8>, usize) {
    let hex = |b: u8| (b as char).to_digit(16);
    let mut name = Vec::new();
    while at < data.len() && !delimiter(data[at]) && name.len() < 64 {
        if data[at] == b'#' && at + 2 < data.len() {
            if let (Some(high), Some(low)) = (hex(data[at + 1]), hex(data[at + 2])) {
                name.push((high * 16 + low) as u8);
                at += 3;
                continue;
            }
        }
        name.push(data[at]);
        at += 1;
    }
    (name, at)
}

#[derive(PartialEq)]
enum Token<'a> {
    Name(Vec<u8>),
    Word(&'a [u8]),
    /// `<<` or `[`
    Open,
    /// `>>` or `]`
    Close,
}

/// Tokens of PDF syntax.  Strings, hex strings and comments are passed over.
struct Lexer<'a> {
    data: &'a [u8],
    at: usize,
}

impl<'a> Iterator for Lexer<'a> {
    type Item = Token<'a>;

    fn next(&mut self) -> Option<Token<'a>> {
        let data = self.data;
        while self.at < data.len() {
            let at = self.at;
            let pair = data.get(at + 1) == Some(&data[at]);
            match data[at] {
                b'(' => {
                    let mut depth = 0usize;
                    while self.at < data.len() {
                        match data[self.at] {
                            b'\\' => self.at += 1,
                            b'(' => depth += 1,
                            b')' => depth -= 1,
                            _ => {}
                        }
                        self.at += 1;
                        if depth == 0 {
                            break;
                        }
                    }
                }
                b'%' => {
                    self.at += data[at..].iter().take_while(|&&b| b != 10 && b != 13).count();
                }
                b'<' if !pair => {
                    self.at = data[at..].iter().position(|&b| b == b'>').map_or(data.len(), |p| at + p + 1);
                }
                b'<' | b'>' | b'[' | b']' => {
                    let double = pair && matches!(data[at], b'<' | b'>');
                    self.at += if double { 2 } else { 1 };
                    return Some(if matches!(data[at], b'<' | b'[') { Token::Open } else { Token::Close });
                }
                b'/' => {
                    let (name, end) = name_at(data, at + 1);
                    self.at = end;
                    return Some(Token::Name(name));
                }
                b if delimiter(b) => self.at += 1,
                _ => {
                    let length = data[at..].iter().take_while(|&&b| !delimiter(b)).count();
                    self.at += length;
                    return Some(Token::Word(&data[at..at + length]));
                }
            }
        }
        self.at = data.len();
        None
    }
}

fn lex(data: &[u8]) -> Lexer<'_> {
    Lexer { data, at: 0 }
}

/// Every name in bytes that are not proper syntax.
fn loose_names(data: &[u8], found: &mut dyn FnMut(&[u8])) {
    for (at, _) in data.iter().enumerate().filter(|(_, &b)| b == b'/') {
        found(&name_at(data, at + 1).0);
    }
}

fn has_name(data: &[u8], wanted: &[u8]) -> bool {
    lex(data).any(|token| matches!(token, Token::Name(name) if name == wanted))
}

/// What follows the key `wanted` in the outer dictionary: one token, or a whole array or
/// dictionary.  An indirect `6 0 R` comes back as its three words.
fn entry<'a>(dictionary: &'a [u8], wanted: &[u8]) -> Option<Vec<Token<'a>>> {
    let mut tokens = lex(dictionary);
    let mut depth = 0usize;
    while let Some(token) = tokens.next() {
        match token {
            Token::Open => depth += 1,
            Token::Close => depth = depth.saturating_sub(1),
            Token::Name(name) if depth == 1 && name == wanted => {
                let first = tokens.next()?;
                let mut value = vec![];
                match first {
                    Token::Open => {
                        let mut inner = 1usize;
                        value.push(Token::Open);
                        for next in tokens.by_ref().take(64) {
                            match next {
                                Token::Open => inner += 1,
                                Token::Close => inner -= 1,
                                _ => {}
                            }
                            value.push(next);
                            if inner == 0 {
                                break;
                            }
                        }
                    }
                    Token::Word(word) => {
                        value.push(Token::Word(word));
                        let after: Vec<Token> = tokens.take(2).collect();
                        if after.get(1) == Some(&Token::Word(b"R")) {
                            value.extend(after);
                        }
                    }
                    other => value.push(other),
                }
                return Some(value);
            }
            _ => {}
        }
    }
    None
}

struct Object<'a> {
    number: u32,
    dictionary: &'a [u8],
    stream: Option<&'a [u8]>,
}

#[derive(Default)]
struct Walk<'a> {
    objects: Vec<Object<'a>>,
    /// Where each of them starts, in order.
    starts: Vec<usize>,
    trailers: Vec<&'a [u8]>,
    /// Bytes outside any object, table or comment of ordinary length.
    stray: usize,
    loose: Vec<&'a [u8]>,
    comments: usize,
}

fn skip_space(data: &[u8], mut at: usize) -> usize {
    while at < data.len() && space(data[at]) {
        at += 1;
    }
    at
}

fn number(data: &[u8], at: usize) -> Option<(u32, usize)> {
    let end = at + data.get(at..)?.iter().take(10).take_while(|b| b.is_ascii_digit()).count();
    let value = std::str::from_utf8(&data[at..end]).ok()?.parse().ok()?;
    Some((value, end))
}

/// `12 0 obj` at `at`: the number and where the body starts.
fn header(data: &[u8], at: usize) -> Option<(u32, usize)> {
    let (object, end) = number(data, at)?;
    let at = skip_space(data, end);
    if at == end {
        return None;
    }
    let (_, end) = number(data, at)?;
    let at = skip_space(data, end);
    (at > end && data[at..].starts_with(b"obj")).then_some((object, at + 3))
}

/// One object from its body on: what it holds and where it ends.
fn object<'a>(data: &'a [u8], number: u32, body: usize, walk: &mut Walk<'a>) -> usize {
    let mut tokens = Lexer { data, at: body };
    let (mut dictionary, mut stream, mut end) = (&data[body..], None, data.len());
    while let Some(token) = tokens.next() {
        let before = tokens.at;
        if token == Token::Word(b"endobj") {
            dictionary = &data[body..before - 6];
            end = before;
            break;
        }
        if token == Token::Word(b"stream") {
            let mut start = before;
            while matches!(data.get(start), Some(b' ' | b'\t')) {
                start += 1;
            }
            if !matches!(data.get(start), Some(10 | 13)) {
                continue;
            }
            if data[start] == 13 {
                start += 1;
            }
            if data.get(start) == Some(&10) {
                start += 1;
            }
            dictionary = &data[body..before - 6];
            let stop = find(data, b"endstream", start);
            stream = Some(&data[start..stop.unwrap_or(data.len())]);
            if let Some(stop) = stop {
                // nothing but `endobj` belongs between the two
                let mut rest = Lexer { data, at: stop + 9 };
                let closing = find(data, b"endobj", stop + 9);
                end = closing.map_or(data.len(), |e| e + 6);
                let gap = &data[rest.at..closing.unwrap_or(data.len())];
                if rest.next() != Some(Token::Word(b"endobj")) {
                    walk.stray += gap.len();
                    walk.loose.push(gap);
                }
            }
            break;
        }
    }
    walk.objects.push(Object { number, dictionary, stream });
    end
}

/// The `<< ... >>` after `trailer`; returns where it ends.
fn trailer(data: &[u8], at: usize) -> usize {
    let mut tokens = Lexer { data, at };
    let mut depth = 0usize;
    while let Some(token) = tokens.next() {
        match token {
            Token::Open => depth += 1,
            Token::Close => depth = depth.saturating_sub(1),
            _ => {}
        }
        if depth == 0 {
            break;
        }
    }
    tokens.at
}

/// Walk the file from the top.  `end` is just past the last `%%EOF`.
fn walk(data: &[u8], end: usize) -> Walk<'_> {
    let data = &data[..end];
    let mut walk = Walk::default();
    let mut at = 0;
    loop {
        at = skip_space(data, at);
        if at >= data.len() {
            walk.stray += walk.comments.saturating_sub(COMMENTS_MAX);
            return walk;
        }
        let rest = &data[at..];
        if rest[0] == b'%' {
            let length = rest.iter().take_while(|&&b| b != 10 && b != 13).count();
            if length > COMMENT_MAX {
                walk.stray += length;
            } else {
                walk.comments += length;
            }
            at += length;
        } else if let Some((n, body)) = header(data, at) {
            walk.starts.push(at);
            at = object(data, n, body, &mut walk);
        } else if rest.starts_with(b"xref") {
            at += 4;
            while at < data.len() && (space(data[at]) || data[at].is_ascii_digit() || matches!(data[at], b'f' | b'n')) {
                at += 1;
            }
        } else if rest.starts_with(b"trailer") {
            let stop = trailer(data, at + 7);
            walk.trailers.push(&data[at + 7..stop]);
            walk.stray += (stop - at).saturating_sub(TRAILER_MAX);
            at = stop;
        } else if rest.starts_with(b"startxref") {
            at = skip_space(data, at + 9);
            at += data[at..].iter().take_while(|b| b.is_ascii_digit()).count();
        } else {
            let length = rest.iter().take_while(|&&b| !space(b)).count();
            walk.stray += length;
            walk.loose.push(&rest[..length]);
            at += length;
        }
    }
}

/// Objects the walk passed over because they lie inside something else.  An offset table
/// can still point a reader at them.  Gives each one's body to `look`; returns how many
/// could not be followed.
fn hidden(data: &[u8], starts: &[usize], look: &mut dyn FnMut(&[u8])) -> usize {
    let (mut left, mut unread) = (HIDDEN_ALL, 0usize);
    for at in 1..data.len().saturating_sub(2) {
        if !data[at..].starts_with(b"obj") || !space(data[at - 1]) {
            continue;
        }
        let mut back = at;
        let mut take = |wanted: fn(u8) -> bool| {
            let stop = back;
            while back > 0 && wanted(data[back - 1]) && stop - back < 12 {
                back -= 1;
            }
            stop - back
        };
        let parts = [take(space), take(|b| b.is_ascii_digit()), take(space), take(|b| b.is_ascii_digit())];
        if parts.contains(&0) || starts.binary_search(&back).is_ok() {
            continue;
        }
        let window = &data[at + 3..data.len().min(at + 3 + HIDDEN_ONE)];
        let body = &window[..find(window, b"endobj", 0).unwrap_or(window.len())];
        if left < body.len() {
            return unread + 1;
        }
        left -= body.len();
        look(body);
        // a stream in there would need unpacking from a place this walk never reads
        if lex(body).any(|token| token == Token::Word(b"stream")) {
            unread += 1;
        }
    }
    unread
}

/// The inside of an object stream, or None when it is packed in a way not read here.
fn unpack(object: &Object<'_>, left: usize) -> Option<Vec<u8>> {
    let packed = object.stream?;
    let flate = |token: &Token| matches!(token, Token::Name(n) if n == b"FlateDecode" || n == b"Fl");
    for key in [&b"DecodeParms"[..], b"DP"] {
        // only parameters written here, that ask for nothing, can be ignored
        let Some(value) = entry(object.dictionary, key) else { continue };
        let words = |w: &[u8]| value.iter().any(|t| matches!(t, Token::Word(x) if *x == w));
        let predictor = value.iter().position(|t| matches!(t, Token::Name(n) if n == b"Predictor"));
        let plain = predictor.map_or(true, |at| value.get(at + 1) == Some(&Token::Word(b"1")));
        let inline = matches!(value.first(), Some(Token::Open)) || value == [Token::Word(b"null")];
        if !inline || !plain || words(b"R") {
            return None;
        }
    }
    let Some(filter) = entry(object.dictionary, b"Filter") else {
        return Some(packed[..packed.len().min(left)].to_vec());
    };
    let one = match filter.as_slice() {
        [name] => flate(name),
        [Token::Open, name, Token::Close] => flate(name),
        _ => false,
    };
    if !one || packed.len() < 2 || left == 0 {
        return None;
    }
    let zlib = packed[0] & 0x0f == 8 && (u16::from(packed[0]) << 8 | u16::from(packed[1])) % 31 == 0;
    if !zlib {
        return None;
    }
    inflate(&packed[2..], left.min(UNPACK_ONE)).ok()
}

/// Every `n g R` in `data`.
fn references(data: &[u8], used: &mut HashSet<u32>) {
    for at in 0..data.len() {
        if data[at] != b'R' || !data.get(at + 1).map_or(true, |&b| delimiter(b)) {
            continue;
        }
        let mut back = at;
        let mut take = |wanted: fn(u8) -> bool| {
            let stop = back;
            while back > 0 && wanted(data[back - 1]) && stop - back < 12 {
                back -= 1;
            }
            (back, stop)
        };
        let gap = take(space);
        let generation = take(|b| b.is_ascii_digit());
        let between = take(space);
        let first = take(|b| b.is_ascii_digit());
        if [gap, generation, between, first].iter().all(|(from, to)| from < to) {
            if let Ok(Ok(n)) = std::str::from_utf8(&data[first.0..first.1]).map(str::parse) {
                used.insert(n);
            }
        }
    }
}

/// Text nobody can see, and text meant for an AI.
fn words(walked: &Walk<'_>, report: &mut Report) {
    let mut seen = pdftext::Seen::default();
    let (mut left, mut opened, mut pictures) = (UNPACK_ALL, 0usize, false);
    walked.trailers.iter().for_each(|part| pdftext::fields(part, &mut seen));
    for object in &walked.objects {
        pdftext::fields(object.dictionary, &mut seen);
        if has_name(object.dictionary, b"Image") {
            pictures = true;
            continue;
        }
        // fonts and the offset table hold no words of the document
        if object.stream.is_none() || entry(object.dictionary, b"Length1").is_some() || has_name(object.dictionary, b"XRef") {
            continue;
        }
        opened += 1;
        if opened > STREAMS_MAX || left == 0 {
            break;
        }
        let Some(inside) = unpack(object, left) else {
            left -= left.min(UNPACK_ONE);
            continue;
        };
        left -= inside.len().min(left);
        if has_name(object.dictionary, b"ObjStm") {
            pdftext::fields(&inside, &mut seen);
        } else if has_name(object.dictionary, b"Metadata") {
            seen.injection |= pdftext::orders_an_ai(&String::from_utf8_lossy(&inside));
        } else if find(&inside, b"beginbfchar", 0).is_some() || find(&inside, b"beginbfrange", 0).is_some() {
            pdftext::font_map(&inside, &mut seen);
        } else if lex(&inside).any(|token| token == Token::Word(b"BT")) {
            pdftext::page(&inside, has_name(object.dictionary, b"Form"), &mut seen);
        }
    }
    seen.judge();
    if seen.injection {
        report.add(Severity::Warn, "pdf_prompt_injection", "");
    }
    // Scanned pages carry their words invisibly over the picture of the page.
    let over_scan = pictures && seen.invisible >= HIDDEN_LETTERS_MIN;
    let hidden = seen.unreadable + if pictures { 0 } else { seen.invisible };
    if hidden >= HIDDEN_LETTERS_MIN {
        report.counted(Severity::Warn, "pdf_hidden_text", "", hidden);
    }
    if over_scan {
        report.counted(Severity::Info, "pdf_text_over_scan", "", seen.invisible);
    }
}

pub fn run(data: &[u8], report: &mut Report) {
    // ── the end of the file ────────────────────────────────────────────────
    let end = data.windows(5).rposition(|w| w == b"%%EOF").map(|at| at + 5);
    let after = end.map_or(&data[..0], |end| &data[end..]);
    let extra = after.iter().filter(|&&b| !space(b)).count();
    let unfinished = extra > 0 && find(after, b" obj", 0).is_some();
    if end.is_none() || unfinished {
        report.add(Severity::Bad, "cut_short", "");
    } else if extra > 0 {
        report.counted(Severity::Warn, "pdf_data_after_end", "", after.len());
    }

    let walked = walk(data, end.filter(|_| !unfinished).unwrap_or(data.len()));
    if walked.stray > STRAY_MIN {
        report.counted(Severity::Warn, "pdf_stray_data", "", walked.stray);
    }

    // ── what is inside, packed or not ──────────────────────────────────────
    let (mut active, mut embedded) = (false, false);
    let mut seen = |name: &[u8]| {
        active |= matches!(name, b"JavaScript" | b"JS" | b"Launch" | b"XFA");
        embedded |= matches!(name, b"EmbeddedFile" | b"EmbeddedFiles" | b"EF");
    };
    let mut look = |part: &[u8]| {
        for token in lex(part) {
            if let Token::Name(name) = token {
                seen(&name);
            }
        }
    };
    let mut unread = hidden(data, &walked.starts, &mut look);
    walked.trailers.iter().for_each(|part| look(part));
    walked.objects.iter().for_each(|object| look(object.dictionary));
    let mut used = HashSet::new();
    references(&data[..data.len().min(UNPACK_ALL)], &mut used);
    let (mut left, mut opened, mut linearized) = (UNPACK_ALL, 0usize, false);
    // said by the trailer, or by the stream that stands in for one; not by any text
    let mut encrypted = walked.trailers.iter().any(|part| entry(part, b"Encrypt").is_some());
    for object in &walked.objects {
        linearized |= has_name(object.dictionary, b"Linearized");
        encrypted |= has_name(object.dictionary, b"XRef") && entry(object.dictionary, b"Encrypt").is_some();
        let packs = has_name(object.dictionary, b"ObjStm")
            || (entry(object.dictionary, b"N").is_some() && entry(object.dictionary, b"First").is_some());
        if object.stream.is_none() || !packs {
            continue;
        }
        opened += 1;
        match if opened > STREAMS_MAX { None } else { unpack(object, left) } {
            Some(inside) => {
                left -= inside.len().min(left);
                look(&inside);
                references(&inside, &mut used);
            }
            None => {
                // the work spent on a failed attempt counts too
                left -= left.min(UNPACK_ONE);
                unread += 1;
            }
        }
    }
    for part in walked.loose.iter().copied().chain([after]) {
        loose_names(part, &mut seen);
    }
    // a damaged file may have lost the word `trailer` and kept what was in it
    for part in &walked.loose {
        loose_names(part, &mut |name| encrypted |= name == b"Encrypt");
    }
    if encrypted {
        report.add(Severity::Warn, "password_protected", "");
    }
    if active {
        report.add(Severity::Warn, "pdf_active_content", "");
    }
    if embedded {
        report.add(Severity::Warn, "pdf_embedded_file", "");
    }
    if unread > 0 && !encrypted {
        report.counted(Severity::Warn, "pdf_unread_part", "", unread);
    }

    // ── what the pages say ─────────────────────────────────────────────────
    if !encrypted {
        words(&walked, report);
    }

    // ── content nothing in the document points at ──────────────────────────
    if !linearized && !encrypted && unread == 0 {
        let idle: usize = walked
            .objects
            .iter()
            .filter(|o| !used.contains(&o.number))
            .filter(|o| !has_name(o.dictionary, b"ObjStm") && !has_name(o.dictionary, b"XRef"))
            .filter_map(|o| o.stream.map(<[u8]>::len))
            .sum();
        if idle > UNUSED_MIN {
            report.counted(Severity::Info, "pdf_unused_object", "", idle);
        }
    }
}
