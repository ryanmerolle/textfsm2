//! Template parsing: a faithful port of `TextFSM._Parse` and helpers.
//!
//! Error messages, line numbering and the order in which errors are detected
//! match `textfsm/parser.py` exactly. Regex *validity* is delegated to `CPython`
//! through [`Validator`], so a template is accepted here if and only if the
//! reference implementation accepts it.
//!
//! Where the exact Python behaviour depends on something this port does not
//! model (non-builtin option names, non-ASCII identifiers in state names or
//! actions) the parser returns [`CompileError::Unsupported`] and the caller
//! uses the reference Python implementation instead.

use std::sync::Arc;

use crate::text::{py_isspace, py_isword, py_rstrip, py_strip};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Opt {
    Required,
    Filldown,
    Fillup,
    Key,
    List,
}

impl Opt {
    pub fn from_name(s: &str) -> Option<Opt> {
        Some(match s {
            "Required" => Opt::Required,
            "Filldown" => Opt::Filldown,
            "Fillup" => Opt::Fillup,
            "Key" => Opt::Key,
            "List" => Opt::List,
            _ => return None,
        })
    }

    pub fn name(self) -> &'static str {
        match self {
            Opt::Required => "Required",
            Opt::Filldown => "Filldown",
            Opt::Fillup => "Fillup",
            Opt::Key => "Key",
            Opt::List => "List",
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum LineOp {
    Default,
    Continue,
    Next,
    Error,
}

impl LineOp {
    pub fn as_str(self) -> &'static str {
        match self {
            LineOp::Default => "",
            LineOp::Continue => "Continue",
            LineOp::Next => "Next",
            LineOp::Error => "Error",
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum RecordOp {
    Default,
    Clear,
    Clearall,
    Record,
    NoRecord,
}

impl RecordOp {
    pub fn as_str(self) -> &'static str {
        match self {
            RecordOp::Default => "",
            RecordOp::Clear => "Clear",
            RecordOp::Clearall => "Clearall",
            RecordOp::Record => "Record",
            RecordOp::NoRecord => "NoRecord",
        }
    }
}

/// What `CPython` reported for a compiled pattern.
#[derive(Clone, Debug)]
pub struct PyPatternInfo {
    pub groups: usize,
    pub groupindex: Vec<(String, usize)>,
}

pub enum ValidateError<E> {
    /// `re.error`; carries `str(exc)`.
    Re(String),
    /// Any other exception, propagated unchanged.
    Other(E),
}

pub trait Validator {
    type Err;
    fn validate(&mut self, pattern: &str) -> Result<PyPatternInfo, ValidateError<Self::Err>>;
}

pub enum CompileError<E> {
    Template(String),
    /// Carries the reason, useful when debugging why a template uses the
    /// reference implementation.
    #[allow(dead_code)]
    Unsupported(&'static str),
    Other(E),
}

impl<E> From<ValidateError<E>> for CompileError<E> {
    fn from(e: ValidateError<E>) -> Self {
        match e {
            ValidateError::Re(m) => CompileError::Template(m),
            ValidateError::Other(e) => CompileError::Other(e),
        }
    }
}

#[derive(Debug)]
pub struct ValueDef {
    pub name: String,
    pub regex: String,
    pub template: String,
    pub options: Vec<Opt>,
    pub info: Arc<PyPatternInfo>,
}

impl ValueDef {
    pub fn has(&self, o: Opt) -> bool {
        self.options.contains(&o)
    }
}

#[derive(Debug)]
pub struct RuleDef {
    pub match_: String,
    pub regex: String,
    pub line_op: LineOp,
    pub record_op: RecordOp,
    pub new_state: String,
    pub line_num: usize,
    pub info: Arc<PyPatternInfo>,
}

#[derive(Debug)]
pub struct StateDef {
    pub name: String,
    pub rules: Vec<RuleDef>,
}

#[derive(Debug)]
pub struct TemplateDef {
    pub values: Vec<ValueDef>,
    /// In definition order, with `End` removed (as `_ValidateFSM` does).
    pub states: Vec<StateDef>,
    pub line_num: usize,
}

impl TemplateDef {
    pub fn state_index(&self, name: &str) -> Option<usize> {
        self.states.iter().position(|s| s.name == name)
    }
}

const LINE_OPS: [&str; 3] = ["Continue", "Next", "Error"];
const RECORD_OPS: [&str; 4] = ["Clear", "Clearall", "Record", "NoRecord"];

/// `comment_regex = re.compile(r'^\s*#')`
fn is_comment(line: &str) -> bool {
    line.trim_start_matches(py_isspace).starts_with('#')
}

struct Parser<'a, V: Validator> {
    lines: &'a [String],
    pos: usize,
    line_num: usize,
    max_name_len: usize,
    validator: &'a mut V,
}

type R<T, E> = Result<T, CompileError<E>>;

fn template_err<T, E>(msg: String) -> R<T, E> {
    Err(CompileError::Template(msg))
}

pub fn parse<V: Validator>(
    lines: &[String],
    max_name_len: usize,
    validator: &mut V,
) -> Result<TemplateDef, CompileError<V::Err>> {
    let mut p = Parser {
        lines,
        pos: 0,
        line_num: 0,
        max_name_len,
        validator,
    };
    let values = p.parse_variables()?;
    let mut states: Vec<StateDef> = Vec::new();
    loop {
        let name = p.parse_state(&values, &mut states)?;
        if name.is_empty() {
            break;
        }
    }
    validate_fsm(&mut states)?;
    Ok(TemplateDef {
        values,
        states,
        line_num: p.line_num,
    })
}

impl<'a, V: Validator> Parser<'a, V> {
    fn next_line(&mut self) -> Option<&'a str> {
        let l = self.lines.get(self.pos)?;
        self.pos += 1;
        self.line_num += 1;
        Some(l.as_str())
    }

    fn parse_variables(&mut self) -> R<Vec<ValueDef>, V::Err> {
        let mut values: Vec<ValueDef> = Vec::new();
        while let Some(raw) = self.next_line() {
            let line = py_rstrip(raw);
            if line.is_empty() {
                return Ok(values);
            }
            if is_comment(line) {
                continue;
            }
            if line.starts_with("Value ") {
                let value = match self.parse_value(line) {
                    Ok(v) => v,
                    Err(CompileError::Template(m)) => {
                        return template_err(format!("{} Line {}.", m, self.line_num));
                    }
                    Err(e) => return Err(e),
                };
                if values.iter().any(|v| v.name == value.name) {
                    return template_err(format!(
                        "Duplicate declarations for Value '{}'. Line: {}.",
                        value.name, self.line_num
                    ));
                }
                values.push(value);
            } else if values.is_empty() {
                return template_err("No Value definitions found.".into());
            } else {
                return template_err(format!(
                    "Expected blank line after last Value entry. Line: {}.",
                    self.line_num
                ));
            }
        }
        Ok(values)
    }

    /// `TextFSMValue.Parse`.
    fn parse_value(&mut self, line: &str) -> R<ValueDef, V::Err> {
        let tokens: Vec<&str> = line.split(' ').collect();
        if tokens.len() < 3 {
            return template_err("Expect at least 3 tokens on line.".into());
        }
        let mut options: Vec<Opt> = Vec::new();
        let (name, regex) = if !tokens[2].starts_with('(') {
            for opt_name in tokens[1].split(',') {
                match Opt::from_name(opt_name) {
                    Some(o) => {
                        if options.contains(&o) {
                            return template_err(format!("Duplicate option \"{opt_name}\""));
                        }
                        options.push(o);
                    }
                    // Unknown names go through `getattr(options_cls, name)`
                    // in Python; let the reference implementation decide.
                    None => return Err(CompileError::Unsupported("non-builtin option")),
                }
            }
            (tokens[2].to_string(), tokens[3..].join(" "))
        } else {
            (tokens[1].to_string(), tokens[2..].join(" "))
        };

        if name.chars().count() > self.max_name_len || name.contains('\\') {
            return template_err(format!("Invalid Value name '{name}' or name too long."));
        }

        let rc: Vec<char> = regex.chars().collect();
        // google/textfsm#154: the final ')' is escaped only by an odd number of
        // backslashes before it, so `(boo\\)` (an escaped backslash) is valid.
        let backslashes = rc.iter().rev().skip(1).take_while(|&&c| c == '\\').count();
        if rc.is_empty() || rc[0] != '(' || rc[rc.len() - 1] != ')' || backslashes % 2 == 1 {
            return template_err(format!(
                "Value '{regex}' must be contained within a '()' pair."
            ));
        }
        let info = Arc::new(self.validator.validate(&regex)?);
        let template = format!("(?P<{}>{}", name, &regex[1..]);
        Ok(ValueDef {
            name,
            regex,
            template,
            options,
            info,
        })
    }

    /// `TextFSM._ParseFSMState`; returns the state name or "" at EOF.
    fn parse_state(
        &mut self,
        values: &[ValueDef],
        states: &mut Vec<StateDef>,
    ) -> R<String, V::Err> {
        let mut state_name = String::new();
        while let Some(raw) = self.next_line() {
            let line = py_rstrip(raw);
            if !line.is_empty() && !is_comment(line) {
                let mut valid = true;
                for c in line.chars() {
                    match py_isword(c) {
                        Some(true) => {}
                        Some(false) => {
                            valid = false;
                            break;
                        }
                        None => return Err(CompileError::Unsupported("non-ASCII state name")),
                    }
                }
                if !valid
                    || line.chars().count() > self.max_name_len
                    || LINE_OPS.contains(&line)
                    || RECORD_OPS.contains(&line)
                {
                    return template_err(format!(
                        "Invalid state name: '{}'. Line: {}",
                        line, self.line_num
                    ));
                }
                if states.iter().any(|s| s.name == line) {
                    return template_err(format!(
                        "Duplicate state name: '{}'. Line: {}",
                        line, self.line_num
                    ));
                }
                states.push(StateDef {
                    name: line.to_string(),
                    rules: Vec::new(),
                });
                state_name = line.to_string();
                break;
            }
        }

        while let Some(raw) = self.next_line() {
            let line = py_rstrip(raw);
            if line.is_empty() {
                break;
            }
            if is_comment(line) {
                continue;
            }
            if !(line.starts_with(" ^") || line.starts_with("  ^") || line.starts_with("\t^")) {
                return template_err(format!(
                    "Missing white space or carat ('^') before rule. Line: {}",
                    self.line_num
                ));
            }
            let rule = self.parse_rule(line, values)?;
            #[expect(
                clippy::expect_used,
                reason = "the loop above pushed this state before any rule is read"
            )]
            states.last_mut().expect("state exists").rules.push(rule);
        }
        Ok(state_name)
    }

