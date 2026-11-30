//! Compiled FSM and its runtime: a port of `TextFSM.ParseText` and the
//! builtin `TextFSMOptions` hooks.
//!
//! The runtime does not touch the Python interpreter (and runs with the GIL
//! released) except for patterns that must be evaluated by `CPython`'s `re`.

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, OnceLock};

use pyo3::prelude::*;
use pyo3::types::PyString;
use regex_automata::hybrid::dfa::{Cache as DfaCache, DFA};
use regex_automata::nfa::thompson::backtrack::{BoundedBacktracker, Cache as BtCache};
use regex_automata::nfa::thompson::pikevm::{Cache as PvCache, PikeVM};
use regex_automata::nfa::thompson::{self, WhichCaptures};
use regex_automata::util::captures::Captures;
use regex_automata::util::syntax;
use regex_automata::{Anchored, Input};

use crate::pyre;
use crate::template::{LineOp, Opt, PyPatternInfo, RecordOp, TemplateDef};
use crate::text::splitlines;

pub type S = Arc<str>;

// ---------------------------------------------------------------------------
// Patterns
// ---------------------------------------------------------------------------

/// Finite-automata engines sharing one Thompson NFA. Searches are always
/// anchored at the start of the line (`re.match`). Compared with the `regex`
/// crate's meta engine this keeps no per-regex cache pool and builds no
/// eager DFAs, which cuts memory per pattern roughly fourfold; caches live in
/// a per-template pool instead (see [`Scratch`]).
pub struct Slim {
    /// Lazy DFA: decides match / no match (the common, failing case) fast.
    dfa: Option<DFA>,
    /// Captures on short haystacks.
    bt: BoundedBacktracker,
    /// Captures on anything else; also the fallback if the lazy DFA gives up.
    pv: PikeVM,
}

pub struct SlimCache {
    dfa: Option<DfaCache>,
    bt: BtCache,
    /// Allocated on first use only: the `PikeVM` is a fallback, and its cache
    /// (sized states x capture slots) is the largest of the three.
    pv: Option<PvCache>,
    caps: Captures,
}

impl Slim {
    fn build(pattern: &str, ascii: bool, captures: bool) -> Option<Slim> {
        let syntax = if ascii {
            syntax::Config::new().unicode(false).utf8(false)
        } else {
            syntax::Config::new()
        };
        let nfa = thompson::Compiler::new()
            .syntax(syntax)
            .configure(
                thompson::Config::new()
                    .utf8(!ascii)
                    .shrink(false)
                    .nfa_size_limit(Some(SIZE_LIMIT))
                    .which_captures(if captures {
                        WhichCaptures::All
                    } else {
                        WhichCaptures::Implicit
                    }),
            )
            .build(pattern)
            .ok()?;
        // Bound each lazy DFA's cache (default 2MB): anchored searches over
        // short lines only ever need a handful of states.
        let dfa = DFA::builder()
            .configure(
                DFA::config()
                    .cache_capacity(LAZY_DFA_CACHE)
                    .skip_cache_capacity_check(true),
            )
            .build_from_nfa(nfa.clone())
            .ok();
        let bt = BoundedBacktracker::builder()
            .build_from_nfa(nfa.clone())
            .ok()?;
        let pv = PikeVM::builder().build_from_nfa(nfa).ok()?;
        Some(Slim { dfa, bt, pv })
    }

    fn new_cache(&self) -> SlimCache {
        SlimCache {
            dfa: self
                .dfa
                .as_ref()
                .map(regex_automata::hybrid::dfa::DFA::create_cache),
            bt: self.bt.create_cache(),
            pv: None,
            caps: self.pv.create_captures(),
        }
    }

    /// Does the pattern match at the start of `hay`? None if the lazy DFA
    /// could not decide.
    fn dfa_match(&self, cache: &mut SlimCache, hay: &[u8]) -> Option<bool> {
        let (dfa, dc) = (self.dfa.as_ref()?, cache.dfa.as_mut()?);
        let input = Input::new(hay).anchored(Anchored::Yes).earliest(true);
        dfa.try_search_fwd(dc, &input).ok().map(|m| m.is_some())
    }

    fn is_match(&self, cache: &mut SlimCache, hay: &[u8]) -> bool {
        match self.dfa_match(cache, hay) {
            Some(m) => m,
            None => {
                let pv = cache.pv.get_or_insert_with(|| self.pv.create_cache());
                self.pv
                    .is_match(pv, Input::new(hay).anchored(Anchored::Yes))
            }
        }
    }

    /// Runs a capturing search; on a match the spans are in `cache.caps`.
    fn captures(&self, cache: &mut SlimCache, hay: &[u8]) -> bool {
        if self.dfa_match(cache, hay) == Some(false) {
            return false;
        }
        let input = Input::new(hay).anchored(Anchored::Yes);
        if hay.len() > self.bt.max_haystack_len()
            || self
                .bt
                .try_search(&mut cache.bt, &input, &mut cache.caps)
                .is_err()
        {
            let pv = cache.pv.get_or_insert_with(|| self.pv.create_cache());
            self.pv.search(pv, &input, &mut cache.caps);
        }
        cache.caps.is_match()
    }

    fn memory_usage(&self) -> usize {
        self.pv.get_nfa().memory_usage()
    }
}

// Boxed so that an unset OnceLock<Engine> (most patterns never need their
// Unicode engine) costs a pointer rather than the largest variant.
pub enum Engine {
    Slim(Box<Slim>),
    Fancy(Box<fancy_regex::Regex>),
    /// Evaluated by `CPython` `re` (syntax the Rust engines cannot express
    /// faithfully).
    Python,
}

impl Engine {
    fn name(&self) -> &'static str {
        match self {
            Engine::Slim(_) => "regex",
            Engine::Fancy(_) => "fancy-regex",
            Engine::Python => "python",
        }
    }
}

/// A rule (or nested List value) regex. Engines are compiled on first use:
/// rules in states that are never visited, or after a rule that always
/// matches, cost nothing but their source text.
pub struct Pattern {
    /// Python source of the pattern.
    pub source: String,
    /// The source is ASCII, so ASCII lines can use the compact ASCII engine.
    ascii_source: bool,
    /// Engine for ASCII lines (by far the common case).
    ascii: OnceLock<Option<Engine>>,
    /// Engine for any line: Unicode automata are an order of magnitude
    /// larger than ASCII ones and most inputs never need them.
    full: OnceLock<Engine>,
    need_captures: bool,
    info: Arc<PyPatternInfo>,
    /// On non-ASCII input, defer to `CPython` (Unicode-table dependent syntax).
    nonascii_py: OnceLock<bool>,
    /// Slot in the per-run capture-location scratch space.
    pub slot: usize,
    py: OnceLock<Py<PyAny>>,
}

