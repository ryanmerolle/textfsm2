//! Translation of Python `re` syntax into `regex` / `fancy-regex` syntax.
//!
//! Every pattern handed to this module has already been accepted by `CPython`'s
//! `re.compile`, so the translator only has to be correct for valid input. Its
//! job is to preserve the *meaning* of the Python pattern:
//!
//! * capture groups keep their Python numbering (every capturing group is
//!   emitted as `(?P<gN>...)`, so names never need to be valid Rust names);
//! * Python literal quirks (`{` that is not a quantifier, `\<`, `[` inside a
//!   class, `{,n}`) become explicit literals or quantifiers;
//! * `\s`, `\Z` and octal / `\x` / `\u` escapes get their Python meaning;
//! * the `a` (ASCII) flag is expanded into explicit ASCII classes.
//!
//! Anything that cannot be expressed faithfully returns `Err(Unsupported)` and
//! the caller falls back to `CPython`'s own engine for that pattern.

use std::fmt::Write as _;
#[derive(Debug)]
pub struct Translation {
    /// Pattern in Rust regex syntax (not anchored).
    pub pattern: String,
    /// Number of capturing groups, Python numbering.
    pub groups: usize,
    /// Named groups as (name, group index) in definition order.
    pub names: Vec<(String, usize)>,
    /// Uses constructs only `fancy-regex` supports (lookaround, backrefs,
    /// atomic groups, possessive quantifiers, conditionals).
    pub fancy: bool,
    /// Uses constructs whose meaning on non-ASCII text depends on Unicode
    /// tables that may differ between `CPython` and the Rust crates (`\w`,
    /// `\d`, word boundaries, case-insensitive matching).
    pub unicode_sensitive: bool,
    /// A quantifier can repeat a sub-expression that matches the empty
    /// string. Backtracking engines and automata agree on *whether* such a
    /// pattern matches but may report different spans and captures, so
    /// `CPython` must evaluate it whenever captures are needed.
    pub empty_loop: bool,
    /// Must always be evaluated by `CPython` (possessive quantifiers and atomic
    /// groups, which can change whether a match exists at all).
    pub python_only: bool,
    /// Uses `\B`. `CPython` 3.14 made `\B` match the empty string, as the
    /// Rust crates always have; on older Pythons it does not, so the engine
    /// lets `CPython` evaluate the pattern there (see
    /// `engine::set_nonword_boundary_matches_empty`).
    pub nonword_boundary: bool,
}

#[derive(Debug)]
pub struct Unsupported(pub &'static str);

/// Python's definition of `\s` (`str.isspace`) as a class body.
/// The value of an ASCII digit, `'0'..='9'`. Callers have already matched
/// or filtered the character as a digit, so this cannot fail (unlike
/// `char::to_digit`, which returns an `Option` to unwrap).
fn digit_value(c: char) -> u32 {
    debug_assert!(c.is_ascii_digit(), "not an ASCII digit: {c:?}");
    u32::from(c) - u32::from('0')
}

const PY_SPACE_BODY: &str = r"\s\x{1C}-\x{1F}";
/// ASCII-mode bodies.
const ASCII_WORD_BODY: &str = "0-9A-Za-z_";
const ASCII_DIGIT_BODY: &str = "0-9";
/// `\s` under Python's `a` flag.
const ASCII_SPACE_BODY: &str = r"\t\n\x{0B}\x{0C}\r\x{20}";
/// Unicode-mode `\s` restricted to ASCII characters (str.isspace).
const ASCII_PY_SPACE_BODY: &str = r"\t\n\x{0B}\x{0C}\r\x{20}\x{1C}-\x{1F}";

#[derive(Clone, Copy, PartialEq, Eq)]
enum GroupKind {
    Normal,
    /// Lookaround or conditional: zero-width / conservatively nullable.
    ZeroWidth,
}

struct Frame {
    ascii: bool,
    kind: GroupKind,
    saved_cur: bool,
    saved_alt: bool,
}

struct Translator<'a> {
    src: &'a str,
    chars: Vec<char>,
    pos: usize,
    out: String,
    groups: usize,
    names: Vec<(String, usize)>,
    fancy: bool,
    unicode_sensitive: bool,
    ascii: bool,
    /// Translate for ASCII-only input: every category becomes its exact
    /// ASCII equivalent, so the result can be compiled as a small byte-mode
    /// automaton.
    ascii_input: bool,
    frames: Vec<Frame>,
    empty_loop: bool,
    python_only: bool,
    nonword_boundary: bool,
    /// Backreferences or conditionals: matching depends on captures.
    capture_refs: bool,
    // Nullability tracking (can the expression so far match ""?).
    cur_nullable: bool,
    alt_nullable: bool,
    prev_nullable: bool,
    atom_nullable: Option<bool>,
}

enum FastAtom {
    Char(u8),
    Class,
}

