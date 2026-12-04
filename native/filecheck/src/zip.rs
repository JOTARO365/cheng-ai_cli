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
    pub time: u16,
    pub date: u16,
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
            time: u16_at(data, at + 12)?,
            date: u16_at(data, at + 14)?,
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
        let (time, date) = (u16_at(data, at + 10).unwrap_or(0), u16_at(data, at + 12).unwrap_or(0));
        found.push(Entry { name, method, flags, crc, time, date, compressed: compressed as usize, size: size as usize, offset: at });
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

/// The stored (still compressed) bytes of one part, if they are all there.
pub fn raw<'a>(data: &'a [u8], entry: &Entry) -> Option<&'a [u8]> {
    if u32_at(data, entry.offset)? != 0x0403_4b50 {
        return None;
    }
    let start = entry.offset + 30 + usize::from(u16_at(data, entry.offset + 26)?) + usize::from(u16_at(data, entry.offset + 28)?);
    data.get(start..start.checked_add(entry.compressed)?)
}

/// The content of one part, checked.  `budget` is what may still be unpacked.
pub fn read(data: &[u8], entry: &Entry, budget: &mut usize) -> Result<Vec<u8>, Part> {
    match read_loose(data, entry, budget)? {
        (content, true) => Ok(content),
        (_, false) => Err(Part::BadChecksum),
    }
}

/// Like `read`, but a part whose bytes unpack to the right size with the wrong stored
/// checksum is returned too, with `false`.  Anything else wrong is still an error.
pub fn read_loose(data: &[u8], entry: &Entry, budget: &mut usize) -> Result<(Vec<u8>, bool), Part> {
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
    // A part may unpack to no more than the size its own header declares: a stream that goes on
    // past it is damaged, and the work is stopped there rather than at the large general limit.
    let cap = entry.size.min(limit);
    let mut spent = 0usize;
    let result = match entry.method {
        0 => {
            if raw.len() > cap {
                spent = cap;
                Err(Part::TooLarge)
            } else {
                spent = raw.len();
                Ok(raw.to_vec())
            }
        }
        8 => match inflate::inflate(raw, cap) {
            Ok(content) => {
                spent = content.len();
                Ok(content)
            }
            Err(problem) => {
                spent = cap;                          // work was done up to the cap: it counts, so a failing part cannot restart the allowance
                Err(match problem {
                    inflate::Error::Truncated => Part::Truncated,
                    inflate::Error::Invalid => Part::Damaged,
                    inflate::Error::TooLarge => Part::Damaged,   // longer than it declared
                })
            }
        },
        _ => Err(Part::Unsupported),
    };
    *budget = budget.saturating_sub(spent.max(1));
    let content = result?;
    if content.len() != entry.size {
        return Err(Part::Damaged);
    }
    let good = crc32(&content) == entry.crc;
    Ok((content, good))
}

/// One part to be written into a new archive.
pub struct Out<'a> {
    pub name: &'a str,
    pub method: u16,
    pub flags: u16,
    pub crc: u32,
    pub size: usize,
    pub time: u16,
    pub date: u16,
    pub stored: std::borrow::Cow<'a, [u8]>,
}

fn put16(out: &mut Vec<u8>, v: u16) {
    out.extend_from_slice(&v.to_le_bytes());
}

fn put32(out: &mut Vec<u8>, v: u32) {
    out.extend_from_slice(&v.to_le_bytes());
}

