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
mod pdf;
mod pdftext;
mod report;
mod rescue;
mod restore;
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
    let out: Vec<u8> = match extension.as_str() {
        "propose" => restore::propose(&data)
            .unwrap_or_else(|| "{\"v\":1,\"sheets\":[],\"proposed\":0,\"error\":\"not_readable\"}".to_string())
            .into_bytes(),
        "apply" => apply(&data),
        "rescue" => match rescue::rescue(&data) {
            Ok(done) => {
                let mut out = done.json().into_bytes();
                out.extend_from_slice(&done.file);
                out
            }
            Err(why) => format!("{{\"v\":1,\"ok\":false,\"why\":\"{why}\"}}\n").into_bytes(),
        },
        _ => check::run(&data, &extension).json(data.len()).into_bytes(),
    };
    if std::io::stdout().lock().write_all(&out).is_err() {
        std::process::exit(2);
    }
}

/// stdin: a first line of "part!CELL part!CELL ...", then the file.  stdout: one line
/// of JSON, and when it says ok, the new file after it.
fn apply(data: &[u8]) -> Vec<u8> {
    let refuse = |why: &str| format!("{{\"v\":1,\"ok\":false,\"why\":\"{why}\"}}\n").into_bytes();
    let Some(line_end) = data.iter().take(16 * 1024).position(|&b| b == b'\n') else { return refuse("bad_request") };
    let Ok(line) = std::str::from_utf8(&data[..line_end]) else { return refuse("bad_request") };
    let mut wanted = Vec::new();
    for item in line.split(' ').filter(|s| !s.is_empty()) {
        let Some((part, cell)) = item.split_once('!') else { return refuse("bad_request") };
        if restore_cell(cell).is_none() || !part.starts_with("xl/worksheets/sheet") || part.len() > 80 {
            return refuse("bad_request");
        }
        wanted.push((part.to_string(), cell.to_string()));
    }
    match restore::apply(&data[line_end + 1..], &wanted) {
        Ok((file, changed)) => {
            let mut out = format!("{{\"v\":1,\"ok\":true,\"changed\":{changed},\"size\":{}}}\n", file.len()).into_bytes();
            out.extend_from_slice(&file);
            out
        }
        Err(why) => refuse(why),
    }
}

fn restore_cell(cell: &str) -> Option<()> {
    cells::place(cell).map(|_| ())
}