fn fast_class_atom(bytes: &[u8], pos: &mut usize) -> Option<FastAtom> {
    let ch = *bytes.get(*pos)?;
    *pos += 1;
    if ch == b'\\' {
        let esc = *bytes.get(*pos)?;
        *pos += 1;
        Some(match esc {
            b'd' | b'D' | b'w' | b'W' | b's' | b'S' => FastAtom::Class,
            b'a' => FastAtom::Char(0x07),
            b'b' => FastAtom::Char(0x08),
            b't' => FastAtom::Char(0x09),
            b'n' => FastAtom::Char(0x0A),
            b'v' => FastAtom::Char(0x0B),
            b'f' => FastAtom::Char(0x0C),
            b'r' => FastAtom::Char(0x0D),
            other if other.is_ascii_punctuation() => FastAtom::Char(other),
            _ => return None,
        })
    } else if ch == b'[' {
        // Delegate nested '[' to CPython (FutureWarning / set ops).
        None
    } else {
        Some(FastAtom::Char(ch))
    }
}

/// Fast-path validation for the proven-safe ASCII subset of Python `re`.
///
/// Returns `Some((groups, groupindex))` only when `src` is guaranteed to be
/// accepted by `CPython`'s `re.compile` with the exact same group count and
/// named-group indices. Any pattern outside this subset (or potentially invalid)
/// returns `None` so the caller delegates to `CPython`.
pub fn validate_fast(src: &str) -> Option<(usize, Vec<(String, usize)>)> {
    if !src.is_ascii() {
        return None;
    }
    let bytes = src.as_bytes();
    let mut pos = 0usize;
    let mut depth = 0usize;
    let mut groups = 0usize;
    let mut groupindex: Vec<(String, usize)> = Vec::new();
    let mut can_quantify = false;

    while pos < bytes.len() {
        match bytes[pos] {
            b'\\' => {
                pos += 1;
                let esc = *bytes.get(pos)?;
                pos += 1;
                match esc {
                    b'd' | b'D' | b'w' | b'W' | b's' | b'S' | b'n' | b't' | b'r' | b'f' | b'v'
                    | b'a' => can_quantify = true,
                    b'A' | b'Z' | b'b' | b'B' => can_quantify = false,
                    ch if ch.is_ascii_punctuation() => can_quantify = true,
                    _ => return None,
                }
            }
            b'[' => {
                pos += 1;
                if bytes.get(pos) == Some(&b'^') {
                    pos += 1;
                }
                let mut first = true;
                loop {
                    let cur = *bytes.get(pos)?;
                    if cur == b']' && !first {
                        pos += 1;
                        break;
                    }
                    first = false;
                    if cur != b'\\'
                        && matches!(cur, b'&' | b'~' | b'|')
                        && bytes.get(pos + 1) == Some(&cur)
                    {
                        return None;
                    }
                    let lo = fast_class_atom(bytes, &mut pos)?;
                    if bytes.get(pos) == Some(&b'-') {
                        let after = bytes.get(pos + 1).copied()?;
                        if after == b']' {
                            pos += 2;
                            break;
                        }
                        if after == b'-' {
                            return None;
                        }
                        pos += 1;
                        let hi = fast_class_atom(bytes, &mut pos)?;
                        match (lo, hi) {
                            (FastAtom::Char(lo_byte), FastAtom::Char(hi_byte))
                                if lo_byte <= hi_byte => {}
                            _ => return None,
                        }
                    }
                }
                can_quantify = true;
            }
            b'(' => {
                pos += 1;
                if depth >= 64 {
                    return None;
                }
                if bytes.get(pos) == Some(&b'?') {
                    pos += 1;
                    match bytes.get(pos)? {
                        b':' => {
                            pos += 1;
                            depth += 1;
                            can_quantify = false;
                        }
                        b'P' if bytes.get(pos + 1) == Some(&b'<') => {
                            pos += 2;
                            let name_start = pos;
                            while pos < bytes.len() && bytes[pos] != b'>' {
                                pos += 1;
                            }
                            if pos >= bytes.len() {
                                return None;
                            }
                            let name = &src[name_start..pos];
                            pos += 1; // '>'
                            let nb = name.as_bytes();
                            if nb.is_empty()
                                || !(nb[0] == b'_' || nb[0].is_ascii_alphabetic())
                                || !nb[1..]
                                    .iter()
                                    .all(|&ch| ch == b'_' || ch.is_ascii_alphanumeric())
                            {
                                return None;
                            }
                            if groupindex.iter().any(|(existing, _)| existing == name) {
                                return None;
                            }
                            groups += 1;
                            if groups > 200 {
                                return None;
                            }
                            groupindex.push((name.to_string(), groups));
                            depth += 1;
                            can_quantify = false;
                        }
                        _ => return None,
                    }
                } else {
                    groups += 1;
                    if groups > 200 {
                        return None;
                    }
                    depth += 1;
                    can_quantify = false;
                }
            }
            b')' => {
                pos += 1;
                if depth == 0 {
                    return None;
                }
                depth -= 1;
                can_quantify = true;
            }
            b'|' | b'^' | b'$' => {
                pos += 1;
                can_quantify = false;
            }
            b'*' | b'+' | b'?' => {
                pos += 1;
                if !can_quantify {
                    return None;
                }
                if bytes.get(pos) == Some(&b'?') {
                    pos += 1;
                } else if bytes.get(pos) == Some(&b'+') {
                    return None;
                }
                can_quantify = false;
            }
            b'{' => {
                let mut scan = pos + 1;
                let lo_start = scan;
                while scan < bytes.len() && bytes[scan].is_ascii_digit() {
                    scan += 1;
                }
                let lo_str = &src[lo_start..scan];
                let mut has_comma = false;
                let mut hi_str = "";
                if bytes.get(scan) == Some(&b',') {
                    has_comma = true;
                    scan += 1;
                    let hi_start = scan;
                    while scan < bytes.len() && bytes[scan].is_ascii_digit() {
                        scan += 1;
                    }
                    hi_str = &src[hi_start..scan];
                }
                if bytes.get(scan) == Some(&b'}') && (has_comma || !lo_str.is_empty()) {
                    if !can_quantify || (lo_str.is_empty() && hi_str.is_empty()) {
                        return None;
                    }
                    let lo: u32 = if lo_str.is_empty() {
                        0
                    } else {
                        lo_str.parse().ok()?
                    };
                    if lo > 65534 {
                        return None;
                    }
                    if has_comma && !hi_str.is_empty() {
                        let hi: u32 = hi_str.parse().ok()?;
                        if hi > 65534 || lo > hi {
                            return None;
                        }
                    }
                    pos = scan + 1;
                    if bytes.get(pos) == Some(&b'?') {
                        pos += 1;
                    } else if bytes.get(pos) == Some(&b'+') {
                        return None;
                    }
                    can_quantify = false;
                } else {
                    pos += 1;
                    can_quantify = true;
                }
            }
            _ => {
                pos += 1;
                can_quantify = true;
            }
        }
    }
    if depth != 0 {
        return None;
    }
    Some((groups, groupindex))
}

