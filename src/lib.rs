//! `textfsm2._core`: the Rust core of the textfsm2 package.
//!
//! * [`compile_template`] parses and validates a template and compiles every
//!   rule into a native regex. Results are cached process-wide, keyed on the
//!   template text, so constructing `TextFSM` objects repeatedly from the same
//!   template (as `clitable` does on every call) is cheap.
//! * [`Machine`] holds the per-`TextFSM` runtime state and executes
//!   `ParseText` with the GIL released.

mod engine;
mod pyre;
mod template;
mod text;

use std::collections::hash_map::DefaultHasher;
use std::collections::{HashMap, VecDeque};
use std::hash::{Hash, Hasher};
use std::sync::{Arc, Mutex, OnceLock};

use pyo3::create_exception;
use pyo3::exceptions::PyException;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString, PyTuple};

use engine::{CurName, DictItem, Item, RunError, RunOutput, RunState, S, Val, ValState};
use template::{CompileError, PyPatternInfo, ValidateError, Validator};

create_exception!(
    _core,
    TemplateError,
    PyException,
    "Template syntax error (internal)."
);
create_exception!(
    _core,
    FSMError,
    PyException,
    "FSM 'Error' action raised (internal)."
);

// ---------------------------------------------------------------------------
// CPython regex validation
// ---------------------------------------------------------------------------

struct PyValidator<'py> {
    py: Python<'py>,
    re: Option<(Bound<'py, PyAny>, Bound<'py, PyAny>)>,
}

impl<'py> PyValidator<'py> {
    fn new(py: Python<'py>) -> Self {
        Self { py, re: None }
    }

    fn ensure_re(&mut self) -> PyResult<(&Bound<'py, PyAny>, &Bound<'py, PyAny>)> {
        let re = match self.re.take() {
            Some(re) => re,
            None => {
                let re = self.py.import("re")?;
                (re.getattr("compile")?, re.getattr("error")?)
            }
        };
        let (compile, error) = &*self.re.insert(re);
        Ok((compile, error))
    }
}

impl Validator for PyValidator<'_> {
    type Err = PyErr;

    fn validate(&mut self, pattern: &str) -> Result<PyPatternInfo, ValidateError<PyErr>> {
        if let Some((groups, groupindex)) = pyre::validate_fast(pattern) {
            return Ok(PyPatternInfo { groups, groupindex });
        }
        let py = self.py;
        let (compile, error) = self.ensure_re().map_err(ValidateError::Other)?;
        let compiled = match compile.call1((pattern,)) {
            Ok(c) => c,
            Err(e) => {
                if e.get_type(py).is_subclass(error).unwrap_or(false) {
                    let msg = e.value(py).str().map(|s| s.to_string()).unwrap_or_default();
                    return Err(ValidateError::Re(msg));
                }
                return Err(ValidateError::Other(e));
            }
        };
        let info = (|| -> PyResult<PyPatternInfo> {
            let groups: usize = compiled.getattr("groups")?.extract()?;
            let mut groupindex = Vec::new();
            for item in compiled
                .getattr("groupindex")?
                .call_method0("items")?
                .try_iter()?
            {
                let (name, idx): (String, usize) = item?.extract()?;
                groupindex.push((name, idx));
            }
            Ok(PyPatternInfo { groups, groupindex })
        })();
        info.map_err(ValidateError::Other)
    }
}

// ---------------------------------------------------------------------------
// Program (compiled template) and cache
// ---------------------------------------------------------------------------

/// A compiled, immutable template. Shared between all `TextFSM` instances
/// built from the same template text.
#[pyclass(frozen, module = "textfsm2._core")]
struct Program {
    inner: Arc<engine::Program>,
    lines: Arc<[String]>,
    max_name_len: usize,
    describe: OnceLock<Py<PyTuple>>,
    names: Vec<Py<PyString>>,
    state_names: Vec<Py<PyString>>,
    /// Interned dict keys for nested List values, per value index.
    nested_keys: Vec<Vec<Py<PyString>>>,
    end_name: Py<PyString>,
    eof_name: Py<PyString>,
}

type CacheKey = (usize, Arc<[String]>);

struct CacheEntry {
    key: CacheKey,
    program: Py<Program>,
    stamp: u64,
}

