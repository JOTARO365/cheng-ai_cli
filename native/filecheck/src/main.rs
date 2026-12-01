//! filecheck <extension>  <  file
//!
//! Reads one untrusted file from standard input and writes one JSON report to
//! standard output.  It opens no file, starts no program and uses no network.
//! Exit 0: a report was written.  2: bad use.  3: could not give up its rights.
#![deny(unsafe_code)]

mod cells;
mod check;
mod inflate;
mod lockdown;
mod report;
mod xml;
mod zip;

use std::io::{Read, Write};

const INPUT_MAX: u64 = 20 * 1024 * 1024;

fn main() {
    let extension = std::env::args().nth(1).unwrap_or_default().to_ascii_lowercase();
    if extension.len() > 8 || !extension.bytes().all(|b| b.is_ascii_alphanumeric()) {
        std::process::exit(2);
    }
    // Before a single byte of the file is read.
    if cfg!(windows) && !lockdown::lower() {
        std::process::exit(3);
    }
    let mut data = Vec::new();
    if std::io::stdin().lock().take(INPUT_MAX + 1).read_to_end(&mut data).is_err() || data.len() as u64 > INPUT_MAX {
        std::process::exit(2);
    }
    let out = check::run(&data, &extension).json(data.len());
    if std::io::stdout().lock().write_all(out.as_bytes()).is_err() {
        std::process::exit(2);
    }
}