/// Translation valid for any input.
pub fn translate(src: &str) -> Result<Translation, Unsupported> {
    translate_mode(src, false)
}

/// Translation valid only for ASCII input (which lets `\w`, `\d`, `\s`,
/// `\b` and case-insensitivity use ASCII tables). Patterns containing
/// non-ASCII characters are not supported in this mode.
pub fn translate_ascii(src: &str) -> Result<Translation, Unsupported> {
    if !src.is_ascii() {
        return Err(Unsupported("non-ASCII pattern"));
    }
    translate_mode(src, true)
}

fn translate_mode(src: &str, ascii_input: bool) -> Result<Translation, Unsupported> {
    let mut t = Translator {
        src,
        chars: src.chars().collect(),
        pos: 0,
        out: String::with_capacity(src.len() + 16),
        groups: 0,
        names: Vec::new(),
        fancy: false,
        unicode_sensitive: false,
        ascii: false,
        ascii_input,
        frames: Vec::new(),
        empty_loop: false,
        python_only: false,
        nonword_boundary: false,
        capture_refs: false,
        cur_nullable: true,
        alt_nullable: false,
        prev_nullable: true,
        atom_nullable: None,
    };
    t.run()?;
    // With captures referenced inside the pattern, *whether* it matches can
    // depend on the path taken through an empty-matching loop.
    if t.empty_loop && t.capture_refs {
        t.python_only = true;
    }
    Ok(Translation {
        pattern: t.out,
        groups: t.groups,
        names: t.names,
        fancy: t.fancy,
        unicode_sensitive: t.unicode_sensitive,
        empty_loop: t.empty_loop,
        python_only: t.python_only,
        nonword_boundary: t.nonword_boundary,
    })
}

fn push_escaped_literal(out: &mut String, c: char) {
    // Escape anything that could be an operator in either crate's syntax.
    if c.is_ascii_punctuation() && c != '<' && c != '>' {
        out.push('\\');
        out.push(c);
    } else if c.is_control() || (c.is_whitespace() && c != ' ') {
        let _ = write!(out, "\\x{{{:X}}}", c as u32);
    } else {
        out.push(c);
    }
}

fn push_codepoint(out: &mut String, cp: u32) -> Result<(), Unsupported> {
    match char::from_u32(cp) {
        Some(c) => {
            push_escaped_literal(out, c);
            Ok(())
        }
        // Lone surrogates cannot occur in UTF-8 text.
        None => Err(Unsupported("surrogate code point")),
    }
}