struct Cache {
    map: HashMap<u64, Vec<CacheEntry>>,
    order: VecDeque<(u64, CacheKey, u64)>,
    len: usize,
    tick: u64,
    capacity: usize,
    hits: u64,
    misses: u64,
}

static CACHE: Mutex<Option<Cache>> = Mutex::new(None);

fn with_cache<R>(f: impl FnOnce(&mut Cache) -> R) -> R {
    let mut guard = CACHE
        .lock()
        .unwrap_or_else(std::sync::PoisonError::into_inner);
    let cache = guard.get_or_insert_with(|| Cache {
        map: HashMap::new(),
        order: VecDeque::new(),
        len: 0,
        tick: 0,
        // Bounds memory: ~100-250 KB per compiled template incl. warm caches.
        capacity: 128,
        hits: 0,
        misses: 0,
    });
    f(cache)
}

fn hash_lines<'a>(max_name_len: usize, lines: impl ExactSizeIterator<Item = &'a str>) -> u64 {
    let mut h = DefaultHasher::new();
    max_name_len.hash(&mut h);
    lines.len().hash(&mut h);
    for l in lines {
        l.hash(&mut h);
    }
    h.finish()
}

fn key_matches(key: &CacheKey, max_name_len: usize, lines: &[&str]) -> bool {
    key.0 == max_name_len
        && key.1.len() == lines.len()
        && key.1.iter().zip(lines).all(|(a, b)| a == *b)
}

fn evict_one(c: &mut Cache, out: &mut Vec<Py<Program>>) -> bool {
    let Some((h, k, g)) = c.order.pop_front() else {
        return false;
    };
    if let Some(bucket) = c.map.get_mut(&h)
        && let Some(pos) = bucket.iter().position(|e| e.stamp == g && e.key == k)
    {
        let entry = bucket.swap_remove(pos);
        if bucket.is_empty() {
            c.map.remove(&h);
        }
        c.len -= 1;
        out.push(entry.program);
    }
    true
}

fn cache_lookup(
    py: Python<'_>,
    hash: u64,
    max_name_len: usize,
    refs: &[&str],
) -> Option<Py<Program>> {
    // Never call into Python while holding the cache lock.
    with_cache(|c| {
        let mut need_compact = false;
        let found = c.map.get_mut(&hash).and_then(|bucket| {
            let entry = bucket
                .iter_mut()
                .find(|e| key_matches(&e.key, max_name_len, refs))?;
            c.hits += 1;
            if c.order.back().is_none_or(|(_, _, g)| *g != entry.stamp) {
                c.tick += 1;
                entry.stamp = c.tick;
                c.order.push_back((hash, entry.key.clone(), c.tick));
                need_compact = c.order.len() > c.capacity.saturating_mul(4).max(32);
            }
            Some(entry.program.clone_ref(py))
        });
        if found.is_none() {
            c.misses += 1;
        }
        if need_compact {
            let map = &c.map;
            c.order.retain(|(h, k, g)| {
                map.get(h)
                    .is_some_and(|b| b.iter().any(|e| e.stamp == *g && e.key == *k))
            });
        }
        found
    })
}

/// Compile a template given as the list of lines produced by iterating the
/// template file. Returns None when the template uses features that only the
/// reference Python implementation models exactly. Raises `TemplateError` with
/// the `TextFSMTemplateError` message on invalid templates.
#[pyfunction]
fn compile_template(
    py: Python<'_>,
    lines: &Bound<'_, PyList>,
    max_name_len: usize,
) -> PyResult<Option<Py<Program>>> {
    let mut py_strs = Vec::with_capacity(lines.len());
    for item in lines.iter() {
        let Ok(s) = item.cast_exact::<PyString>() else {
            return Ok(None);
        };
        py_strs.push(s.clone());
    }
    let mut refs = Vec::with_capacity(py_strs.len());
    for s in &py_strs {
        let Ok(line) = s.to_str() else {
            return Ok(None);
        };
        refs.push(line);
    }

    let hash = hash_lines(max_name_len, refs.iter().copied());
    if let Some(p) = cache_lookup(py, hash, max_name_len, &refs) {
        return Ok(Some(p));
    }

    let rust_lines: Vec<String> = refs.into_iter().map(str::to_string).collect();
    compile_template_miss(py, hash, rust_lines, max_name_len)
}