const SIZE_LIMIT: usize = 64 << 20;
/// Per-pattern lazy DFA cache bound. Anchored searches over short lines
/// visit few states; when a cache fills it is cleared and reused (and after
/// repeated clears the search falls back to the backtracker / `PikeVM`).
const LAZY_DFA_CACHE: usize = 32 << 10;

/// Whether the running `CPython`'s `\B` matches the empty string (3.14 and
/// later, like the Rust crates). Before 3.14 it does not, so patterns using
/// `\B` must be evaluated by `CPython`. Set once when the module is imported
/// (`lib.rs`); until then, assume the older behaviour, which is always exact
/// because it only means `CPython` evaluates those patterns.
static NONWORD_BOUNDARY_MATCHES_EMPTY: AtomicBool = AtomicBool::new(false);

/// Record the running Python's `\B` behaviour; see the static above.
pub fn set_nonword_boundary_matches_empty(matches_empty: bool) {
    NONWORD_BOUNDARY_MATCHES_EMPTY.store(matches_empty, Ordering::Relaxed);
}

fn compile(
    t: &pyre::Translation,
    info: &PyPatternInfo,
    need_captures: bool,
    ascii: bool,
) -> Engine {
    if t.python_only || (t.empty_loop && need_captures) {
        return Engine::Python;
    }
    if t.nonword_boundary && !NONWORD_BOUNDARY_MATCHES_EMPTY.load(Ordering::Relaxed) {
        return Engine::Python;
    }
    // Safety net: the translation must number groups exactly like CPython.
    if t.groups != info.groups || t.names != info.groupindex {
        return Engine::Python;
    }
    if !t.fancy
        && let Some(slim) = Slim::build(&t.pattern, ascii, need_captures)
    {
        return Engine::Slim(Box::new(slim));
    }
    let anchored = format!(r"\A(?:{})", t.pattern);
    match fancy_regex::RegexBuilder::new(&anchored)
        .delegate_size_limit(SIZE_LIMIT)
        .build()
    {
        Ok(re) => Engine::Fancy(Box::new(re)),
        Err(_) => Engine::Python,
    }
}

impl Pattern {
    /// `need_captures`: whether callers will ask for group contents (rather
    /// than only whether the pattern matches).
    pub fn build(
        source: &str,
        info: &Arc<PyPatternInfo>,
        slot: usize,
        need_captures: bool,
    ) -> Pattern {
        Pattern {
            source: source.to_string(),
            ascii_source: source.is_ascii(),
            ascii: OnceLock::new(),
            full: OnceLock::new(),
            need_captures,
            info: info.clone(),
            nonascii_py: OnceLock::new(),
            slot,
            py: OnceLock::new(),
        }
    }

    /// Engine for ASCII lines (only meaningful when `ascii_source`).
    fn ascii_engine(&self) -> Option<&Engine> {
        self.ascii
            .get_or_init(|| match pyre::translate_ascii(&self.source) {
                Ok(t) => Some(compile(&t, &self.info, self.need_captures, true)),
                Err(_) => None,
            })
            .as_ref()
    }

    fn nonascii_py(&self) -> bool {
        *self
            .nonascii_py
            .get_or_init(|| pyre::translate(&self.source).map_or(true, |t| t.unicode_sensitive))
    }

    fn full_engine(&self) -> &Engine {
        self.full
            .get_or_init(|| match pyre::translate(&self.source) {
                Ok(t) => compile(&t, &self.info, self.need_captures, false),
                Err(_) => Engine::Python,
            })
    }

    /// Heap bytes used by the compiled automata (diagnostics).
    pub fn memory_usage(&self) -> usize {
        let one = |e: &Engine| match e {
            Engine::Slim(re) => re.memory_usage(),
            _ => 0,
        };
        self.ascii.get().and_then(Option::as_ref).map_or(0, one) + self.full.get().map_or(0, one)
    }

    /// Engine used for ASCII input (diagnostics; compiles it if needed).
    pub fn engine_name(&self) -> &'static str {
        if self.ascii_source
            && let Some(e) = self.ascii_engine()
        {
            return e.name();
        }
        if self.nonascii_py() {
            return "python";
        }
        self.full_engine().name()
    }

    fn py_pattern<'py>(&self, py: Python<'py>) -> PyResult<&Bound<'py, PyAny>> {
        if let Some(pattern) = self.py.get() {
            return Ok(pattern.bind(py));
        }
        let compiled = py
            .import("re")?
            .call_method1("compile", (self.source.as_str(),))?;
        // Another thread may have stored its own compile first; both are the
        // same pattern, and get_or_init keeps whichever came first.
        Ok(self.py.get_or_init(|| compiled.unbind()).bind(py))
    }

    /// `re.match(line)`; on success pushes the text of each requested group
    /// (in order) into `out`.
    pub fn exec(
        &self,
        line: &str,
        groups: &[usize],
        out: &mut Vec<Option<S>>,
        scratch: &mut Scratch,
    ) -> Result<bool, RunError> {
        out.clear();
        let ascii_line = line.is_ascii();
        if ascii_line
            && self.ascii_source
            && let Some(engine) = self.ascii_engine()
        {
            return self.exec_engine(engine, true, line, groups, out, scratch);
        }
        if self.nonascii_py() {
            return self.exec_py(line, groups, out);
        }
        self.exec_engine(self.full_engine(), false, line, groups, out, scratch)
    }

    fn exec_engine(
        &self,
        engine: &Engine,
        use_ascii: bool,
        line: &str,
        groups: &[usize],
        out: &mut Vec<Option<S>>,
        scratch: &mut Scratch,
    ) -> Result<bool, RunError> {
        match engine {
            Engine::Slim(re) => {
                let hay = line.as_bytes();
                let slots = if use_ascii {
                    &mut scratch.ascii
                } else {
                    &mut scratch.full
                };
                let cache = slots[self.slot].get_or_insert_with(|| re.new_cache());
                if groups.is_empty() {
                    return Ok(re.is_match(cache, hay));
                }
                if !re.captures(cache, hay) {
                    return Ok(false);
                }
                // Spans fall on char boundaries (ASCII input, or UTF-8 mode).
                for &g in groups {
                    out.push(
                        cache
                            .caps
                            .get_group(g)
                            .map(|sp| S::from(&line[sp.start..sp.end])),
                    );
                }
                Ok(true)
            }
            Engine::Fancy(re) => {
                if groups.is_empty() {
                    return match re.is_match(line) {
                        Ok(m) => Ok(m),
                        Err(_) => self.exec_py(line, groups, out),
                    };
                }
                match re.captures(line) {
                    Ok(None) => Ok(false),
                    Ok(Some(c)) => {
                        for &g in groups {
                            out.push(c.get(g).map(|m| S::from(m.as_str())));
                        }
                        Ok(true)
                    }
                    // Backtracking limit: CPython has none, so let it decide.
                    Err(_) => self.exec_py(line, groups, out),
                }
            }
            Engine::Python => self.exec_py(line, groups, out),
        }
    }

    fn exec_py(
        &self,
        line: &str,
        groups: &[usize],
        out: &mut Vec<Option<S>>,
    ) -> Result<bool, RunError> {
        out.clear();
        Python::attach(|py| -> PyResult<bool> {
            let m = self.py_pattern(py)?.call_method1("match", (line,))?;
            if m.is_none() {
                return Ok(false);
            }
            for &g in groups {
                let v = m.call_method1("group", (g,))?;
                if v.is_none() {
                    out.push(None);
                } else {
                    out.push(Some(S::from(v.cast::<PyString>()?.to_str()?)));
                }
            }
            Ok(true)
        })
        .map_err(RunError::Py)
    }
}

