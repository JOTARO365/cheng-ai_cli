//! DEFLATE decompression (RFC 1951) with a limit on how much may come out.
//! Bad input ends in an error, never in a panic or an unbounded loop.

#[derive(Debug, PartialEq)]
pub enum Error {
    Truncated,
    Invalid,
    TooLarge,
}

struct Bits<'a> {
    data: &'a [u8],
    at: usize,
    held: u32,
    count: u32,
}

impl<'a> Bits<'a> {
    fn take(&mut self, n: u32) -> Result<u32, Error> {
        while self.count < n {
            let byte = *self.data.get(self.at).ok_or(Error::Truncated)?;
            self.at += 1;
            self.held |= u32::from(byte) << self.count;
            self.count += 8;
        }
        let value = self.held & ((1u32 << n) - 1);
        self.held >>= n;
        self.count -= n;
        Ok(value)
    }
}

/// Canonical Huffman code: how many codes of each length, and symbols in order.
struct Table {
    counts: [u16; 16],
    symbols: Vec<u16>,
}

impl Table {
    fn new(lengths: &[u8]) -> Result<Table, Error> {
        let mut counts = [0u16; 16];
        for &length in lengths {
            counts[usize::from(length)] += 1;
        }
        counts[0] = 0;
        // More codes than the lengths allow is not a code at all.
        let mut left: i32 = 1;
        for &count in &counts[1..] {
            left = left * 2 - i32::from(count);
            if left < 0 {
                return Err(Error::Invalid);
            }
        }
        let mut offsets = [0usize; 16];
        for length in 1..15 {
            offsets[length + 1] = offsets[length] + usize::from(counts[length]);
        }
        let mut symbols = vec![0u16; lengths.len()];
        for (symbol, &length) in lengths.iter().enumerate() {
            if length != 0 {
                let slot = &mut offsets[usize::from(length)];
                symbols[*slot] = symbol as u16;
                *slot += 1;
            }
        }
        Ok(Table { counts, symbols })
    }

    fn read(&self, bits: &mut Bits) -> Result<u16, Error> {
        let (mut code, mut first, mut index) = (0i32, 0i32, 0i32);
        for length in 1..16 {
            code |= bits.take(1)? as i32;
            let count = i32::from(self.counts[length]);
            if code - first < count {
                return self.symbols.get((index + code - first) as usize).copied().ok_or(Error::Invalid);
            }
            index += count;
            first = (first + count) * 2;
            code *= 2;
        }
        Err(Error::Invalid)
    }
}

const LENGTH_BASE: [u16; 29] = [3, 4, 5, 6, 7, 8, 9, 10, 11, 13, 15, 17, 19, 23, 27, 31, 35, 43, 51, 59, 67, 83, 99,
    115, 131, 163, 195, 227, 258];
const LENGTH_EXTRA: [u8; 29] = [0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 2, 2, 2, 2, 3, 3, 3, 3, 4, 4, 4, 4, 5, 5, 5, 5, 0];
const DISTANCE_BASE: [u16; 30] = [1, 2, 3, 4, 5, 7, 9, 13, 17, 25, 33, 49, 65, 97, 129, 193, 257, 385, 513, 769,
    1025, 1537, 2049, 3073, 4097, 6145, 8193, 12289, 16385, 24577];
const DISTANCE_EXTRA: [u8; 30] = [0, 0, 0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6, 7, 7, 8, 8, 9, 9, 10, 10, 11, 11,
    12, 12, 13, 13];

fn fixed() -> Result<(Table, Table), Error> {
    let mut lengths = [0u8; 288];
    for (symbol, length) in lengths.iter_mut().enumerate() {
        *length = match symbol {
            0..=143 => 8,
            144..=255 => 9,
            256..=279 => 7,
            _ => 8,
        };
    }
    Ok((Table::new(&lengths)?, Table::new(&[5u8; 30])?))
}