fn compile_template_inner(
    py: Python<'_>,
    lines: Vec<String>,
    max_name_len: usize,
) -> PyResult<Option<Py<Program>>> {
    let hash = hash_lines(max_name_len, lines.iter().map(String::as_str));
    let refs: Vec<&str> = lines.iter().map(String::as_str).collect();
    if let Some(p) = cache_lookup(py, hash, max_name_len, &refs) {
        return Ok(Some(p));
    }
    compile_template_miss(py, hash, lines, max_name_len)
}

fn compile_template_miss(
    py: Python<'_>,
    hash: u64,
    lines: Vec<String>,
    max_name_len: usize,
) -> PyResult<Option<Py<Program>>> {
    let key: CacheKey = (max_name_len, Arc::from(lines));
    let mut validator = PyValidator::new(py);
    let def = match template::parse(&key.1, key.0, &mut validator) {
        Ok(d) => d,
        Err(CompileError::Template(msg)) => return Err(TemplateError::new_err(msg)),
        Err(CompileError::Unsupported(_)) => return Ok(None),
        Err(CompileError::Other(e)) => return Err(e),
    };
    let names = def
        .values
        .iter()
        .map(|v| PyString::intern(py, &v.name).unbind())
        .collect();
    let state_names = def
        .states
        .iter()
        .map(|s| PyString::intern(py, &s.name).unbind())
        .collect();
    let inner = py.detach(|| Arc::new(engine::Program::build(def)));
    let nested_keys = nested_keys(py, &inner);
    let program = Py::new(
        py,
        Program {
            inner,
            lines: key.1.clone(),
            max_name_len: key.0,
            describe: OnceLock::new(),
            names,
            state_names,
            nested_keys,
            end_name: PyString::intern(py, "End").unbind(),
            eof_name: PyString::intern(py, "EOF").unbind(),
        },
    )?;
    let (ret, evicted) = with_cache(|c| {
        let mut evicted = Vec::new();
        if c.capacity == 0 {
            return (program, evicted);
        }
        if let Some(existing) = c
            .map
            .get(&hash)
            .and_then(|b| b.iter().find(|e| e.key == key))
        {
            // Another thread compiled the same template concurrently; share
            // the cached Program and drop our duplicate outside the lock.
            let cached = existing.program.clone_ref(py);
            evicted.push(program);
            return (cached, evicted);
        }
        while c.len >= c.capacity {
            if !evict_one(c, &mut evicted) {
                break;
            }
        }
        let ret = program.clone_ref(py);
        c.tick += 1;
        let stamp = c.tick;
        c.order.push_back((hash, key.clone(), stamp));
        c.map.entry(hash).or_default().push(CacheEntry {
            key,
            program,
            stamp,
        });
        c.len += 1;
        (ret, evicted)
    });
    drop(evicted); // release Python references outside the lock
    Ok(Some(ret))
}

/// Drop all cached compiled templates.
#[pyfunction]
fn cache_clear() {
    let dropped: Vec<Py<Program>> = with_cache(|c| {
        c.order.clear();
        c.len = 0;
        c.hits = 0;
        c.misses = 0;
        c.tick = 0;
        c.map
            .drain()
            .flat_map(|(_, v)| v.into_iter().map(|e| e.program))
            .collect()
    });
    drop(dropped);
}

/// (hits, misses, currsize, maxsize), like `functools.lru_cache`.
#[pyfunction]
fn cache_info() -> (u64, u64, usize, usize) {
    with_cache(|c| (c.hits, c.misses, c.len, c.capacity))
}

/// Set how many warmed search-cache sets each compiled template keeps for
/// reuse between runs (0: allocate per run).
#[pyfunction]
fn set_scratch_pool(size: usize) {
    engine::MAX_POOLED_SCRATCH.store(size, std::sync::atomic::Ordering::Relaxed);
}

/// Set the maximum number of cached templates (0 disables caching).
#[pyfunction]
fn set_cache_size(size: usize) {
    let dropped: Vec<Py<Program>> = with_cache(|c| {
        c.capacity = size;
        if size == 0 {
            c.order.clear();
            c.len = 0;
            return c
                .map
                .drain()
                .flat_map(|(_, v)| v.into_iter().map(|e| e.program))
                .collect();
        }
        let mut out = Vec::new();
        while c.len > size {
            if !evict_one(c, &mut out) {
                break;
            }
        }
        out
    });
    drop(dropped);
}

