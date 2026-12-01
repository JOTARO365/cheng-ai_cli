//! Reading a ZIP archive (the container of xlsx, docx and pptx) from memory.
//! Every offset comes from the file, so every one is checked.

use crate::inflate::{self, crc32};

pub const ENTRIES_MAX: usize = 4000;
pub const PART_MAX: usize = 32 * 1024 * 1024;
pub const TOTAL_MAX: usize = 96 * 1024 * 1024;

#[derive(Clone, Debug)]
pub struct Entry {
    pub name: String,
    pub method: u16,
    pub flags: u16,
    pub crc: u32,
    pub compressed: usize,
    pub size: usize,
    pub offset: usize,
}

#[derive(Debug, PartialEq)]
pub enum Part {
    Truncated,
    Damaged,
    BadChecksum,
    TooLarge,
    Encrypted,
    Unsupported,
}

fn u16_at(data: &[u8], at: usize) -> Option<u16> {
    data.get(at..at.checked_add(2)?).map(|b| u16::from_le_bytes([b[0], b[1]]))
}

fn u32_at(data: &[u8], at: usize) -> Option<u32> {
    data.get(at..at.checked_add(4)?).map(|b| u32::from_le_bytes([b[0], b[1], b[2], b[3]]))
}

fn name_at(data: &[u8], at: usize, length: usize) -> Option<String> {
    let bytes = data.get(at..at.checked_add(length)?)?;
    Some(String::from_utf8_lossy(bytes).into_owned())
}

/// The table of contents at the end of the file, if it is all there.
pub fn directory(data: &[u8]) -> Option<Vec<Entry>> {
    let lowest = data.len().saturating_sub(22 + 65535);
    let end = (lowest..=data.len().checked_sub(22)?).rev().find(|&at| u32_at(data, at) == Some(0x0605_4b50))?;
    let count = usize::from(u16_at(data, end + 10)?);
    let mut at = u32_at(data, end + 16)? as usize;
    if count > ENTRIES_MAX {
        return None;
    }
    let mut found = Vec::with_capacity(count);
    for _ in 0..count {
        if u32_at(data, at)? != 0x0201_4b50 {
            return None;
        }
        let name_length = usize::from(u16_at(data, at + 28)?);
        let extra = usize::from(u16_at(data, at + 30)?);
        let comment = usize::from(u16_at(data, at + 32)?);
        found.push(Entry {
            flags: u16_at(data, at + 8)?,
            method: u16_at(data, at + 10)?,
            crc: u32_at(data, at + 16)?,
            compressed: u32_at(data, at + 20)? as usize,
            size: u32_at(data, at + 24)? as usize,
            offset: u32_at(data, at + 42)? as usize,
            name: name_at(data, at + 46, name_length)?,
        });
        at = at.checked_add(46 + name_length + extra + comment)?;
    }
    Some(found)
}

/// When the table of contents is lost: the parts found one after another from the
/// start.  Parts written without their sizes up front cannot be followed.
pub fn from_the_start(data: &[u8]) -> Vec<Entry> {
    let mut found = Vec::new();
    let mut at = 0usize;
    while found.len() < ENTRIES_MAX && u32_at(data, at) == Some(0x0403_4b50) {
        let (Some(flags), Some(method), Some(crc), Some(compressed), Some(size), Some(name_length), Some(extra)) = (
            u16_at(data, at + 6), u16_at(data, at + 8), u32_at(data, at + 14), u32_at(data, at + 18),
            u32_at(data, at + 22), u16_at(data, at + 26), u16_at(data, at + 28))
        else {
            break;
        };
        let Some(name) = name_at(data, at + 30, usize::from(name_length)) else { break };
        found.push(Entry { name, method, flags, crc, compressed: compressed as usize, size: size as usize, offset: at });
        if flags & 8 != 0 && compressed == 0 {
            break;
        }
        let Some(next) = at.checked_add(30 + usize::from(name_length) + usize::from(extra) + compressed as usize)
        else {
            break;
        };
        at = next;
    }
    found
}

/// The content of one part, checked.  `budget` is what may still be unpacked.
pub fn read(data: &[u8], entry: &Entry, budget: &mut usize) -> Result<Vec<u8>, Part> {
    if entry.flags & 1 != 0 {
        return Err(Part::Encrypted);
    }
    if u32_at(data, entry.offset) != Some(0x0403_4b50) {
        return Err(if entry.offset >= data.len() { Part::Truncated } else { Part::Damaged });
    }
    let name_length = u16_at(data, entry.offset + 26).ok_or(Part::Truncated)?;
    let extra = u16_at(data, entry.offset + 28).ok_or(Part::Truncated)?;
    let start = entry.offset + 30 + usize::from(name_length) + usize::from(extra);
    let end = start.checked_add(entry.compressed).ok_or(Part::Damaged)?;
    let raw = data.get(start..end).ok_or(Part::Truncated)?;
    let limit = PART_MAX.min(*budget);
    if entry.size > limit {
        return Err(Part::TooLarge);
    }
    let content = match entry.method {
        0 => {
            if raw.len() > limit {
                return Err(Part::TooLarge);
            }
            raw.to_vec()
        }
        8 => inflate::inflate(raw, limit).map_err(|problem| match problem {
            inflate::Error::Truncated => Part::Truncated,
            inflate::Error::Invalid => Part::Damaged,
            inflate::Error::TooLarge => Part::TooLarge,
        })?,
        _ => return Err(Part::Unsupported),
    };
    *budget = budget.saturating_sub(content.len());
    if content.len() != entry.size {
        return Err(Part::Damaged);
    }
    if crc32(&content) != entry.crc {
        return Err(Part::BadChecksum);
    }
    Ok(content)
}