    /// `TextFSMRule.__init__`.
    fn parse_rule(&mut self, line: &str, values: &[ValueDef]) -> R<RuleDef, V::Err> {
        let line_num = self.line_num;
        let line = py_strip(line);
        if line.is_empty() {
            return template_err(format!("Null data in FSMRule. Line: {line_num}"));
        }
        if line.contains('\n') {
            return Err(CompileError::Unsupported("embedded newline in rule"));
        }

        // MATCH_ACTION = r'(?P<match>.*)(\s->(?P<action>.*))' -- greedy, so
        // the *last* whitespace-prefixed '->' splits match from action.
        let mut split: Option<(usize, usize)> = None;
        for (i, c) in line.char_indices() {
            if py_isspace(c) && line[i + c.len_utf8()..].starts_with("->") {
                split = Some((i, i + c.len_utf8() + 2));
            }
        }
        let (match_, action) = match split {
            Some((m_end, a_start)) => (&line[..m_end], Some(&line[a_start..])),
            None => (line, None),
        };

        let regex = if values.is_empty() {
            match_.to_string()
        } else {
            match substitute(match_, values) {
                Some(r) => r,
                None => {
                    return template_err(format!(
                        "Duplicate or invalid variable substitution: '{match_}'. Line: {line_num}."
                    ));
                }
            }
        };

        let info = match self.validator.validate(&regex) {
            Ok(i) => Arc::new(i),
            Err(ValidateError::Re(_)) => {
                return template_err(format!(
                    "Invalid regular expression: '{regex}'. Line: {line_num}."
                ));
            }
            Err(ValidateError::Other(e)) => return Err(CompileError::Other(e)),
        };

        let mut rule = RuleDef {
            match_: match_.to_string(),
            regex,
            line_op: LineOp::Default,
            record_op: RecordOp::Default,
            new_state: String::new(),
            line_num,
            info,
        };

        let Some(action) = action else {
            return Ok(rule);
        };

        let parsed = match parse_action(action) {
            Ok(p) => p,
            Err(ActionError::Unsupported) => {
                return Err(CompileError::Unsupported("non-ASCII rule action"));
            }
            Err(ActionError::NoMatch) => {
                return template_err(format!("Badly formatted rule '{line}'. Line: {line_num}."));
            }
        };
        rule.line_op = parsed.0;
        rule.record_op = parsed.1;
        rule.new_state = parsed.2;

        if rule.line_op == LineOp::Continue && !rule.new_state.is_empty() {
            return template_err(format!(
                "Action '{}' with new state {} specified. Line: {}.",
                rule.line_op.as_str(),
                rule.new_state,
                line_num
            ));
        }
        // re.match(r'\w+', new_state): only the first character matters.
        if rule.line_op != LineOp::Error
            && let Some(first) = rule.new_state.chars().next()
        {
            match py_isword(first) {
                Some(true) => {}
                Some(false) => {
                    return template_err(format!(
                        "Alphanumeric characters only in state names. Line: {line_num}."
                    ));
                }
                None => return Err(CompileError::Unsupported("non-ASCII state name")),
            }
        }
        Ok(rule)
    }
}