#[pymethods]
impl Program {
    /// Total number of template lines consumed (`TextFSM._line_num`).
    #[getter]
    fn line_num(&self) -> usize {
        self.inner.def.line_num
    }

    /// Structure needed to build the Python object model:
    /// (values, states) with
    ///   values = ((name, regex, template, (option, ...)), ...)
    ///   states = ((name, ((match, regex, `line_op`, `record_op`, `new_state`, `line_num`), ...)), ...)
    fn describe(&self, py: Python<'_>) -> PyResult<Py<PyTuple>> {
        if let Some(d) = self.describe.get() {
            return Ok(d.clone_ref(py));
        }
        let def = &self.inner.def;
        let values = PyTuple::new(
            py,
            def.values
                .iter()
                .map(|v| {
                    let opts = PyTuple::new(py, v.options.iter().map(|o| o.name()))?;
                    (v.name.as_str(), v.regex.as_str(), v.template.as_str(), opts).into_pyobject(py)
                })
                .collect::<PyResult<Vec<_>>>()?,
        )?;
        let states = PyTuple::new(
            py,
            def.states
                .iter()
                .map(|s| {
                    let rules = PyTuple::new(
                        py,
                        s.rules
                            .iter()
                            .map(|r| {
                                (
                                    r.match_.as_str(),
                                    r.regex.as_str(),
                                    r.line_op.as_str(),
                                    r.record_op.as_str(),
                                    r.new_state.as_str(),
                                    r.line_num,
                                )
                                    .into_pyobject(py)
                            })
                            .collect::<PyResult<Vec<_>>>()?,
                    )?;
                    (s.name.as_str(), rules).into_pyobject(py)
                })
                .collect::<PyResult<Vec<_>>>()?,
        )?;
        let d = PyTuple::new(py, [values.into_any(), states.into_any()])?.unbind();
        let _ = self.describe.set(d.clone_ref(py));
        Ok(d)
    }

    /// Value names, as `TextFSM.header` returns for builtin options.
    fn header<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyList>> {
        PyList::new(py, self.names.iter().map(|n| n.bind(py)))
    }

    /// Convert rows produced by `ParseText` directly into a list of dicts.
    fn rows_to_dicts<'py>(
        &self,
        py: Python<'py>,
        rows: &Bound<'py, PyList>,
    ) -> PyResult<Option<Bound<'py, PyList>>> {
        let out = PyList::empty(py);
        let ncols = self.names.len();
        for item in rows.iter() {
            let Ok(row) = item.cast_exact::<PyList>() else {
                return Ok(None);
            };
            let d = PyDict::new(py);
            let n = ncols.min(row.len());
            for (i, name) in self.names.iter().enumerate().take(n) {
                d.set_item(name.bind(py), row.get_item(i)?)?;
            }
            out.append(d)?;
        }
        Ok(Some(out))
    }

    /// `TextFSM.GetValuesByAttrib` for a builtin option name.
    fn values_by_attrib<'py>(
        &self,
        py: Python<'py>,
        attribute: &str,
    ) -> PyResult<Bound<'py, PyList>> {
        let opt = template::Opt::from_name(attribute);
        PyList::new(
            py,
            self.inner
                .def
                .values
                .iter()
                .zip(&self.names)
                .filter(|(v, _)| opt.is_some_and(|o| v.has(o)))
                .map(|(_, n)| n.bind(py)),
        )
    }

    /// Diagnostics: (`python_pattern`, engine) for every compiled pattern,
    /// where engine is "regex", "fancy-regex" or "python".
    fn engines(&self) -> Vec<(String, &'static str)> {
        self.inner
            .patterns()
            .map(|p| (p.source.clone(), p.engine_name()))
            .collect()
    }

    /// Heap bytes held by the compiled automata of this template.
    fn memory_usage(&self) -> usize {
        self.inner
            .patterns()
            .map(engine::Pattern::memory_usage)
            .sum()
    }

    fn __reduce__<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyTuple>> {
        let ctor = py.import("textfsm2._core")?.getattr("compile_template")?;
        let args = (self.lines.to_vec(), self.max_name_len).into_pyobject(py)?;
        PyTuple::new(py, [ctor, args.into_any()])
    }

    // Immutable: copies are the object itself.
    fn __copy__(slf: Py<Self>) -> Py<Self> {
        slf
    }

    fn __deepcopy__(slf: Py<Self>, _memo: &Bound<'_, PyAny>) -> Py<Self> {
        slf
    }
}