/// Search caches for every pattern of one template, plus reusable buffers.
/// Programs keep a small pool of these so caches survive between runs (and
/// are only ever allocated for patterns that are actually used).
pub struct Scratch {
    ascii: Vec<Option<SlimCache>>,
    full: Vec<Option<SlimCache>>,
    caps: Vec<Option<S>>,
    nested: Vec<Option<S>>,
}

impl Scratch {
    pub fn new(slots: usize) -> Scratch {
        Scratch {
            ascii: (0..slots).map(|_| None).collect(),
            full: (0..slots).map(|_| None).collect(),
            caps: Vec::new(),
            nested: Vec::new(),
        }
    }
}

/// Upper bound on pooled scratch spaces per template (concurrent runs beyond
/// this allocate temporary ones). 0 disables pooling: caches are then
/// allocated per run and freed right after.
pub static MAX_POOLED_SCRATCH: std::sync::atomic::AtomicUsize =
    std::sync::atomic::AtomicUsize::new(1);

// ---------------------------------------------------------------------------
// Program
// ---------------------------------------------------------------------------

pub struct Nested {
    pub pattern: Pattern,
    /// Named groups of the value regex (the dict keys), definition order.
    pub keys: Vec<String>,
    pub key_groups: Vec<usize>,
}

pub struct ValueRt {
    pub opts: Vec<Opt>,
    pub has_filldown: bool,
    /// `compiled_regex.groups > 1` for a List value.
    pub nested_match: bool,
    /// Set when `nested_match` and the regex has named groups.
    pub nested: Option<Nested>,
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Target {
    Stay,
    State(usize),
    End,
    Eof,
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum WsMode {
    None,
    Star,
    Plus,
}

#[inline]
fn is_ascii_py_space(byte: u8) -> bool {
    matches!(
        byte,
        b' ' | b'\t' | b'\n' | b'\r' | 0x0b | 0x0c | 0x1c..=0x1f
    )
}

#[inline]
fn is_regex_meta(byte: u8) -> bool {
    matches!(
        byte,
        b'^' | b'$'
            | b'.'
            | b'*'
            | b'+'
            | b'?'
            | b'('
            | b')'
            | b'['
            | b']'
            | b'{'
            | b'}'
            | b'|'
            | b'\\'
    )
}

#[inline]
fn contains_bytes(hay: &[u8], needle: &[u8]) -> bool {
    let Some((&first, rest)) = needle.split_first() else {
        return true;
    };
    if hay.len() < needle.len() {
        return false;
    }
    let limit = hay.len() - needle.len() + 1;
    let mut pos = 0;
    while let Some(off) = hay[pos..limit].iter().position(|&b| b == first) {
        let start = pos + off;
        if hay[start + 1..].starts_with(rest) {
            return true;
        }
        pos = start + 1;
    }
    false
}

struct RuleGuard {
    ws_mode: WsMode,
    prefix: Box<[u8]>,
    substr: Box<[u8]>,
}

impl RuleGuard {
    fn from_pattern(src: &str) -> Option<RuleGuard> {
        if !src.is_ascii() {
            return None;
        }
        let bytes = src.as_bytes();
        // Verify no top-level '|' and no inline flags such as (?i).
        let mut scan = 0usize;
        let mut depth = 0usize;
        let mut in_class = false;
        while scan < bytes.len() {
            let cur = bytes[scan];
            if cur == b'\\' {
                scan += 2;
                continue;
            }
            if in_class {
                if cur == b']' {
                    in_class = false;
                }
                scan += 1;
                continue;
            }
            match cur {
                b'[' => {
                    in_class = true;
                    scan += 1;
                    if bytes.get(scan) == Some(&b'^') {
                        scan += 1;
                    }
                    if bytes.get(scan) == Some(&b']') {
                        scan += 1;
                    }
                }
                b'(' => {
                    if bytes.get(scan + 1) == Some(&b'?') {
                        let next = bytes.get(scan + 2).copied();
                        let ok = next == Some(b':')
                            || (next == Some(b'P') && bytes.get(scan + 3) == Some(&b'<'));
                        if !ok {
                            return None;
                        }
                    }
                    depth += 1;
                    scan += 1;
                }
                b')' => {
                    depth = depth.saturating_sub(1);
                    scan += 1;
                }
                b'|' if depth == 0 => return None,
                _ => scan += 1,
            }
        }

        // Extract leading whitespace mode and anchored literal prefix.
        let mut pos = 0usize;
        if bytes.first() == Some(&b'^') {
            pos = 1;
        } else if bytes.starts_with(br"\A") {
            pos = 2;
        }

        let mut ws_mode = WsMode::None;
        if bytes[pos..].starts_with(br"\s+") {
            let after = bytes.get(pos + 3).copied();
            if !matches!(after, Some(b'+' | b'*' | b'{')) {
                ws_mode = WsMode::Plus;
                pos += if after == Some(b'?') { 4 } else { 3 };
            }
        } else if bytes[pos..].starts_with(br"\s*") {
            let after = bytes.get(pos + 3).copied();
            if !matches!(after, Some(b'+' | b'*' | b'{')) {
                ws_mode = WsMode::Star;
                pos += if after == Some(b'?') { 4 } else { 3 };
            }
        }

        let mut prefix = Vec::new();
        let mut ppos = pos;
        while ppos < bytes.len() {
            let (lit, step) = if bytes[ppos] == b'\\' {
                let Some(&esc) = bytes.get(ppos + 1) else {
                    break;
                };
                if !esc.is_ascii_punctuation() {
                    break;
                }
                (esc, 2usize)
            } else if !is_regex_meta(bytes[ppos]) {
                (bytes[ppos], 1usize)
            } else {
                break;
            };
            let next = bytes.get(ppos + step).copied();
            if matches!(next, Some(b'?' | b'*' | b'{')) {
                break;
            }
            if prefix.is_empty() && ws_mode != WsMode::None && is_ascii_py_space(lit) {
                break;
            }
            prefix.push(lit);
            if next == Some(b'+') {
                break;
            }
            ppos += step;
        }

        // Extract longest required top-level literal substring (depth 0).
        let mut best: Vec<u8> = Vec::new();
        let mut cur_run: Vec<u8> = Vec::new();
        let flush = |run: &mut Vec<u8>, best: &mut Vec<u8>| {
            if run.len() > best.len() {
                best.clone_from(run);
            }
            run.clear();
        };
        let mut idx = 0usize;
        let mut cur_depth = 0usize;
        let mut cur_in_class = false;
        while idx < bytes.len() {
            let cur = bytes[idx];
            if cur_in_class {
                if cur == b'\\' {
                    idx += 2;
                } else {
                    if cur == b']' {
                        cur_in_class = false;
                    }
                    idx += 1;
                }
                continue;
            }
            if cur_depth > 0 {
                match cur {
                    b'\\' => idx += 2,
                    b'[' => {
                        cur_in_class = true;
                        idx += 1;
                        if bytes.get(idx) == Some(&b'^') {
                            idx += 1;
                        }
                        if bytes.get(idx) == Some(&b']') {
                            idx += 1;
                        }
                    }
                    b'(' => {
                        cur_depth += 1;
                        idx += 1;
                    }
                    b')' => {
                        cur_depth -= 1;
                        idx += 1;
                    }
                    _ => idx += 1,
                }
                continue;
            }

            if cur == b'[' {
                flush(&mut cur_run, &mut best);
                cur_in_class = true;
                idx += 1;
                if bytes.get(idx) == Some(&b'^') {
                    idx += 1;
                }
                if bytes.get(idx) == Some(&b']') {
                    idx += 1;
                }
                continue;
            }
            if cur == b'(' {
                flush(&mut cur_run, &mut best);
                cur_depth += 1;
                idx += 1;
                continue;
            }
            if cur == b'{' {
                flush(&mut cur_run, &mut best);
                let mut scan_q = idx + 1;
                let lo_start = scan_q;
                while scan_q < bytes.len() && bytes[scan_q].is_ascii_digit() {
                    scan_q += 1;
                }
                let has_lo = scan_q > lo_start;
                let mut has_comma = false;
                let mut has_hi = false;
                if bytes.get(scan_q) == Some(&b',') {
                    has_comma = true;
                    scan_q += 1;
                    let hi_start = scan_q;
                    while scan_q < bytes.len() && bytes[scan_q].is_ascii_digit() {
                        scan_q += 1;
                    }
                    has_hi = scan_q > hi_start;
                }
                if bytes.get(scan_q) == Some(&b'}') && (has_lo || has_comma || has_hi) {
                    idx = scan_q + 1;
                    if matches!(bytes.get(idx), Some(b'?' | b'+')) {
                        idx += 1;
                    }
                } else {
                    idx += 1;
                }
                continue;
            }
            if cur == b'\\' {
                if let Some(&esc) = bytes.get(idx + 1) {
                    if esc.is_ascii_punctuation() {
                        let next = bytes.get(idx + 2).copied();
                        if matches!(next, Some(b'?' | b'*' | b'{')) {
                            flush(&mut cur_run, &mut best);
                        } else {
                            cur_run.push(esc);
                            if next == Some(b'+') {
                                flush(&mut cur_run, &mut best);
                            }
                        }
                        idx += 2;
                    } else if matches!(esc, b'x' | b'u' | b'U' | b'N' | b'0'..=b'9') {
                        flush(&mut cur_run, &mut best);
                        break;
                    } else {
                        flush(&mut cur_run, &mut best);
                        idx += 2;
                    }
                } else {
                    flush(&mut cur_run, &mut best);
                    break;
                }
                continue;
            }
            if !is_regex_meta(cur) {
                let next = bytes.get(idx + 1).copied();
                if matches!(next, Some(b'?' | b'*' | b'{')) {
                    flush(&mut cur_run, &mut best);
                } else {
                    cur_run.push(cur);
                    if next == Some(b'+') {
                        flush(&mut cur_run, &mut best);
                    }
                }
                idx += 1;
                continue;
            }
            flush(&mut cur_run, &mut best);
            idx += 1;
        }
        flush(&mut cur_run, &mut best);

        if best.len() < 2
            || (!prefix.is_empty() && prefix.len() >= best.len() && contains_bytes(&prefix, &best))
        {
            best.clear();
        }
        if ws_mode != WsMode::Plus && prefix.is_empty() && best.is_empty() {
            return None;
        }
        Some(RuleGuard {
            ws_mode,
            prefix: prefix.into_boxed_slice(),
            substr: best.into_boxed_slice(),
        })
    }

    #[inline]
    fn might_match(&self, bytes: &[u8], ws_end: usize) -> bool {
        match self.ws_mode {
            WsMode::Plus => {
                if ws_end == 0 {
                    return false;
                }
                if !self.prefix.is_empty() && !bytes[ws_end..].starts_with(&self.prefix) {
                    return false;
                }
            }
            WsMode::Star => {
                if !self.prefix.is_empty() && !bytes[ws_end..].starts_with(&self.prefix) {
                    return false;
                }
            }
            WsMode::None => {
                if !self.prefix.is_empty() && !bytes.starts_with(&self.prefix) {
                    return false;
                }
            }
        }
        self.substr.is_empty() || contains_bytes(bytes, &self.substr)
    }
}

pub struct RuleRt {
    pub pattern: Pattern,
    guard: Option<RuleGuard>,
    /// Capture groups to read, in groupdict order; parallel to `assign_to`.
    pub groups: Vec<usize>,
    /// Value index for each entry in `groups`.
    pub assign_to: Vec<usize>,
    pub line_op: LineOp,
    pub record_op: RecordOp,
    pub target: Target,
    pub new_state: String,
    pub line_num: usize,
}

pub struct StateRt {
    pub rules: Vec<RuleRt>,
}

pub struct Program {
    pub def: TemplateDef,
    pub values: Vec<ValueRt>,
    pub states: Vec<StateRt>,
    pub start: usize,
    pub has_eof: bool,
    pub slots: usize,
    pub empty: S,
    scratch_pool: std::sync::Mutex<Vec<Scratch>>,
}

impl Program {
    pub fn build(def: TemplateDef) -> Program {
        let mut slot = 0;
        let mut values = Vec::with_capacity(def.values.len());
        for v in &def.values {
            let is_list = v.has(Opt::List);
            let nested_match = is_list && v.info.groups > 1;
            let nested = if nested_match && !v.info.groupindex.is_empty() {
                let p = Pattern::build(&v.regex, &v.info, slot, true);
                slot += 1;
                Some(Nested {
                    pattern: p,
                    keys: v.info.groupindex.iter().map(|(n, _)| n.clone()).collect(),
                    key_groups: v.info.groupindex.iter().map(|(_, g)| *g).collect(),
                })
            } else {
                None
            };
            values.push(ValueRt {
                opts: v.options.clone(),
                has_filldown: v.has(Opt::Filldown),
                nested_match,
                nested,
            });
        }

        let mut states = Vec::with_capacity(def.states.len());
        for s in &def.states {
            let mut rules = Vec::with_capacity(s.rules.len());
            for r in &s.rules {
                let mut groups = Vec::new();
                let mut assign_to = Vec::new();
                for (name, g) in &r.info.groupindex {
                    // _GetValue: first Value with this name; others are ignored.
                    if let Some(vi) = def.values.iter().position(|v| &v.name == name) {
                        groups.push(*g);
                        assign_to.push(vi);
                    }
                }
                let guard = RuleGuard::from_pattern(&r.regex);
                let pattern = Pattern::build(&r.regex, &r.info, slot, !groups.is_empty());
                slot += 1;
                #[expect(
                    clippy::expect_used,
                    reason = "template.rs rejects rules whose new state is not defined"
                )]
                let target = if r.line_op == LineOp::Error || r.new_state.is_empty() {
                    Target::Stay
                } else if r.new_state == "End" {
                    Target::End
                } else if r.new_state == "EOF" {
                    Target::Eof
                } else {
                    Target::State(def.state_index(&r.new_state).expect("validated"))
                };
                rules.push(RuleRt {
                    pattern,
                    guard,
                    groups,
                    assign_to,
                    line_op: r.line_op,
                    record_op: r.record_op,
                    target,
                    new_state: r.new_state.clone(),
                    line_num: r.line_num,
                });
            }
            states.push(StateRt { rules });
        }
        #[expect(
            clippy::expect_used,
            reason = "template.rs rejects templates without a Start state"
        )]
        let start = def.state_index("Start").expect("validated");
        let has_eof = def.state_index("EOF").is_some();
        Program {
            def,
            values,
            states,
            start,
            has_eof,
            slots: slot,
            empty: S::from(""),
            scratch_pool: std::sync::Mutex::new(Vec::new()),
        }
    }

    pub fn initial_state(&self) -> RunState {
        RunState {
            cur: self.start,
            name: CurName::State(self.start),
            vals: (0..self.values.len())
                .map(|_| ValState::default())
                .collect(),
        }
    }

    pub fn patterns(&self) -> impl Iterator<Item = &Pattern> {
        self.values
            .iter()
            .filter_map(|v| v.nested.as_ref().map(|n| &n.pattern))
            .chain(
                self.states
                    .iter()
                    .flat_map(|s| s.rules.iter().map(|r| &r.pattern)),
            )
    }
}