/// `string.Template(text).substitute(value_map)`; `None` on `ValueError` or
/// `KeyError`.
fn substitute(text: &str, values: &[ValueDef]) -> Option<String> {
    let b = text.as_bytes();
    let mut out = String::with_capacity(text.len() * 2);
    let mut i = 0;
    let mut last = 0;
    let is_start = |c: u8| c == b'_' || c.is_ascii_alphabetic();
    let is_cont = |c: u8| c == b'_' || c.is_ascii_alphanumeric();
    let lookup = |name: &str| {
        values
            .iter()
            .find(|v| v.name == name)
            .map(|v| v.template.as_str())
    };
    while i < b.len() {
        if b[i] != b'$' {
            i += 1;
            continue;
        }
        out.push_str(&text[last..i]);
        match b.get(i + 1) {
            Some(b'$') => {
                out.push('$');
                i += 2;
            }
            Some(&c) if is_start(c) => {
                let mut j = i + 2;
                while j < b.len() && is_cont(b[j]) {
                    j += 1;
                }
                out.push_str(lookup(&text[i + 1..j])?);
                i = j;
            }
            Some(b'{') if b.get(i + 2).is_some_and(|&c| is_start(c)) => {
                let mut j = i + 3;
                while j < b.len() && is_cont(b[j]) {
                    j += 1;
                }
                if b.get(j) != Some(&b'}') {
                    return None; // invalid placeholder
                }
                out.push_str(lookup(&text[i + 2..j])?);
                i = j + 1;
            }
            _ => return None, // invalid placeholder
        }
        last = i;
    }
    out.push_str(&text[last..]);
    Some(out)
}