// ---------------------------------------------------------------------------
// Conversions between runtime values and Python objects
// ---------------------------------------------------------------------------

struct ToPy<'a, 'py> {
    py: Python<'py>,
    prog: &'a engine::Program,
    def_keys: &'a [Vec<Py<PyString>>],
    memo: HashMap<usize, Bound<'py, PyString>>,
}

impl<'a, 'py> ToPy<'a, 'py> {
    fn new(py: Python<'py>, prog: &'a engine::Program, def_keys: &'a [Vec<Py<PyString>>]) -> Self {
        ToPy {
            py,
            prog,
            def_keys,
            memo: HashMap::new(),
        }
    }

    // Invariant: every `&S` passed to `ToPy` borrows from `out.rows` / `out.old_fills`
    // or `self.st.vals`, which outlive `ToPy`, so no `Arc<str>` allocation can be
    // freed and have its address reused while `self.memo` is live.
    fn str(&mut self, s: &S) -> Bound<'py, PyString> {
        let key = Arc::as_ptr(s).cast::<u8>() as usize;
        let py = self.py;
        self.memo
            .entry(key)
            .or_insert_with(|| PyString::new(py, s))
            .clone()
    }

    fn item(&mut self, vi: usize, item: &Item) -> PyResult<Bound<'py, PyAny>> {
        Ok(match item {
            Item::None => self.py.None().into_bound(self.py),
            Item::Str(s) => self.str(s).into_any(),
            Item::Obj(o) => o.bind(self.py).clone(),
            Item::Dict(d) => {
                if let Some(obj) = d.py.get() {
                    return Ok(obj.bind(self.py).clone());
                }
                let dict = PyDict::new(self.py);
                let keys = &self.def_keys[vi];
                for (k, v) in keys.iter().zip(&d.vals) {
                    match v {
                        Some(s) => dict.set_item(k.bind(self.py), self.str(s))?,
                        None => dict.set_item(k.bind(self.py), self.py.None())?,
                    }
                }
                d.py.get_or_init(|| dict.into_any().unbind())
                    .bind(self.py)
                    .clone()
            }
        })
    }

    fn val(&mut self, vi: usize, v: &Val) -> PyResult<Bound<'py, PyAny>> {
        Ok(match v {
            Val::None => self.py.None().into_bound(self.py),
            Val::Str(s) => self.str(s).into_any(),
            Val::List(items) => self.list(vi, items)?.into_any(),
        })
    }

    fn list(&mut self, vi: usize, items: &[Item]) -> PyResult<Bound<'py, PyList>> {
        let objs = items
            .iter()
            .map(|i| self.item(vi, i))
            .collect::<PyResult<Vec<_>>>()?;
        PyList::new(self.py, objs)
    }

    fn rows(&mut self, rows: &[Vec<Val>], result: &Bound<'py, PyList>) -> PyResult<()> {
        let _ = self.prog;
        for row in rows {
            let cells = row
                .iter()
                .enumerate()
                .map(|(vi, v)| self.val(vi, v))
                .collect::<PyResult<Vec<_>>>()?;
            result.append(PyList::new(self.py, cells)?)?;
        }
        Ok(())
    }
}

/// Converts a Python value back into runtime form; None if unrepresentable.
fn py_to_val(obj: &Bound<'_, PyAny>) -> Option<Val> {
    if obj.is_none() {
        return Some(Val::None);
    }
    if let Ok(s) = obj.cast_exact::<PyString>() {
        return s.to_str().ok().map(|s| Val::Str(S::from(s)));
    }
    if let Ok(l) = obj.cast_exact::<PyList>() {
        return py_to_items(l).map(Val::List);
    }
    None
}