// ---------------------------------------------------------------------------
// Runtime state
// ---------------------------------------------------------------------------

#[derive(Clone, Default)]
pub enum Val {
    #[default]
    None,
    Str(S),
    List(Vec<Item>),
}

impl Val {
    #[inline]
    pub fn truthy(&self) -> bool {
        match self {
            Val::None => false,
            Val::Str(s) => !s.is_empty(),
            Val::List(l) => !l.is_empty(),
        }
    }
}

pub struct DictItem {
    pub vals: Vec<Option<S>>,
    /// The Python dict, created once so every row shares the same object
    /// (as `list(self._value)` does in the reference implementation).
    pub py: OnceLock<Py<PyAny>>,
}

#[derive(Clone)]
pub enum Item {
    None,
    Str(S),
    Dict(Arc<DictItem>),
    /// An arbitrary object imported from Python state.
    Obj(Arc<Py<PyAny>>),
}

#[derive(Clone, Default)]
pub struct ValState {
    /// `TextFSMValue.value`
    pub val: Val,
    /// `Filldown._myvar`
    pub mem: Val,
    /// `List._value`
    pub acc: Vec<Item>,
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum CurName {
    State(usize),
    End,
    Eof,
}

#[derive(Clone)]
pub struct RunState {
    /// Index of `_cur_state`.
    pub cur: usize,
    /// `_cur_state_name`.
    pub name: CurName,
    pub vals: Vec<ValState>,
}

#[derive(Default)]
pub struct RunOutput {
    pub rows: Vec<Vec<Val>>,
    /// Fillup operations that walked past the first new row and must continue
    /// into rows produced by earlier `ParseText` calls: (column, value).
    pub old_fills: Vec<(usize, S)>,
}

pub enum RunError {
    /// `Error` line operator: `TextFSMError` message.
    Fsm(String),
    /// A List value with nested groups was assigned None (`CPython` raises
    /// `TypeError` from `re.match(None)`); carries the value index.
    NestedNone(usize),
    Py(PyErr),
}

impl Program {
    pub fn run(
        &self,
        st: &mut RunState,
        text: &str,
        eof: bool,
        skip_unmatched: bool,
        out: &mut RunOutput,
    ) -> Result<(), RunError> {
        let pooled = self
            .scratch_pool
            .lock()
            .unwrap_or_else(std::sync::PoisonError::into_inner)
            .pop();
        let mut scratch = pooled.unwrap_or_else(|| Scratch::new(self.slots));
        let result = self.run_inner(st, text, eof, skip_unmatched, out, &mut scratch);
        let mut pool = self
            .scratch_pool
            .lock()
            .unwrap_or_else(std::sync::PoisonError::into_inner);
        if pool.len() < MAX_POOLED_SCRATCH.load(std::sync::atomic::Ordering::Relaxed) {
            pool.push(scratch);
        }
        result
    }

