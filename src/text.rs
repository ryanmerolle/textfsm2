//! String helpers that reproduce `CPython` `str` semantics exactly.
//!
//! `TextFSM`'s behaviour is defined in terms of Python string methods
//! (`str.rstrip()`, `str.splitlines()`, `\s` / `\w` in `re`), so the Rust core
//! must agree with them character for character.

/// `str.isspace()` for a single character.
///
/// Rust's `char::is_whitespace` implements the Unicode `White_Space` property.
/// `CPython` additionally treats the ASCII information separators U+001C..U+001F
/// as whitespace (bidirectional class B/S).
#[inline]
pub fn py_isspace(c: char) -> bool {
    c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c)
}

/// `str.rstrip()` with no arguments.
#[inline]
pub fn py_rstrip(s: &str) -> &str {
    s.trim_end_matches(py_isspace)
}

/// `str.strip()` with no arguments.
#[inline]
pub fn py_strip(s: &str) -> &str {
    s.trim_matches(py_isspace)
}

/// Python's `\w` for template-structure checks (state names, actions).
///
/// Returns `None` for non-ASCII characters: the exact `CPython` answer depends
/// on its Unicode database, so callers hand such templates to the reference
/// Python implementation instead of guessing.
#[inline]
pub fn py_isword(c: char) -> Option<bool> {
    if c.is_ascii() {
        Some(c.is_ascii_alphanumeric() || c == '_')
    } else {
        None
    }
}

/// Iterator equivalent to `str.splitlines()` (without `keepends`).
pub struct SplitLines<'a> {
    rest: &'a str,
}

pub fn splitlines(s: &str) -> SplitLines<'_> {
    SplitLines { rest: s }
}

#[inline]
fn is_line_break(c: char) -> bool {
    matches!(
        c,
        '\n' | '\r'
            | '\u{0b}'
            | '\u{0c}'
            | '\u{1c}'
            | '\u{1d}'
            | '\u{1e}'
            | '\u{85}'
            | '\u{2028}'
            | '\u{2029}'
    )
}

impl<'a> Iterator for SplitLines<'a> {
    type Item = &'a str;

    fn next(&mut self) -> Option<&'a str> {
        if self.rest.is_empty() {
            return None;
        }
        let bytes = self.rest.as_bytes();
        // Fast scan: all line breaks other than \n and \r are non-ASCII or
        // ASCII control characters below 0x20, so skip ordinary bytes quickly.
        let mut i = 0;
        while i < bytes.len() {
            let b = bytes[i];
            if (0x20..0x80).contains(&b) {
                i += 1;
                continue;
            }
            #[expect(
                clippy::expect_used,
                reason = "i < len and only ever advances by whole characters"
            )]
            let c = self.rest[i..].chars().next().expect("a character at i");
            if is_line_break(c) {
                let line = &self.rest[..i];
                let mut end = i + c.len_utf8();
                if c == '\r' && bytes.get(end) == Some(&b'\n') {
                    end += 1;
                }
                self.rest = &self.rest[end..];
                return Some(line);
            }
            i += c.len_utf8();
        }
        let line = self.rest;
        self.rest = "";
        Some(line)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn split(s: &str) -> Vec<&str> {
        splitlines(s).collect()
    }

    #[test]
    fn splitlines_matches_python() {
        assert_eq!(split(""), Vec::<&str>::new());
        assert_eq!(split("a"), vec!["a"]);
        assert_eq!(split("a\n"), vec!["a"]);
        assert_eq!(split("a\n\n"), vec!["a", ""]);
        assert_eq!(
            split("a\r\nb\rc\x0bd\x1ce\u{2028}f"),
            vec!["a", "b", "c", "d", "e", "f"]
        );
        assert_eq!(split("\n"), vec![""]);
        assert_eq!(split("x\r\r\ny"), vec!["x", "", "y"]);
    }

    #[test]
    fn strip_matches_python() {
        assert_eq!(py_rstrip("ab \t\x1f\u{a0}"), "ab");
        assert_eq!(py_strip("\u{3000} ab "), "ab");
    }
}