fn py_to_items(list: &Bound<'_, PyList>) -> Option<Vec<Item>> {
    let mut out = Vec::with_capacity(list.len());
    for obj in list.iter() {
        out.push(if obj.is_none() {
            Item::None
        } else if let Ok(s) = obj.cast_exact::<PyString>() {
            Item::Str(S::from(s.to_str().ok()?))
        } else {
            Item::Obj(Arc::new(obj.unbind()))
        });
    }
    Some(out)
}

// ---------------------------------------------------------------------------
// Machine
// ---------------------------------------------------------------------------

/// Runtime state of one `TextFSM` instance.
#[pyclass(module = "textfsm2._core")]
struct Machine {
    program: Py<Program>,
    st: RunState,
}

fn nested_keys(py: Python<'_>, prog: &engine::Program) -> Vec<Vec<Py<PyString>>> {
    prog.values
        .iter()
        .map(|v| match &v.nested {
            Some(n) => n
                .keys
                .iter()
                .map(|k| PyString::intern(py, k).unbind())
                .collect(),
            None => Vec::new(),
        })
        .collect()
}

impl Machine {
    fn name_obj(&self, py: Python<'_>) -> Py<PyString> {
        let p = self.program.get();
        match self.st.name {
            CurName::State(i) => p.state_names[i].clone_ref(py),
            CurName::End => p.end_name.clone_ref(py),
            CurName::Eof => p.eof_name.clone_ref(py),
        }
    }
}

#[pymethods]
impl Machine {
    #[new]
    fn new(program: Py<Program>) -> Self {
        let st = program.get().inner.initial_state();
        Machine { program, st }
    }

    #[getter]
    fn program(&self, py: Python<'_>) -> Py<Program> {
        self.program.clone_ref(py)
    }

    /// `_cur_state_name`.
    #[getter]
    fn state_name(&self, py: Python<'_>) -> Py<PyString> {
        self.name_obj(py)
    }

    /// Index (in state order) of `_cur_state`.
    #[getter]
    fn state_index(&self) -> usize {
        self.st.cur
    }

    /// `TextFSM.Reset` (minus the result list, which Python owns).
    fn reset(&mut self) {
        self.st = self.program.get().inner.initial_state();
    }

    /// Run `ParseText`. New records are appended to `result` (the instance's
    /// `_result` list). Returns False, without doing anything, if `text`
    /// cannot be represented as UTF-8 (lone surrogates); the caller then
    /// uses the reference implementation.
    fn run(
        mut slf: PyRefMut<'_, Self>,
        py: Python<'_>,
        text: &Bound<'_, PyString>,
        eof: bool,
        skip_unmatched: bool,
        result: &Bound<'_, PyList>,
    ) -> PyResult<bool> {
        let Ok(s) = text.to_str() else {
            return Ok(false);
        };
        let prog_py = slf.program.clone_ref(py);
        let prog_ref = prog_py.get();
        let prog = prog_ref.inner.clone();
        let old_len = result.len();
        let mut out = RunOutput::default();
        let this = &mut *slf;
        let st = &mut this.st;
        let res = py.detach(|| prog.run(st, s, eof, skip_unmatched, &mut out));

        // Publish rows produced before any error, as the reference does.
        let mut conv = ToPy::new(py, &prog, &prog_ref.nested_keys);
        conv.rows(&out.rows, result)?;
        for (col, value) in &out.old_fills {
            let value = conv.str(value);
            for r in (0..old_len).rev() {
                let row = result.get_item(r)?;
                if row.get_item(col)?.is_truthy()? {
                    break;
                }
                row.set_item(col, &value)?;
            }
        }

        match res {
            Ok(()) => Ok(true),
            Err(RunError::Fsm(msg)) => Err(FSMError::new_err(msg)),
            Err(RunError::Py(e)) => Err(e),
            Err(RunError::NestedNone(vi)) => {
                // Reproduce CPython's exact TypeError from re.match(None).
                let regex = prog.def.values[vi].regex.as_str();
                py.import("re")?
                    .call_method1("compile", (regex,))?
                    .call_method1("match", (py.None(),))?;
                Err(pyo3::exceptions::PyTypeError::new_err(
                    "expected string or bytes-like object",
                ))
            }
        }
    }