/// Result of parsing a class escape: either a single code point usable in a
/// range, or a set (category) that is not.
enum ClassAtom {
    Char(u32),
    Set(String),
}

impl Translator<'_> {
    fn peek(&self) -> Option<char> {
        self.chars.get(self.pos).copied()
    }

    fn peek_at(&self, off: usize) -> Option<char> {
        self.chars.get(self.pos + off).copied()
    }

    fn run(&mut self) -> Result<(), Unsupported> {
        while let Some(c) = self.peek() {
            self.pos += 1;
            match c {
                '\\' => self.escape()?,
                '[' => {
                    self.class()?;
                    self.atom(false);
                }
                '(' => self.open_group()?,
                ')' => self.close_group(),
                '{' => self.brace()?,
                '*' | '+' | '?' => {
                    self.out.push(c);
                    match c {
                        '*' => self.quantified(0, None),
                        '+' => self.quantified(1, None),
                        _ => self.quantified(0, Some(1)),
                    }
                    self.quantifier_suffix();
                }
                '.' => {
                    self.out.push(c);
                    self.atom(false);
                }
                '^' | '$' => {
                    self.out.push(c);
                    self.atom(true);
                }
                '|' => {
                    self.out.push(c);
                    self.alt_nullable |= self.cur_nullable;
                    self.cur_nullable = true;
                    self.atom_nullable = None;
                }
                _ => {
                    push_escaped_literal(&mut self.out, c);
                    self.atom(false);
                }
            }
        }
        Ok(())
    }

    /// Records an atom (something a quantifier can apply to).
    fn atom(&mut self, nullable: bool) {
        self.prev_nullable = self.cur_nullable;
        self.atom_nullable = Some(nullable);
        self.cur_nullable &= nullable;
    }

    /// Applies a quantifier to the last atom.
    fn quantified(&mut self, min: u64, max: Option<u64>) {
        if let Some(a) = self.atom_nullable {
            if a && max.is_none_or(|m| m > 1) {
                self.empty_loop = true;
            }
            self.cur_nullable = self.prev_nullable && (min == 0 || a);
        }
    }

    fn push_frame(&mut self, kind: GroupKind) {
        self.frames.push(Frame {
            ascii: self.ascii,
            kind,
            saved_cur: self.cur_nullable,
            saved_alt: self.alt_nullable,
        });
        self.cur_nullable = true;
        self.alt_nullable = false;
        self.atom_nullable = None;
    }

    fn close_group(&mut self) {
        self.out.push(')');
        let nullable = self.alt_nullable || self.cur_nullable;
        if let Some(f) = self.frames.pop() {
            self.ascii = f.ascii;
            self.cur_nullable = f.saved_cur;
            self.alt_nullable = f.saved_alt;
            self.atom(nullable || f.kind == GroupKind::ZeroWidth);
        } else {
            self.atom(nullable);
        }
    }

    /// After a quantifier: `?` makes it lazy, `+` makes it possessive.
    fn quantifier_suffix(&mut self) {
        match self.peek() {
            Some('?') => {
                self.pos += 1;
                self.out.push('?');
            }
            Some('+') => {
                self.pos += 1;
                self.out.push('+');
                self.fancy = true;
                self.python_only = true;
            }
            _ => {}
        }
    }

    /// `{` is a quantifier only if it matches `{\d*(,\d*)?}` and is not `{}`.
    fn brace(&mut self) -> Result<(), Unsupported> {
        let start = self.pos;
        let mut i = self.pos;
        let mut lo = String::new();
        while let Some(c) = self.chars.get(i).filter(|c| c.is_ascii_digit()) {
            lo.push(*c);
            i += 1;
        }
        let mut hi: Option<String> = None;
        if self.chars.get(i) == Some(&',') {
            i += 1;
            let mut h = String::new();
            while let Some(c) = self.chars.get(i).filter(|c| c.is_ascii_digit()) {
                h.push(*c);
                i += 1;
            }
            hi = Some(h);
        }
        let is_quant = self.chars.get(i) == Some(&'}') && !(lo.is_empty() && hi.is_none());
        if !is_quant {
            // Literal '{'; everything after it is re-scanned normally.
            self.pos = start;
            self.out.push_str("\\{");
            self.atom(false);
            return Ok(());
        }
        self.pos = i + 1;
        let lo_n: u64 = if lo.is_empty() {
            0
        } else {
            lo.parse().map_err(|_| Unsupported("repeat"))?
        };
        let max = match hi {
            None => {
                let _ = write!(self.out, "{{{lo_n}}}");
                Some(lo_n)
            }
            Some(h) if h.is_empty() => {
                let _ = write!(self.out, "{{{lo_n},}}");
                None
            }
            Some(h) => {
                let hi_n: u64 = h.parse().map_err(|_| Unsupported("repeat"))?;
                let _ = write!(self.out, "{{{lo_n},{hi_n}}}");
                Some(hi_n)
            }
        };
        self.quantified(lo_n, max);
        self.quantifier_suffix();
        Ok(())
    }

    fn take_hex(&mut self, n: usize) -> Result<u32, Unsupported> {
        let mut v: u32 = 0;
        for _ in 0..n {
            let c = self.peek().ok_or(Unsupported("short hex escape"))?;
            let d = c.to_digit(16).ok_or(Unsupported("bad hex escape"))?;
            v = v
                .checked_mul(16)
                .and_then(|v| v.checked_add(d))
                .ok_or(Unsupported("hex"))?;
            self.pos += 1;
        }
        Ok(v)
    }

    fn category(&mut self, c: char, in_class: bool) -> String {
        // Returns text usable inside a class body when in_class, otherwise a
        // complete atom.
        let ascii = self.ascii || self.ascii_input;
        // \w and \d depend on the Unicode database (CPython and the regex
        // crate disagree on ~8k code points for \w, and on digits added in
        // newer Unicode versions). \s is exact: the whitespace set is stable.
        if !ascii && matches!(c, 'w' | 'W' | 'd' | 'D') {
            self.unicode_sensitive = true;
        }
        let ascii_space = if self.ascii {
            ASCII_SPACE_BODY
        } else {
            ASCII_PY_SPACE_BODY
        };
        let (body, negated) = match (c, ascii) {
            ('d', false) => (r"\d".to_string(), false),
            ('D', false) => (r"\d".to_string(), true),
            ('w', false) => (r"\w".to_string(), false),
            ('W', false) => (r"\w".to_string(), true),
            ('s', false) => (PY_SPACE_BODY.to_string(), false),
            ('S', false) => (PY_SPACE_BODY.to_string(), true),
            ('d', true) => (ASCII_DIGIT_BODY.to_string(), false),
            ('D', true) => (ASCII_DIGIT_BODY.to_string(), true),
            ('w', true) => (ASCII_WORD_BODY.to_string(), false),
            ('W', true) => (ASCII_WORD_BODY.to_string(), true),
            ('s', true) => (ascii_space.to_string(), false),
            ('S', true) => (ascii_space.to_string(), true),
            _ => unreachable!(),
        };
        match (in_class, negated) {
            (false, false) => format!("[{body}]"),
            (false, true) => format!("[^{body}]"),
            (true, false) => body,
            (true, true) => format!("[^{body}]"),
        }
    }

    fn push_cp(&mut self, cp: u32) -> Result<(), Unsupported> {
        if cp >= 0x80 && self.ascii_input {
            return Err(Unsupported("non-ASCII escape"));
        }
        push_codepoint(&mut self.out, cp)
    }

    /// Escape outside a character class. `self.pos` is just past the `\`.
    fn escape(&mut self) -> Result<(), Unsupported> {
        let c = self.peek().ok_or(Unsupported("trailing backslash"))?;
        self.pos += 1;
        let nullable = self.escape_inner(c)?;
        self.atom(nullable);
        Ok(())
    }

    /// Emits the translation of `\c`; returns whether the resulting atom can
    /// match the empty string (assertions, backreferences).
    fn escape_inner(&mut self, c: char) -> Result<bool, Unsupported> {
        match c {
            'A' => self.out.push_str(r"\A"),
            'Z' | 'z' => self.out.push_str(r"\z"),
            'b' | 'B' => {
                if c == 'B' {
                    self.nonword_boundary = true;
                }
                if self.ascii_input {
                    // On ASCII input every word-boundary flavour agrees.
                    self.out.push('\\');
                    self.out.push(c);
                } else if self.ascii {
                    self.out
                        .push_str(if c == 'b' { r"(?-u:\b)" } else { r"(?-u:\B)" });
                } else {
                    self.unicode_sensitive = true;
                    self.out.push('\\');
                    self.out.push(c);
                }
            }
            'd' | 'D' | 'w' | 'W' | 's' | 'S' => {
                let atom = self.category(c, false);
                self.out.push_str(&atom);
            }
            'n' | 't' | 'r' | 'f' | 'v' | 'a' => {
                self.out.push('\\');
                self.out.push(c);
            }
            '\\' => self.out.push_str(r"\\"),
            'x' => {
                let v = self.take_hex(2)?;
                self.push_cp(v)?;
            }
            'u' => {
                let v = self.take_hex(4)?;
                self.push_cp(v)?;
            }
            'U' => {
                let v = self.take_hex(8)?;
                self.push_cp(v)?;
            }
            '0' => {
                // Octal escape: \0 followed by up to two more octal digits.
                let mut v: u32 = 0;
                for _ in 0..2 {
                    match self.peek().and_then(|d| d.to_digit(8)) {
                        Some(d) => {
                            v = v * 8 + d;
                            self.pos += 1;
                        }
                        None => break,
                    }
                }
                self.push_cp(v)?;
            }
            '1'..='9' => {
                // Octal escape (three octal digits) or group reference.
                let d1 = c;
                let d2 = self.peek().filter(char::is_ascii_digit);
                if let Some(d2c) = d2 {
                    let d3 = self.peek_at(1);
                    let octal = (
                        d1.to_digit(8),
                        d2c.to_digit(8),
                        d3.and_then(|d| d.to_digit(8)),
                    );
                    if let (Some(o1), Some(o2), Some(o3)) = octal {
                        self.pos += 2;
                        self.push_cp(o1 * 64 + o2 * 8 + o3)?;
                        return Ok(false);
                    }
                    self.pos += 1;
                    self.backref((digit_value(d1) * 10 + digit_value(d2c)) as usize);
                } else {
                    self.backref(digit_value(d1) as usize);
                }
                return Ok(true);
            }
            'N' => return Err(Unsupported("named unicode escape")),
            c if c.is_ascii_alphanumeric() => return Err(Unsupported("unknown escape")),
            c => push_escaped_literal(&mut self.out, c),
        }
        Ok(matches!(c, 'A' | 'Z' | 'z' | 'b' | 'B'))
    }

    fn backref(&mut self, n: usize) {
        self.fancy = true;
        self.capture_refs = true;
        let _ = write!(self.out, "(?:\\k<g{n}>)");
    }

    fn read_until(&mut self, end: char) -> Result<String, Unsupported> {
        let mut s = String::new();
        loop {
            let c = self.peek().ok_or(Unsupported("unterminated"))?;
            self.pos += 1;
            if c == end {
                return Ok(s);
            }
            s.push(c);
        }
    }

    fn group_number(&self, name: &str) -> Option<usize> {
        if let Ok(n) = name.parse::<usize>() {
            return Some(n);
        }
        self.names.iter().find(|(n, _)| n == name).map(|(_, i)| *i)
    }

    /// `self.pos` is just past `(`.
    fn open_group(&mut self) -> Result<(), Unsupported> {
        if self.peek() != Some('?') {
            self.groups += 1;
            self.push_frame(GroupKind::Normal);
            let _ = write!(self.out, "(?P<g{}>", self.groups);
            return Ok(());
        }
        self.pos += 1; // '?'
        let c = self.peek().ok_or(Unsupported("bad group"))?;
        match c {
            'P' => {
                self.pos += 1;
                match self.peek() {
                    Some('<') => {
                        self.pos += 1;
                        let name = self.read_until('>')?;
                        self.groups += 1;
                        self.names.push((name, self.groups));
                        self.push_frame(GroupKind::Normal);
                        let _ = write!(self.out, "(?P<g{}>", self.groups);
                    }
                    Some('=') => {
                        self.pos += 1;
                        let name = self.read_until(')')?;
                        let n = self
                            .group_number(&name)
                            .ok_or(Unsupported("backref name"))?;
                        self.backref(n);
                        self.atom(true);
                    }
                    _ => return Err(Unsupported("bad (?P")),
                }
            }
            ':' => {
                self.pos += 1;
                self.push_frame(GroupKind::Normal);
                self.out.push_str("(?:");
            }
            '#' => {
                self.pos += 1;
                self.read_until(')')?;
            }
            '=' | '!' => {
                self.pos += 1;
                self.fancy = true;
                self.push_frame(GroupKind::ZeroWidth);
                self.out.push_str("(?");
                self.out.push(c);
            }
            '<' => {
                self.pos += 1;
                let d = self.peek().ok_or(Unsupported("bad lookbehind"))?;
                if d != '=' && d != '!' {
                    return Err(Unsupported("bad (?<"));
                }
                self.pos += 1;
                self.fancy = true;
                self.push_frame(GroupKind::ZeroWidth);
                self.out.push_str("(?<");
                self.out.push(d);
            }
            '>' => {
                self.pos += 1;
                self.fancy = true;
                self.python_only = true;
                self.push_frame(GroupKind::Normal);
                self.out.push_str("(?>");
            }
            '(' => {
                self.pos += 1;
                let cond = self.read_until(')')?;
                let n = self.group_number(&cond).ok_or(Unsupported("conditional"))?;
                self.fancy = true;
                self.capture_refs = true;
                self.push_frame(GroupKind::ZeroWidth);
                let _ = write!(self.out, "(?({n})");
            }
            _ => self.flags()?,
        }
        Ok(())
    }

    /// Inline flags `(?aiLmsux)` or scoped `(?aiLmsux-imsx:...)`.
    fn flags(&mut self) -> Result<(), Unsupported> {
        let mut add = String::new();
        let mut del = String::new();
        let mut ascii_flag: Option<bool> = None;
        let mut neg = false;
        loop {
            let c = self.peek().ok_or(Unsupported("flags"))?;
            self.pos += 1;
            match c {
                'i' | 'm' | 's' => {
                    if c == 'i' {
                        self.unicode_sensitive = true;
                    }
                    if neg { del.push(c) } else { add.push(c) }
                }
                'a' => ascii_flag = Some(true),
                'u' => ascii_flag = Some(false),
                'x' => return Err(Unsupported("verbose flag")),
                'L' => return Err(Unsupported("locale flag")),
                '-' => neg = true,
                ')' => {
                    // Global flags (must be at the start of the pattern, as
                    // CPython enforces); applies to the remainder.
                    if let Some(a) = ascii_flag {
                        self.ascii = a;
                    }
                    if !add.is_empty() || !del.is_empty() {
                        self.out.push_str("(?");
                        self.out.push_str(&add);
                        if !del.is_empty() {
                            self.out.push('-');
                            self.out.push_str(&del);
                        }
                        self.out.push(')');
                    }
                    return Ok(());
                }
                ':' => {
                    self.push_frame(GroupKind::Normal);
                    if let Some(a) = ascii_flag {
                        self.ascii = a;
                    }
                    self.out.push_str("(?");
                    self.out.push_str(&add);
                    if !del.is_empty() {
                        self.out.push('-');
                        self.out.push_str(&del);
                    }
                    self.out.push(':');
                    return Ok(());
                }
                _ => return Err(Unsupported("unknown flag")),
            }
        }
    }

    /// Escape inside a class. `self.pos` is just past the `\`.
    fn class_escape(&mut self) -> Result<ClassAtom, Unsupported> {
        let c = self.peek().ok_or(Unsupported("trailing backslash"))?;
        self.pos += 1;
        Ok(match c {
            'd' | 'D' | 'w' | 'W' | 's' | 'S' => ClassAtom::Set(self.category(c, true)),
            'a' => ClassAtom::Char(0x07),
            'b' => ClassAtom::Char(0x08),
            'f' => ClassAtom::Char(0x0C),
            'n' => ClassAtom::Char(0x0A),
            'r' => ClassAtom::Char(0x0D),
            't' => ClassAtom::Char(0x09),
            'v' => ClassAtom::Char(0x0B),
            'x' => ClassAtom::Char(self.take_hex(2)?),
            'u' => ClassAtom::Char(self.take_hex(4)?),
            'U' => ClassAtom::Char(self.take_hex(8)?),
            '0'..='7' => {
                let mut v = digit_value(c);
                for _ in 0..2 {
                    match self.peek().and_then(|d| d.to_digit(8)) {
                        Some(d) => {
                            v = v * 8 + d;
                            self.pos += 1;
                        }
                        None => break,
                    }
                }
                ClassAtom::Char(v)
            }
            'N' => return Err(Unsupported("named unicode escape")),
            c if c.is_ascii_alphanumeric() => return Err(Unsupported("bad class escape")),
            c => ClassAtom::Char(c as u32),
        })
    }

    fn push_class_char(&mut self, cp: u32) -> Result<(), Unsupported> {
        self.push_cp(cp)
    }

    /// Character class. `self.pos` is just past `[`.
    fn class(&mut self) -> Result<(), Unsupported> {
        self.out.push('[');
        if self.peek() == Some('^') {
            self.pos += 1;
            self.out.push('^');
        }
        let mut first = true;
        loop {
            let c = self.peek().ok_or(Unsupported("unterminated class"))?;
            self.pos += 1;
            if c == ']' && !first {
                break;
            }
            first = false;
            let atom = if c == '\\' {
                self.class_escape()?
            } else {
                ClassAtom::Char(c as u32)
            };
            // Potential range.
            if self.peek() == Some('-') {
                let after = self.peek_at(1);
                if after == Some(']') {
                    // Trailing '-' is a literal.
                    self.pos += 2;
                    self.push_atom(atom)?;
                    self.out.push_str("\\-");
                    break;
                }
                if let Some(c2) = after {
                    self.pos += 2; // '-' and c2
                    let atom2 = if c2 == '\\' {
                        self.class_escape()?
                    } else {
                        ClassAtom::Char(c2 as u32)
                    };
                    match (atom, atom2) {
                        (ClassAtom::Char(lo), ClassAtom::Char(hi)) => {
                            self.push_class_char(lo)?;
                            self.out.push('-');
                            self.push_class_char(hi)?;
                        }
                        _ => return Err(Unsupported("bad range")),
                    }
                    continue;
                }
            }
            self.push_atom(atom)?;
        }
        self.out.push(']');
        let _ = self.src;
        Ok(())
    }

    fn push_atom(&mut self, atom: ClassAtom) -> Result<(), Unsupported> {
        match atom {
            ClassAtom::Char(cp) => self.push_class_char(cp),
            ClassAtom::Set(s) => {
                self.out.push_str(&s);
                Ok(())
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn tr(s: &str) -> String {
        translate(s).unwrap().pattern
    }

    #[test]
    fn literals() {
        assert_eq!(tr(r"\<no date\>"), r"<no date>");
        assert_eq!(tr(r"flags={x}"), r"flags\=\{x\}");
        assert_eq!(tr(r"\s{,4}"), r"[\s\x{1C}-\x{1F}]{0,4}");
        assert_eq!(tr(r"a{}"), r"a\{\}");
        assert_eq!(tr(r"[^\[]"), r"[^\[]");
        assert_eq!(tr(r"[]a]"), r"[\]a]");
        assert_eq!(tr(r"[a-]"), r"[a\-]");
        assert_eq!(tr(r"\Z"), r"\z");
        assert_eq!(tr(r"\x41\101\0"), "AA\\x{0}");
    }

    #[test]
    fn groups() {
        let t = translate(r"(?P<A>x)(y)(?:z)(?P<B>(w))").unwrap();
        assert_eq!(t.groups, 4);
        assert_eq!(t.names, vec![("A".into(), 1), ("B".into(), 3)]);
        assert_eq!(t.pattern, "(?P<g1>x)(?P<g2>y)(?:z)(?P<g3>(?P<g4>w))");
        assert!(!t.fancy);
    }

    #[test]
    fn fancy() {
        assert!(translate(r"(\S.*(?<!\s))").unwrap().fancy);
        assert!(translate(r"(a)\1").unwrap().fancy);
        assert!(translate(r"(?P<x>a)(?P=x)").unwrap().fancy);
        assert!(translate(r"a++").unwrap().fancy);
        assert!(!translate(r"\*+").unwrap().fancy);
    }

    #[test]
    fn empty_loops_need_python() {
        let po = |s: &str| {
            let t = translate(s).unwrap();
            t.empty_loop || t.python_only
        };
        assert!(po(r"(a*)*"));
        assert!(po(r"(?:a|)+"));
        assert!(po(r"(?:[a-]*?[^ab]{,2}){2,}"));
        assert!(po(r"(\b)*"));
        assert!(po(r"(a?b?)*"));
        assert!(po(r"a*+"));
        assert!(po(r"(?>a)"));
        assert!(!po(r"(a+)*"));
        assert!(!po(r"(a*b)+"));
        assert!(!po(r"(a*)?"));
        assert!(!po(r"(\s+\S+)*"));
        assert!(!po(r"(?:a*){1}"));
        assert!(!po(r"\d*(\.\d+)*"));
        assert!(!po(r"({)+"));
        assert!(!po(r"(x{?)+"));
    }

    #[test]
    fn unicode_flag_overrides_ascii_flag() {
        for pat in [r"(?a:(?u:\w))", r"(?a:(?u:\d))", r"(?a:(?u:\b))"] {
            let t = translate(pat).unwrap();
            assert!(t.unicode_sensitive, "{pat}");
        }
        let ts = translate(r"(?a:(?u:\s))").unwrap();
        assert_eq!(ts.pattern, r"(?:(?:[\s\x{1C}-\x{1F}]))");

        let ta = translate_ascii(r"(?a:(?u:\s))").unwrap();
        assert_eq!(
            ta.pattern,
            r"(?:(?:[\t\n\x{0B}\x{0C}\r\x{20}\x{1C}-\x{1F}]))"
        );
    }

    #[test]
    fn translate_ascii_rejects_non_ascii_escapes() {
        for pat in [
            r"\u212a",
            r"\u017f",
            r"\x80",
            r"\200",
            r"[^\u00e9]",
            r"[\x20-\u00ff]",
        ] {
            assert!(translate_ascii(pat).is_err(), "{pat}");
            assert!(translate(pat).is_ok(), "{pat}");
        }
    }

    #[test]
    fn fast_validator_subset() {
        assert_eq!(
            validate_fast(r"^(?P<A>\w+)\s+(?:foo|bar){1,3}?\.[a-z0-9_-]+$"),
            Some((1, vec![("A".into(), 1)]))
        );
        assert_eq!(validate_fast(r"flags={x}\{"), Some((0, vec![])));
        assert_eq!(validate_fast(r"a{}*"), Some((0, vec![])));
        assert_eq!(validate_fast(r"[]a-]"), Some((0, vec![])));
        for pat in [
            "a**",
            "^*",
            r"\b+",
            "[z-a]",
            r"[\d-a]",
            "(?P<1a>x)",
            "(?P<A>x)(?P<A>y)",
            "a{2,1}",
            "(?i)a",
            r"(a)\1",
            "[[]",
            "a{,}",
            "a++",
            "(unclosed",
            "unopened)",
            "é",
        ] {
            assert!(validate_fast(pat).is_none(), "{pat}");
        }
    }
}