fn dynamic(bits: &mut Bits) -> Result<(Table, Table), Error> {
    let literals = bits.take(5)? as usize + 257;
    let distances = bits.take(5)? as usize + 1;
    let codes = bits.take(4)? as usize + 4;
    if literals > 286 || distances > 30 {
        return Err(Error::Invalid);
    }
    const ORDER: [usize; 19] = [16, 17, 18, 0, 8, 7, 9, 6, 10, 5, 11, 4, 12, 3, 13, 2, 14, 1, 15];
    let mut short = [0u8; 19];
    for &slot in ORDER.iter().take(codes) {
        short[slot] = bits.take(3)? as u8;
    }
    let short = Table::new(&short)?;
    let mut lengths = vec![0u8; literals + distances];
    let mut at = 0;
    while at < lengths.len() {
        let symbol = short.read(bits)?;
        let (value, times) = match symbol {
            0..=15 => (symbol as u8, 1),
            16 => (*lengths[..at].last().ok_or(Error::Invalid)?, 3 + bits.take(2)?),
            17 => (0, 3 + bits.take(3)?),
            18 => (0, 11 + bits.take(7)?),
            _ => return Err(Error::Invalid),
        };
        for _ in 0..times {
            *lengths.get_mut(at).ok_or(Error::Invalid)? = value;
            at += 1;
        }
    }
    if lengths[256] == 0 {
        return Err(Error::Invalid);
    }
    Ok((Table::new(&lengths[..literals])?, Table::new(&lengths[literals..])?))
}

pub fn inflate(data: &[u8], limit: usize) -> Result<Vec<u8>, Error> {
    let mut bits = Bits { data, at: 0, held: 0, count: 0 };
    let mut out: Vec<u8> = Vec::new();
    loop {
        let last = bits.take(1)? == 1;
        match bits.take(2)? {
            0 => {
                bits.held = 0;
                bits.count = 0;
                let head = data.get(bits.at..bits.at + 4).ok_or(Error::Truncated)?;
                let length = u16::from_le_bytes([head[0], head[1]]);
                if length != !u16::from_le_bytes([head[2], head[3]]) {
                    return Err(Error::Invalid);
                }
                let start = bits.at + 4;
                let stored = data.get(start..start + usize::from(length)).ok_or(Error::Truncated)?;
                if out.len() + stored.len() > limit {
                    return Err(Error::TooLarge);
                }
                out.extend_from_slice(stored);
                bits.at = start + stored.len();
            }
            kind @ (1 | 2) => {
                let (literals, distances) = if kind == 1 { fixed()? } else { dynamic(&mut bits)? };
                loop {
                    let symbol = literals.read(&mut bits)?;
                    if symbol < 256 {
                        if out.len() >= limit {
                            return Err(Error::TooLarge);
                        }
                        out.push(symbol as u8);
                    } else if symbol == 256 {
                        break;
                    } else {
                        let at = usize::from(symbol - 257);
                        let base = *LENGTH_BASE.get(at).ok_or(Error::Invalid)?;
                        let length = usize::from(base) + bits.take(u32::from(LENGTH_EXTRA[at]))? as usize;
                        let at = usize::from(distances.read(&mut bits)?);
                        let base = *DISTANCE_BASE.get(at).ok_or(Error::Invalid)?;
                        let distance = usize::from(base) + bits.take(u32::from(DISTANCE_EXTRA[at]))? as usize;
                        if distance > out.len() {
                            return Err(Error::Invalid);
                        }
                        if out.len() + length > limit {
                            return Err(Error::TooLarge);
                        }
                        for _ in 0..length {
                            let byte = out[out.len() - distance];
                            out.push(byte);
                        }
                    }
                }
            }
            _ => return Err(Error::Invalid),
        }
        if last {
            return Ok(out);
        }
    }
}

pub fn crc32(data: &[u8]) -> u32 {
    let mut table = [0u32; 256];
    for (n, slot) in table.iter_mut().enumerate() {
        let mut value = n as u32;
        for _ in 0..8 {
            value = if value & 1 == 1 { 0xedb8_8320 ^ (value >> 1) } else { value >> 1 };
        }
        *slot = value;
    }
    !data.iter().fold(!0u32, |crc, &byte| table[((crc ^ u32::from(byte)) & 0xff) as usize] ^ (crc >> 8))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn stored_and_fixed_blocks() {
        assert_eq!(inflate(&[1, 3, 0, 252, 255, b'a', b'b', b'c'], 10).unwrap(), b"abc");
        assert_eq!(inflate(&[3, 0], 10).unwrap(), b"");
        assert_eq!(crc32(b"123456789"), 0xcbf4_3926);
    }

    #[test]
    fn limits_and_rubbish() {
        assert_eq!(inflate(&[1, 3, 0, 252, 255, b'a', b'b', b'c'], 2), Err(Error::TooLarge));
        assert_eq!(inflate(&[], 10), Err(Error::Truncated));
        assert_eq!(inflate(&[7, 0, 0], 10), Err(Error::Invalid));
    }
}