    fn run_inner(
        &self,
        st: &mut RunState,
        text: &str,
        eof: bool,
        skip_unmatched: bool,
        out: &mut RunOutput,
        scratch: &mut Scratch,
    ) -> Result<(), RunError> {
        for line in splitlines(text) {
            self.check_line(st, line, skip_unmatched, out, scratch)?;
            if matches!(st.name, CurName::End | CurName::Eof) {
                break;
            }
        }
        if st.name != CurName::End && !self.has_eof && eof {
            self.append_record(st, out);
        }
        Ok(())
    }

    fn check_line(
        &self,
        st: &mut RunState,
        line: &str,
        skip_unmatched: bool,
        out: &mut RunOutput,
        scratch: &mut Scratch,
    ) -> Result<(), RunError> {
        let state = &self.states[st.cur];
        let ascii_line = line.is_ascii();
        let bytes = line.as_bytes();
        let ws_end = if ascii_line {
            bytes.iter().take_while(|&&b| is_ascii_py_space(b)).count()
        } else {
            0
        };
        let mut caps = std::mem::take(&mut scratch.caps);
        let result = (|| {
            for rule in &state.rules {
                if ascii_line
                    && let Some(guard) = &rule.guard
                    && !guard.might_match(bytes, ws_end)
                {
                    continue;
                }
                if !rule.pattern.exec(line, &rule.groups, &mut caps, scratch)? {
                    continue;
                }
                if self.apply_rule(st, rule, line, &caps, skip_unmatched, out, scratch)? {
                    break;
                }
            }
            Ok(())
        })();
        scratch.caps = caps;
        result
    }

