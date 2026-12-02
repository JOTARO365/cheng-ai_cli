//! Writing a new archive from the parts of a damaged one that can still be read:
//! the table of contents is made again and every checksum is worked out again.
//! Nothing is invented: a part that cannot be unpacked is left out and named.

use crate::inflate::crc32;
use crate::report::quoted;
use crate::zip;

const OUTPUT_MAX: usize = 64 * 1024 * 1024;
const NAMES_MAX: usize = 40;

pub struct Rescued {
    pub file: Vec<u8>,
    pub kept: usize,
    pub lost: Vec<String>,
    pub resummed: Vec<String>,
    pub directory_was_whole: bool,
}

impl Rescued {
    pub fn json(&self) -> String {
        let list = |names: &[String]| names.iter().take(NAMES_MAX).map(|n| quoted(n)).collect::<Vec<_>>().join(",");
        format!("{{\"v\":1,\"ok\":true,\"kept\":{},\"lost\":[{}],\"lost_count\":{},\"resummed\":[{}],\"resummed_count\":{},\"directory_was_whole\":{},\"size\":{}}}\n",
                self.kept, list(&self.lost), self.lost.len(), list(&self.resummed), self.resummed.len(),
                self.directory_was_whole, self.file.len())
    }
}

pub fn rescue(data: &[u8]) -> Result<Rescued, &'static str> {
    let (entries, whole) = match zip::directory(data) {
        Some(found) => (found, true),
        None => (zip::from_the_start(data), false),
    };
    if entries.is_empty() {
        return Err("nothing_found");
    }
    let mut budget = zip::TOTAL_MAX;
    let mut seen = std::collections::HashSet::new();
    let (mut lost, mut resummed) = (Vec::new(), Vec::new());
    let mut kept: Vec<(zip::Entry, std::borrow::Cow<[u8]>, Option<u32>)> = Vec::new();
    for entry in entries {
        if entry.name.ends_with('/') {
            continue;
        }
        if entry.name.starts_with('/') || entry.name.split(['/', '\\']).any(|p| p == "..") || !seen.insert(entry.name.clone()) {
            lost.push(entry.name.clone());
            continue;
        }
        match zip::read_loose(data, &entry, &mut budget) {
            Ok((_, true)) => match zip::raw(data, &entry) {
                Some(raw) => kept.push((entry, std::borrow::Cow::Borrowed(raw), None)),
                None => lost.push(entry.name.clone()),
            },
            // The bytes unpack to the right size, only the stored checksum disagrees:
            // keep the bytes, write the checksum they really have, and say so.
            Ok((content, false)) => {
                resummed.push(entry.name.clone());
                let crc = crc32(&content);
                kept.push((entry, std::borrow::Cow::Owned(content), Some(crc)));
            }
            Err(_) => lost.push(entry.name.clone()),
        }
    }
    if kept.is_empty() {
        return Err("nothing_found");
    }
    if whole && lost.is_empty() && resummed.is_empty() {
        return Err("nothing_wrong");
    }
    let parts: Vec<zip::Out> = kept.iter().map(|(entry, stored, crc)| match crc {
        Some(crc) => zip::Out { name: &entry.name, method: 0, flags: entry.flags, crc: *crc, size: stored.len(),
                                time: entry.time, date: entry.date, stored: std::borrow::Cow::Borrowed(stored) },
        None => zip::Out { name: &entry.name, method: entry.method, flags: entry.flags, crc: entry.crc,
                           size: entry.size, time: entry.time, date: entry.date, stored: std::borrow::Cow::Borrowed(stored) },
    }).collect();
    let file = zip::write(&parts, OUTPUT_MAX)?;
    Ok(Rescued { file, kept: kept.len(), lost, resummed, directory_was_whole: whole })
}