    /// Per-value state as a list of (value, `filldown_memory`, `list_items`).
    fn export_values<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyList>> {
        let p = self.program.get();
        let mut conv = ToPy::new(py, &p.inner, &p.nested_keys);
        let mut out = Vec::with_capacity(self.st.vals.len());
        for (vi, v) in self.st.vals.iter().enumerate() {
            let t = PyTuple::new(
                py,
                [
                    conv.val(vi, &v.val)?,
                    conv.val(vi, &v.mem)?,
                    conv.list(vi, &v.acc)?.into_any(),
                ],
            )?;
            out.push(t);
        }
        PyList::new(py, out)
    }

    /// Replace the runtime state from Python objects. Returns False (leaving
    /// the state untouched) if any part cannot be represented.
    fn import_state(
        &mut self,
        state_index: usize,
        state_name: &str,
        values: &Bound<'_, PyList>,
    ) -> bool {
        let prog = self.program.get().inner.clone();
        if state_index >= prog.states.len() || values.len() != prog.values.len() {
            return false;
        }
        let name = match state_name {
            "End" => CurName::End,
            "EOF" => CurName::Eof,
            other => match prog.def.state_index(other) {
                Some(i) => CurName::State(i),
                None => return false,
            },
        };
        let mut vals = Vec::with_capacity(values.len());
        for t in values.iter() {
            let Ok((v, m, a)) =
                t.extract::<(Bound<'_, PyAny>, Bound<'_, PyAny>, Bound<'_, PyAny>)>()
            else {
                return false;
            };
            let (Some(val), Some(mem)) = (py_to_val(&v), py_to_val(&m)) else {
                return false;
            };
            let Ok(acc_list) = a.cast_exact::<PyList>() else {
                return false;
            };
            let Some(acc) = py_to_items(acc_list) else {
                return false;
            };
            vals.push(ValState { val, mem, acc });
        }
        self.st = RunState {
            cur: state_index,
            name,
            vals,
        };
        true
    }

    fn __copy__(&self, py: Python<'_>) -> Machine {
        Machine {
            program: self.program.clone_ref(py),
            st: self.st.clone(),
        }
    }

    fn __deepcopy__(&self, py: Python<'_>, memo: &Bound<'_, PyAny>) -> PyResult<Machine> {
        Ok(Machine {
            program: self.program.clone_ref(py),
            st: deepcopy_run_state(py, &self.st, memo)?,
        })
    }

    fn __reduce__<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyTuple>> {
        let p = self.program.get();
        let ctor = py
            .import("textfsm2._core")?
            .getattr("_machine_from_state")?;
        let name = self.name_obj(py);
        let args = (
            p.lines.to_vec(),
            p.max_name_len,
            self.st.cur,
            name,
            self.export_values(py)?,
        )
            .into_pyobject(py)?;
        PyTuple::new(py, [ctor, args.into_any()])
    }
}

fn deepcopy_item(
    py: Python<'_>,
    item: &Item,
    deepcopy: &Bound<'_, PyAny>,
    memo: &Bound<'_, PyAny>,
    dict_memo: &mut HashMap<usize, Arc<DictItem>>,
) -> PyResult<Item> {
    Ok(match item {
        Item::None => Item::None,
        Item::Str(s) => Item::Str(s.clone()),
        Item::Obj(o) => Item::Obj(Arc::new(deepcopy.call1((o.bind(py), memo))?.unbind())),
        Item::Dict(d) => {
            let key = Arc::as_ptr(d) as usize;
            if let Some(cloned) = dict_memo.get(&key) {
                return Ok(Item::Dict(cloned.clone()));
            }
            let py_cell = OnceLock::new();
            if let Some(existing) = d.py.get() {
                let copied = deepcopy.call1((existing.bind(py), memo))?.unbind();
                let _ = py_cell.set(copied);
            }
            let cloned = Arc::new(DictItem {
                vals: d.vals.clone(),
                py: py_cell,
            });
            dict_memo.insert(key, cloned.clone());
            Item::Dict(cloned)
        }
    })
}

fn deepcopy_val(
    py: Python<'_>,
    val: &Val,
    deepcopy: &Bound<'_, PyAny>,
    memo: &Bound<'_, PyAny>,
    dict_memo: &mut HashMap<usize, Arc<DictItem>>,
) -> PyResult<Val> {
    Ok(match val {
        Val::None => Val::None,
        Val::Str(s) => Val::Str(s.clone()),
        Val::List(items) => Val::List(
            items
                .iter()
                .map(|i| deepcopy_item(py, i, deepcopy, memo, dict_memo))
                .collect::<PyResult<Vec<_>>>()?,
        ),
    })
}

fn deepcopy_run_state(
    py: Python<'_>,
    st: &RunState,
    memo: &Bound<'_, PyAny>,
) -> PyResult<RunState> {
    let deepcopy = py.import("copy")?.getattr("deepcopy")?;
    let mut dict_memo = HashMap::new();
    let vals = st
        .vals
        .iter()
        .map(|v| {
            Ok(ValState {
                val: deepcopy_val(py, &v.val, &deepcopy, memo, &mut dict_memo)?,
                mem: deepcopy_val(py, &v.mem, &deepcopy, memo, &mut dict_memo)?,
                acc: v
                    .acc
                    .iter()
                    .map(|i| deepcopy_item(py, i, &deepcopy, memo, &mut dict_memo))
                    .collect::<PyResult<Vec<_>>>()?,
            })
        })
        .collect::<PyResult<Vec<_>>>()?;
    Ok(RunState {
        cur: st.cur,
        name: st.name,
        vals,
    })
}

#[pyfunction]
fn _machine_from_state(
    py: Python<'_>,
    lines: Vec<String>,
    max_name_len: usize,
    state_index: usize,
    state_name: &str,
    values: &Bound<'_, PyList>,
) -> PyResult<Machine> {
    let program = compile_template_inner(py, lines, max_name_len)?.ok_or_else(|| {
        pyo3::exceptions::PyValueError::new_err("template no longer compiles natively")
    })?;
    let mut m = Machine::new(program);
    if !m.import_state(state_index, state_name, values) {
        return Err(pyo3::exceptions::PyValueError::new_err(
            "invalid machine state",
        ));
    }
    Ok(m)
}

/// Diagnostics: translate a Python regex to Rust syntax.
/// Returns a dict describing the translation, or None if unsupported.
#[pyfunction]
fn _translate<'py>(py: Python<'py>, pattern: &str) -> PyResult<Option<Bound<'py, PyDict>>> {
    let Ok(t) = pyre::translate(pattern) else {
        return Ok(None);
    };
    let d = PyDict::new(py);
    d.set_item("pattern", t.pattern)?;
    d.set_item("groups", t.groups)?;
    d.set_item("names", t.names)?;
    d.set_item("fancy", t.fancy)?;
    d.set_item("unicode_sensitive", t.unicode_sensitive)?;
    d.set_item("empty_loop", t.empty_loop)?;
    d.set_item("python_only", t.python_only)?;
    Ok(Some(d))
}