    #[allow(clippy::too_many_arguments)]
    fn apply_rule(
        &self,
        st: &mut RunState,
        rule: &RuleRt,
        line: &str,
        caps: &[Option<S>],
        skip_unmatched: bool,
        out: &mut RunOutput,
        scratch: &mut Scratch,
    ) -> Result<bool, RunError> {
        for (k, &vi) in rule.assign_to.iter().enumerate() {
            let text = caps[k].as_ref();
            if text.is_none() && skip_unmatched {
                continue;
            }
            self.assign(st, vi, text, out, scratch)?;
        }

        match rule.record_op {
            RecordOp::Record => self.append_record(st, out),
            RecordOp::Clear => self.clear_record(st),
            RecordOp::Clearall => self.clear_all(st),
            RecordOp::Default | RecordOp::NoRecord => {}
        }
        match rule.line_op {
            LineOp::Error => {
                let msg = if rule.new_state.is_empty() {
                    format!(
                        "State Error raised. Rule Line: {}. Input Line: {}",
                        rule.line_num, line
                    )
                } else {
                    format!(
                        "Error: {}. Rule Line: {}. Input Line: {}.",
                        rule.new_state, rule.line_num, line
                    )
                };
                return Err(RunError::Fsm(msg));
            }
            LineOp::Continue => return Ok(false),
            LineOp::Default | LineOp::Next => {}
        }
        match rule.target {
            Target::Stay => {}
            Target::State(i) => {
                st.cur = i;
                st.name = CurName::State(i);
            }
            Target::End => st.name = CurName::End,
            Target::Eof => st.name = CurName::Eof,
        }
        Ok(true)
    }

    /// `TextFSMValue.AssignVar` + `OnAssignVar` hooks.
    fn assign(
        &self,
        st: &mut RunState,
        vi: usize,
        text: Option<&S>,
        out: &mut RunOutput,
        scratch: &mut Scratch,
    ) -> Result<(), RunError> {
        let v = &self.values[vi];
        st.vals[vi].val = match text {
            Some(s) => Val::Str(s.clone()),
            None => Val::None,
        };
        for opt in &v.opts {
            match opt {
                Opt::Filldown => st.vals[vi].mem = st.vals[vi].val.clone(),
                Opt::Fillup => {
                    if let Some(s) = text.filter(|s| !s.is_empty()) {
                        let mut stopped = false;
                        for row in out.rows.iter_mut().rev() {
                            if row[vi].truthy() {
                                stopped = true;
                                break;
                            }
                            row[vi] = Val::Str(s.clone());
                        }
                        if !stopped {
                            out.old_fills.push((vi, s.clone()));
                        }
                    }
                }
                Opt::List => {
                    let item = if v.nested_match {
                        let Some(s) = text else {
                            return Err(RunError::NestedNone(vi));
                        };
                        match &v.nested {
                            Some(n) => {
                                let mut caps = std::mem::take(&mut scratch.nested);
                                let matched = n.pattern.exec(s, &n.key_groups, &mut caps, scratch);
                                let item = match matched {
                                    Ok(true) => Item::Dict(Arc::new(DictItem {
                                        vals: std::mem::take(&mut caps),
                                        py: OnceLock::new(),
                                    })),
                                    Ok(false) => Item::Str(s.clone()),
                                    Err(e) => {
                                        scratch.nested = caps;
                                        return Err(e);
                                    }
                                };
                                scratch.nested = caps;
                                item
                            }
                            None => Item::Str(s.clone()),
                        }
                    } else {
                        match text {
                            Some(s) => Item::Str(s.clone()),
                            None => Item::None,
                        }
                    };
                    st.vals[vi].acc.push(item);
                }
                Opt::Required | Opt::Key => {}
            }
        }
        Ok(())
    }

    /// `TextFSM._AppendRecord`.
    fn append_record(&self, st: &mut RunState, out: &mut RunOutput) {
        if self.values.is_empty() {
            return;
        }
        for (vi, v) in self.values.iter().enumerate() {
            for opt in &v.opts {
                match opt {
                    Opt::Required => {
                        if !st.vals[vi].val.truthy() {
                            self.clear_record(st);
                            return;
                        }
                    }
                    Opt::List => st.vals[vi].val = Val::List(st.vals[vi].acc.clone()),
                    _ => {}
                }
            }
        }
        let empty = st.vals.iter().all(|v| match &v.val {
            Val::None => true,
            Val::List(l) => l.is_empty(),
            Val::Str(_) => false,
        });
        if empty {
            return;
        }
        let row = st
            .vals
            .iter()
            .map(|v| match &v.val {
                Val::None => Val::Str(self.empty.clone()),
                other => other.clone(),
            })
            .collect();
        out.rows.push(row);
        self.clear_record(st);
    }

    /// `TextFSM._ClearRecord` (`ClearVar` + `OnClearVar` hooks).
    fn clear_record(&self, st: &mut RunState) {
        for (vi, v) in self.values.iter().enumerate() {
            let s = &mut st.vals[vi];
            s.val = Val::None;
            for opt in &v.opts {
                match opt {
                    Opt::Filldown => s.val = s.mem.clone(),
                    Opt::List if !v.has_filldown => s.acc.clear(),
                    _ => {}
                }
            }
        }
    }