/// A whole new archive with a fresh table of contents, or why not.
pub fn write(parts: &[Out], limit: usize) -> Result<Vec<u8>, &'static str> {
    if parts.len() > 0xffff {
        return Err("too_large");
    }
    let mut out: Vec<u8> = Vec::new();
    let mut central: Vec<u8> = Vec::new();
    for part in parts {
        let flags = part.flags & 0x0800;
        let offset = out.len();
        if offset >= 0xffff_ffff || part.stored.len() >= 0xffff_ffff || part.size >= 0xffff_ffff || part.name.len() > 0xffff {
            return Err("too_large");
        }
        let name = part.name.as_bytes();
        put32(&mut out, 0x0403_4b50);
        put16(&mut out, 20);
        put16(&mut out, flags);
        put16(&mut out, part.method);
        put16(&mut out, part.time);
        put16(&mut out, part.date);
        put32(&mut out, part.crc);
        put32(&mut out, part.stored.len() as u32);
        put32(&mut out, part.size as u32);
        put16(&mut out, name.len() as u16);
        put16(&mut out, 0);
        out.extend_from_slice(name);
        out.extend_from_slice(&part.stored);
        put32(&mut central, 0x0201_4b50);
        put16(&mut central, 20);
        put16(&mut central, 20);
        put16(&mut central, flags);
        put16(&mut central, part.method);
        put16(&mut central, part.time);
        put16(&mut central, part.date);
        put32(&mut central, part.crc);
        put32(&mut central, part.stored.len() as u32);
        put32(&mut central, part.size as u32);
        put16(&mut central, name.len() as u16);
        put16(&mut central, 0);
        put16(&mut central, 0);
        put16(&mut central, 0);
        put16(&mut central, 0);
        put32(&mut central, 0);
        put32(&mut central, offset as u32);
        central.extend_from_slice(name);
        if out.len() + central.len() > limit {
            return Err("too_large");
        }
    }
    let directory_at = out.len();
    out.extend_from_slice(&central);
    put32(&mut out, 0x0605_4b50);
    put16(&mut out, 0);
    put16(&mut out, 0);
    put16(&mut out, parts.len() as u16);
    put16(&mut out, parts.len() as u16);
    put32(&mut out, central.len() as u32);
    put32(&mut out, directory_at as u32);
    put16(&mut out, 0);
    // The result must read back whole.
    let again = directory(&out).ok_or("self_check")?;
    let mut budget = TOTAL_MAX;
    for entry in &again {
        if !entry.name.ends_with('/') && read(&out, entry, &mut budget).is_err() {
            return Err("self_check");
        }
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// One archive part with a local header, a DEFLATE "stored block" of `real` bytes, and an entry
    /// that declares `declared` bytes.
    fn part(real: usize, declared: usize) -> (Vec<u8>, Entry) {
        let mut data = Vec::new();
        data.extend_from_slice(&0x0403_4b50u32.to_le_bytes());
        data.extend_from_slice(&[0u8; 22]);
        data.extend_from_slice(&0u16.to_le_bytes()); // name length
        data.extend_from_slice(&0u16.to_le_bytes()); // extra length
        let mut stream = vec![1u8];
        stream.extend_from_slice(&(real as u16).to_le_bytes());
        stream.extend_from_slice(&(!(real as u16)).to_le_bytes());
        stream.extend(std::iter::repeat(b'a').take(real));
        let entry = Entry { name: String::new(), method: 8, flags: 0, crc: 0, time: 0, date: 0, compressed: stream.len(), size: declared, offset: 0 };
        data.extend_from_slice(&stream);
        (data, entry)
    }

    #[test]
    fn a_stream_longer_than_declared_is_stopped_at_the_declared_size_and_charged() {
        let (data, entry) = part(5000, 10);
        let mut budget = 1 << 20;
        assert_eq!(read_loose(&data, &entry, &mut budget).err(), Some(Part::Damaged));
        assert_eq!(budget, (1 << 20) - 10, "the work done is taken from the budget even though the part failed");
    }

    #[test]
    fn failing_parts_cannot_restart_the_allowance() {
        let (data, entry) = part(5000, 100);
        let mut budget = 250;
        let mut results = Vec::new();
        for _ in 0..5 {
            results.push(read_loose(&data, &entry, &mut budget).err());
        }
        // two parts did 100 bytes of work each and failed; the allowance is then too small for a third,
        // which is refused before any work is done: failing parts cannot start over with a fresh allowance
        assert_eq!(budget, 50);
        assert_eq!(&results[..2], &[Some(Part::Damaged), Some(Part::Damaged)]);
        assert!(results[2..].iter().all(|r| *r == Some(Part::TooLarge)));
    }

    #[test]
    fn an_honest_part_still_reads() {
        let (data, mut entry) = part(20, 20);
        entry.crc = crc32(&[b'a'; 20]);
        let mut budget = 1000;
        let (content, good) = read_loose(&data, &entry, &mut budget).unwrap();
        assert_eq!((content.len(), good, budget), (20, true, 980));
    }
}