enum ActionError {
    NoMatch,
    Unsupported,
}

/// Matches `ACTION_RE`, then `ACTION2_RE`, then `ACTION3_RE`, reproducing the
/// backtracking behaviour of those regular expressions.
fn parse_action(a: &str) -> Result<(LineOp, RecordOp, String), ActionError> {
    let ws_plus = |i: usize| -> Option<usize> {
        let rest = &a[i..];
        let trimmed = rest.trim_start_matches(py_isspace);
        if trimmed.len() == rest.len() {
            None
        } else {
            Some(a.len() - trimmed.len())
        }
    };
    // (\s+(?P<new_state>\w+|\".*\"))?$
    let tail = |i: usize| -> Result<Option<String>, ActionError> {
        if let Some(j) = ws_plus(i) {
            let rest = &a[j..];
            if !rest.is_empty() {
                let mut all_word = true;
                for c in rest.chars() {
                    match py_isword(c) {
                        Some(true) => {}
                        Some(false) => {
                            all_word = false;
                            break;
                        }
                        None => return Err(ActionError::Unsupported),
                    }
                }
                if all_word {
                    return Ok(Some(rest.to_string()));
                }
                if rest.len() >= 2 && rest.starts_with('"') && rest.ends_with('"') {
                    return Ok(Some(rest.to_string()));
                }
            }
        }
        if i == a.len() {
            Ok(Some(String::new()))
        } else {
            Ok(None)
        }
    };

    let line_ops = [
        (LineOp::Continue, "Continue"),
        (LineOp::Next, "Next"),
        (LineOp::Error, "Error"),
    ];
    let rec_ops = [
        (RecordOp::Clear, "Clear"),
        (RecordOp::Clearall, "Clearall"),
        (RecordOp::Record, "Record"),
        (RecordOp::NoRecord, "NoRecord"),
    ];

    // ACTION_RE
    if let Some(j) = ws_plus(0) {
        for (lop, ls) in line_ops {
            if !a[j..].starts_with(ls) {
                continue;
            }
            let k = j + ls.len();
            if a[k..].starts_with('.') {
                for (rop, rs) in rec_ops {
                    if a[k + 1..].starts_with(rs)
                        && let Some(ns) = tail(k + 1 + rs.len())?
                    {
                        return Ok((lop, rop, ns));
                    }
                }
            }
            if let Some(ns) = tail(k)? {
                return Ok((lop, RecordOp::Default, ns));
            }
        }
        // ACTION2_RE
        for (rop, rs) in rec_ops {
            if a[j..].starts_with(rs)
                && let Some(ns) = tail(j + rs.len())?
            {
                return Ok((LineOp::Default, rop, ns));
            }
        }
    }
    // ACTION3_RE
    if let Some(ns) = tail(0)? {
        return Ok((LineOp::Default, RecordOp::Default, ns));
    }
    Err(ActionError::NoMatch)
}