    /// `TextFSM._ClearAllRecord` (`ClearAllVar` + `OnClearAllVar` hooks).
    pub fn clear_all(&self, st: &mut RunState) {
        for (vi, v) in self.values.iter().enumerate() {
            let s = &mut st.vals[vi];
            s.val = Val::None;
            for opt in &v.opts {
                match opt {
                    Opt::Filldown => s.mem = Val::None,
                    Opt::List => s.acc.clear(),
                    _ => {}
                }
            }
        }
    }
}

#[cfg(all(test, feature = "memtests"))]
#[allow(unsafe_code, clippy::pedantic, clippy::print_stdout)] // memory-measurement harness (reports via --nocapture)
mod memtests {
    //! Run with: TEXTFSM_PATTERNS=patterns.json cargo test --release --features memtests memtests -- --nocapture
    use super::*;
    use regex_automata::meta;
    use std::alloc::{GlobalAlloc, Layout, System};
    use std::sync::atomic::{AtomicUsize, Ordering};

    struct Counting;
    static CUR: AtomicUsize = AtomicUsize::new(0);
    unsafe impl GlobalAlloc for Counting {
        unsafe fn alloc(&self, l: Layout) -> *mut u8 {
            CUR.fetch_add(l.size(), Ordering::Relaxed);
            unsafe { System.alloc(l) }
        }
        unsafe fn dealloc(&self, p: *mut u8, l: Layout) {
            CUR.fetch_sub(l.size(), Ordering::Relaxed);
            unsafe { System.dealloc(p, l) }
        }
    }
    #[global_allocator]
    static A: Counting = Counting;

    pub fn current() -> usize {
        CUR.load(Ordering::Relaxed)
    }

    fn patterns() -> Option<Vec<String>> {
        let path = std::env::var("TEXTFSM_PATTERNS").ok()?;
        let text = std::fs::read_to_string(path).ok()?;
        // Minimal JSON string-array parser (patterns.json from the census).
        let mut out = Vec::new();
        let mut chars = text.chars().peekable();
        while let Some(c) = chars.next() {
            if c != '"' {
                continue;
            }
            let mut s = String::new();
            while let Some(c) = chars.next() {
                match c {
                    '"' => break,
                    '\\' => match chars.next() {
                        Some('n') => s.push('\n'),
                        Some('t') => s.push('\t'),
                        Some('u') => {
                            let h: String = (0..4).filter_map(|_| chars.next()).collect();
                            s.push(
                                char::from_u32(u32::from_str_radix(&h, 16).unwrap()).unwrap_or('?'),
                            );
                        }
                        Some(o) => s.push(o),
                        None => {}
                    },
                    o => s.push(o),
                }
            }
            out.push(s);
        }
        Some(out)
    }

    #[test]
    fn memory_by_config() {
        let Some(pats) = patterns() else { return };
        let trans: Vec<_> = pats
            .iter()
            .filter_map(|p| pyre::translate_ascii(p).ok())
            .filter(|t| !t.fancy)
            .collect();
        let syn = syntax::Config::new().unicode(false).utf8(false);
        let configs = [
            ("default", meta::Config::new()),
            ("dfa(false)", meta::Config::new().dfa(false)),
            (
                "dfa,onepass off",
                meta::Config::new().dfa(false).onepass(false),
            ),
            (
                "pikevm+backtrack only",
                meta::Config::new().dfa(false).onepass(false).hybrid(false),
            ),
        ];
        {
            use regex_automata::hybrid::dfa::DFA;
            use regex_automata::nfa::thompson::{
                self, backtrack::BoundedBacktracker, pikevm::PikeVM,
            };
            let before = CUR.load(Ordering::Relaxed);
            let mut kept = Vec::new();
            for t in &trans {
                let Ok(nfa) = thompson::Compiler::new()
                    .syntax(syn)
                    .configure(thompson::Config::new().shrink(false))
                    .build(&t.pattern)
                else {
                    continue;
                };
                let dfa = DFA::builder().build_from_nfa(nfa.clone()).unwrap();
                let bt = BoundedBacktracker::builder()
                    .build_from_nfa(nfa.clone())
                    .unwrap();
                let pv = PikeVM::builder().build_from_nfa(nfa).unwrap();
                kept.push((dfa, bt, pv));
            }
            let used = CUR.load(Ordering::Relaxed) - before;
            for (label, idx) in [
                ("lazy dfa cache", 0),
                ("backtrack cache", 1),
                ("pikevm cache", 2),
            ] {
                let b = CUR.load(Ordering::Relaxed);
                let mut keep: Vec<Box<dyn std::any::Any>> = Vec::new();
                for (dfa, bt, pv) in &kept {
                    match idx {
                        0 => keep.push(Box::new(dfa.create_cache())),
                        1 => keep.push(Box::new(bt.create_cache())),
                        _ => keep.push(Box::new(pv.create_cache())),
                    }
                }
                let u = CUR.load(Ordering::Relaxed) - b;
                println!(
                    "  {label:22} {:6.1} MB ({:5.0} B each)",
                    u as f64 / 1048576.0,
                    u as f64 / kept.len() as f64
                );
            }
            println!(
                "{:24} {} regexes: heap {:6.1} MB ({:5.0} B each)",
                "slim nfa+lazydfa+bt+pv",
                kept.len(),
                used as f64 / 1048576.0,
                used as f64 / kept.len() as f64
            );
        }
        for (name, cfg) in configs {
            let before = CUR.load(Ordering::Relaxed);
            let res: Vec<_> = trans
                .iter()
                .filter_map(|t| {
                    meta::Regex::builder()
                        .syntax(syn)
                        .configure(cfg.clone())
                        .build(&t.pattern)
                        .ok()
                })
                .collect();
            let used = CUR.load(Ordering::Relaxed) - before;
            let reported: usize = res.iter().map(|r| r.memory_usage()).sum();
            println!(
                "{name:24} {} regexes: heap {:6.1} MB ({:5.0} B each), memory_usage {:5.1} MB",
                res.len(),
                used as f64 / 1048576.0,
                used as f64 / res.len() as f64,
                reported as f64 / 1048576.0
            );
        }
    }
}

#[cfg(all(test, feature = "memtests"))]
#[allow(unsafe_code, clippy::pedantic, clippy::print_stdout)] // memory-measurement harness (reports via --nocapture)
mod memtests_template {
    //! TEXTFSM_TEMPLATE=path cargo test --release --features memtests memtests_template -- --nocapture
    use super::*;
    use crate::template::{self, ValidateError, Validator};

