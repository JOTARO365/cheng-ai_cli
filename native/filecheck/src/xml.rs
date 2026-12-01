//! Is this XML well formed?  A small checker: tags close in order, attributes are
//! quoted, there is one root.  Document type definitions are not followed at all.

pub const DEPTH_MAX: usize = 400;

#[derive(Debug, PartialEq)]
pub enum Problem {
    Broken,
    Doctype,
    NotUtf8,
}

/// Calls `tag` with each element's name and attributes.
pub fn check(data: &[u8], tag: &mut dyn FnMut(&str, &[(&str, &str)])) -> Result<(), Problem> {
    let text = std::str::from_utf8(data).map_err(|_| Problem::NotUtf8)?;
    let mut rest = text.strip_prefix('\u{feff}').unwrap_or(text);
    let mut open: Vec<&str> = Vec::new();
    let mut roots = 0usize;
    loop {
        let Some(at) = rest.find('<') else {
            return if open.is_empty() && roots == 1 && rest.trim().is_empty() { Ok(()) } else { Err(Problem::Broken) };
        };
        if open.is_empty() && !rest[..at].trim().is_empty() {
            return Err(Problem::Broken);
        }
        rest = &rest[at + 1..];
        if let Some(after) = rest.strip_prefix("!--") {
            rest = &after[after.find("-->").ok_or(Problem::Broken)? + 3..];
        } else if let Some(after) = rest.strip_prefix("![CDATA[") {
            rest = &after[after.find("]]>").ok_or(Problem::Broken)? + 3..];
        } else if rest.starts_with('!') {
            return Err(Problem::Doctype);
        } else if let Some(after) = rest.strip_prefix('?') {
            rest = &after[after.find("?>").ok_or(Problem::Broken)? + 2..];
        } else if let Some(after) = rest.strip_prefix('/') {
            let end = after.find('>').ok_or(Problem::Broken)?;
            if open.pop() != Some(after[..end].trim_end()) {
                return Err(Problem::Broken);
            }
            rest = &after[end + 1..];
        } else {
            let (name, attributes, closed, after) = element(rest)?;
            if open.is_empty() {
                roots += 1;
                if roots > 1 {
                    return Err(Problem::Broken);
                }
            }
            tag(name, &attributes);
            if !closed {
                if open.len() >= DEPTH_MAX {
                    return Err(Problem::Broken);
                }
                open.push(name);
            }
            rest = after;
        }
    }
}

type Element<'a> = (&'a str, Vec<(&'a str, &'a str)>, bool, &'a str);

fn element(source: &str) -> Result<Element<'_>, Problem> {
    let stop = |c: char| c.is_whitespace() || c == '/' || c == '>' || c == '=';
    let end = source.find(stop).ok_or(Problem::Broken)?;
    let name = &source[..end];
    if name.is_empty() || name.contains(['<', '"', '\'', '&']) {
        return Err(Problem::Broken);
    }
    let mut rest = source[end..].trim_start();
    let mut attributes = Vec::new();
    loop {
        if let Some(after) = rest.strip_prefix("/>") {
            return Ok((name, attributes, true, after));
        }
        if let Some(after) = rest.strip_prefix('>') {
            return Ok((name, attributes, false, after));
        }
        let end = rest.find(stop).ok_or(Problem::Broken)?;
        let key = &rest[..end];
        if key.is_empty() || key.contains(['<', '"', '\'']) {
            return Err(Problem::Broken);
        }
        rest = rest[end..].trim_start().strip_prefix('=').ok_or(Problem::Broken)?.trim_start();
        let quote = rest.chars().next().filter(|&c| c == '"' || c == '\'').ok_or(Problem::Broken)?;
        let close = rest[1..].find(quote).ok_or(Problem::Broken)?;
        let value = &rest[1..1 + close];
        if value.contains('<') || attributes.len() >= 200 {
            return Err(Problem::Broken);
        }
        attributes.push((key, value));
        let after = &rest[close + 2..];
        if !(after.starts_with(char::is_whitespace) || after.starts_with('/') || after.starts_with('>')) {
            return Err(Problem::Broken);
        }
        rest = after.trim_start();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn run(text: &str) -> Result<(), Problem> {
        check(text.as_bytes(), &mut |_, _| {})
    }

    #[test]
    fn good_and_bad() {
        assert_eq!(run("<?xml version=\"1.0\"?>\n<a x=\"1\"><!-- <b> --><b/><![CDATA[<c>]]></a>"), Ok(()));
        for bad in ["", "<a>", "<a></b>", "<a/><b/>", "x<a/>", "<a x=1/>", "<a x=\"1\"y=\"2\"/>", "<a><b></a></b>"] {
            assert_eq!(run(bad), Err(Problem::Broken), "{bad}");
        }
        assert_eq!(run("<!DOCTYPE a [<!ENTITY x \"y\">]><a/>"), Err(Problem::Doctype));
        assert_eq!(run(&"<a>".repeat(500)), Err(Problem::Broken));
    }
}