/// `TextFSM._ValidateFSM`.
fn validate_fsm<E>(states: &mut Vec<StateDef>) -> R<(), E> {
    if !states.iter().any(|s| s.name == "Start") {
        return template_err("Missing state 'Start'.".into());
    }
    if states
        .iter()
        .any(|s| s.name == "End" && !s.rules.is_empty())
    {
        return template_err("Non-Empty 'End' state.".into());
    }
    if states
        .iter()
        .any(|s| s.name == "EOF" && !s.rules.is_empty())
    {
        return template_err("Non-Empty 'EOF' state.".into());
    }
    states.retain(|s| s.name != "End");
    for s in states.iter() {
        for r in &s.rules {
            if r.line_op == LineOp::Error {
                continue;
            }
            if r.new_state.is_empty() || r.new_state == "End" || r.new_state == "EOF" {
                continue;
            }
            if !states.iter().any(|t| t.name == r.new_state) {
                return template_err(format!(
                    "State '{}' not found, referenced in state '{}'",
                    r.new_state, s.name
                ));
            }
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn actions() {
        let ok = |s: &str| {
            parse_action(s)
                .ok()
                .map(|(l, r, n)| (l.as_str(), r.as_str(), n))
        };
        assert_eq!(
            ok(" Next.Record End"),
            Some(("Next", "Record", "End".into()))
        );
        assert_eq!(ok(" Clearall"), Some(("", "Clearall", String::new())));
        assert_eq!(
            ok(" Next.Clearall"),
            Some(("Next", "Clearall", String::new()))
        );
        assert_eq!(ok("  Boo"), Some(("", "", "Boo".into())));
        assert_eq!(
            ok(" Error \"Hello World\""),
            Some(("Error", "", "\"Hello World\"".to_string()))
        );
        assert_eq!(ok(" Next Next Next"), None);
        assert_eq!(ok(" Boo.hoo"), None);
        assert_eq!(ok(" Record.Next"), None);
        assert_eq!(ok(""), Some(("", "", String::new())));
    }
}