    struct FakeValidator;
    impl Validator for FakeValidator {
        type Err = ();
        fn validate(&mut self, p: &str) -> Result<PyPatternInfo, ValidateError<()>> {
            let t = pyre::translate(p).map_err(|_| ValidateError::Re("x".into()))?;
            Ok(PyPatternInfo {
                groups: t.groups,
                groupindex: t.names,
            })
        }
    }

    #[test]
    fn template_memory() {
        let Ok(path) = std::env::var("TEXTFSM_TEMPLATE") else {
            return;
        };
        let lines: Vec<String> = std::fs::read_to_string(path)
            .unwrap()
            .split_inclusive('\n')
            .map(String::from)
            .collect();
        let cur = || super::memtests::current();
        let a = cur();
        let def = template::parse(&lines, 48, &mut FakeValidator)
            .ok()
            .unwrap();
        let b = cur();
        let nrules: usize = def.states.iter().map(|s| s.rules.len()).sum();
        let prog = Program::build(def);
        let c = cur();
        let mut detail = Vec::new();
        for p in prog.patterns() {
            detail.push(p.memory_usage());
        }
        println!(
            "rules {nrules}: TemplateDef {} B, Program::build +{} B, automata (nfa) {} B",
            b - a,
            c - b,
            detail.iter().sum::<usize>()
        );
        // Build just the slim engines again for comparison.
        let d = cur();
        let mut keep = Vec::new();
        for s in &prog.def.states {
            for r in &s.rules {
                let t = pyre::translate_ascii(&r.regex).unwrap();
                keep.push(Slim::build(&t.pattern, true, true));
            }
        }
        println!("  slim engines alone: {} B", cur() - d);
        let mut keep3 = Vec::new();
        for s in &prog.def.states {
            for r in &s.rules {
                let need = r
                    .info
                    .groupindex
                    .iter()
                    .any(|(n, _)| prog.def.values.iter().any(|v| &v.name == n));
                let before = cur();
                let p = Pattern::build(&r.regex, &r.info, 0, need);
                let used = cur() - before;
                if used > 6000 {
                    println!(
                        "  {:6} B engine={} need_caps={} {}",
                        used,
                        p.engine_name(),
                        need,
                        &r.regex[..r.regex.len().min(90)]
                    );
                }
                keep3.push(p);
            }
        }
        let tot: usize = 0;
        let _ = tot;
        let before = cur();
        drop(keep3);
        println!(
            "  Pattern::build total (freed on drop): {} B",
            before - cur()
        );
        let e = cur();
        let mut keep2 = Vec::new();
        for s in &prog.def.states {
            for r in &s.rules {
                let t = pyre::translate_ascii(&r.regex).unwrap();
                keep2.push(fancy_regex::Regex::new(&format!(r"\A(?:{})", t.pattern)).ok());
            }
        }
        println!(
            "  (for reference: fancy_regex for same patterns: {} B)",
            cur() - e
        );
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::template::{self, ValidateError, Validator};

    struct TestValidator;
    impl Validator for TestValidator {
        type Err = ();
        fn validate(&mut self, p: &str) -> Result<PyPatternInfo, ValidateError<()>> {
            let t = pyre::translate(p).map_err(|_| ValidateError::Re("bad".into()))?;
            Ok(PyPatternInfo {
                groups: t.groups,
                groupindex: t.names,
            })
        }
    }

    fn run_tpl(tpl: &str, text: &str) -> Vec<Vec<String>> {
        let lines: Vec<String> = tpl.split_inclusive('\n').map(String::from).collect();
        let def = template::parse(&lines, 48, &mut TestValidator)
            .ok()
            .unwrap();
        let prog = Program::build(def);
        let mut st = prog.initial_state();
        let mut out = RunOutput::default();
        assert!(prog.run(&mut st, text, true, false, &mut out).is_ok());
        out.rows
            .into_iter()
            .map(|r| {
                r.into_iter()
                    .map(|v| match v {
                        Val::Str(s) => s.to_string(),
                        _ => String::new(),
                    })
                    .collect()
            })
            .collect()
    }

    #[test]
    fn rule_guard_extraction_and_matching() {
        let g1 =
            RuleGuard::from_pattern(r"^\s+Hardware is (?P<X>\w+), address is (?P<Y>\w+)").unwrap();
        assert!(g1.ws_mode == WsMode::Plus);
        assert_eq!(&*g1.prefix, b"Hardware is ");
        assert_eq!(&*g1.substr, b", address is ");
        assert!(!g1.might_match(b"Hardware is x, address is y", 0));
        assert!(g1.might_match(b"  Hardware is x, address is y", 2));
        assert!(!g1.might_match(b"  Hardware is x", 2));

        let g2 = RuleGuard::from_pattern(r"^\s*a?bc").unwrap();
        assert!(g2.ws_mode == WsMode::Star);
        assert_eq!(&*g2.prefix, b"");
        assert_eq!(&*g2.substr, b"bc");
        assert!(g2.might_match(b"bc", 0));

        assert!(RuleGuard::from_pattern(r"^(?i)abc").is_none());
        assert!(RuleGuard::from_pattern(r"^foo|bar").is_none());
        assert!(RuleGuard::from_pattern(r"^\s* \w").is_none());
        assert!(RuleGuard::from_pattern(r"^\S{1,16}$").is_none());
        let g3 = RuleGuard::from_pattern(r"^pre\x41foo").unwrap();
        assert_eq!(&*g3.prefix, b"pre");
        assert_eq!(&*g3.substr, b"");
    }

    #[test]
    fn guarded_rules_match_continue_empty_anchors_and_precedence() {
        let tpl = concat!(
            "Value A (\\w+)\n",
            "Value B (\\w+)\n",
            "Value C (\\w+)\n\n",
            "Start\n",
            "  ^prefix ${A}\\b -> Continue\n",
            "  ^prefix \\w+ ${B}$$ -> Record\n",
            "  ^tag ${A}\n",
            "  ^empty$$ -> Record\n",
            "  ^$$ -> Record\n",
            "  ^prefix (?P<C>\\w+) -> Record\n",
        );
        let mut input = String::new();
        for _ in 0..20 {
            input.push_str("ignore line\n");
        }
        input.push_str("prefix one two\n");
        input.push_str("prefix one two extra\n");
        input.push_str("tag alpha\n");
        input.push_str("empty\n");
        input.push_str("tag beta\n");
        input.push('\n');
        input.push_str("prefix three\n");

        let rows = run_tpl(tpl, &input);
        assert_eq!(
            rows,
            vec![
                vec!["one", "two", ""],
                vec!["one", "", "one"],
                vec!["alpha", "", ""],
                vec!["beta", "", ""],
                vec!["three", "", "three"],
            ]
        );
    }
}