/// Diagnostics: the characters of `chars` that the *Rust* translation of a
/// Python pattern matches in full (bypassing every fallback to `CPython`).
#[pyfunction]
fn _rust_matches(pattern: &str, chars: &str) -> PyResult<String> {
    let t = pyre::translate(pattern).map_err(|e| pyo3::exceptions::PyValueError::new_err(e.0))?;
    let re = regex_automata::meta::Regex::new(&format!(r"\A(?:{})\z", t.pattern))
        .map_err(|e| pyo3::exceptions::PyValueError::new_err(e.to_string()))?;
    let mut buf = [0u8; 4];
    Ok(chars
        .chars()
        .filter(|c| re.is_match(&*c.encode_utf8(&mut buf)))
        .collect())
}

#[pymodule(gil_used = false)]
mod _core {
    #[pymodule_export]
    use super::{
        _machine_from_state, _rust_matches, _translate, FSMError, Machine, Program, TemplateError,
        cache_clear, cache_info, compile_template, set_cache_size, set_scratch_pool,
    };

    #[pymodule_init]
    fn init(m: &pyo3::Bound<'_, pyo3::types::PyModule>) -> pyo3::PyResult<()> {
        use pyo3::types::PyModuleMethods;
        m.add("__version__", env!("CARGO_PKG_VERSION"))?;
        // CPython 3.14 changed `\B` to match the empty string; patterns
        // using it go to CPython on older versions (engine.rs).
        crate::engine::set_nonword_boundary_matches_empty(m.py().version_info() >= (3, 14));
        Ok(())
    }
}
