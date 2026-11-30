#!/usr/bin/env bash
# Compare textfsm implementations with hyperfine (wall time + peak RSS).
#
#   scripts/bench/compare.sh                    # upstream textfsm vs working tree
#   scripts/bench/compare.sh --ref main         # ... and a build of a git ref
#   scripts/bench/compare.sh --no-upstream --ref main   # A/B a change only
#   scripts/bench/compare.sh -w ntc -w oneshot  # selected workloads
#   scripts/bench/compare.sh -- --runs 20       # extra args go to hyperfine
#
# Every implementation gets its own venv under .bench/ with a *release* build
# (benchmarking the debug build from `uv sync` is meaningless) and the
# ntc-templates checkout installed for the realistic workloads. Results are
# written to .bench/results/<workload>.{md,json}.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
BENCH="$ROOT/.bench"
# Standard (GIL) build: a bare 3.15 may resolve to a free-threaded 3.15t.
PYTHON_VERSION="$(cat "$ROOT/.python-version" 2>/dev/null || echo 3.15)+gil"
UPSTREAM_SPEC="${UPSTREAM_SPEC:-textfsm==2.1.1}"

refs=()
workloads=()
upstream=1
hyperfine_args=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    --ref) refs+=("$2"); shift 2 ;;
    -w|--workload) workloads+=("$2"); shift 2 ;;
    --no-upstream) upstream=0; shift ;;
    --) shift; hyperfine_args=("$@"); break ;;
    -h|--help) sed -n '2,15p' "$0"; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done
if [[ ${#workloads[@]} -eq 0 ]]; then
  workloads=(oneshot parse ntc threads)
fi

HYPERFINE="$ROOT/.venv/bin/hyperfine"
[[ -x "$HYPERFINE" ]] || HYPERFINE="$(command -v hyperfine || true)"
[[ -n "$HYPERFINE" ]] || { echo "hyperfine not found: run 'uv sync --group dev'" >&2; exit 1; }
MATURIN="$ROOT/.venv/bin/maturin"
[[ -x "$MATURIN" ]] || MATURIN="maturin"
[[ -f "$ROOT/reference/ntc-templates/pyproject.toml" ]] || { echo "needs the ntc-templates submodule in $ROOT/reference/ntc-templates (run 'make refs')" >&2; exit 1; }

mkdir -p "$BENCH/results"

# Callers run this in $(...), where `set -e` does not apply (and bash 3.2 on
# macOS has no inherit_errexit): fail explicitly so the caller stops.
make_venv() {  # name
  local venv="$BENCH/venv-$1"
  if [[ ! -x "$venv/bin/python" ]]; then
    uv venv -q -p "$PYTHON_VERSION" "$venv" \
      || { echo "failed to create $venv" >&2; exit 1; }
  fi
  # Every run, so a reused venv cannot keep an install of an old checkout path.
  VIRTUAL_ENV="$venv" uv pip install -q --reinstall --no-deps -e "$ROOT/reference/ntc-templates" \
    || { echo "failed to reinstall ntc-templates into $venv" >&2; exit 1; }
  echo "$venv"
}

install_build() {  # name source_dir
  local name="$1" src="$2" venv wheels
  venv="$(make_venv "$name")"
  wheels="$BENCH/wheels/$name"
  rm -rf "$wheels"
  echo "building $name (release) from $src" >&2
  (cd "$src" && "$MATURIN" build --release -q -o "$wheels" >&2)
  VIRTUAL_ENV="$venv" uv pip install -q --reinstall --no-deps "$wheels"/*.whl
}

names=()
if [[ $upstream -eq 1 ]]; then
  venv="$(make_venv upstream)"
  VIRTUAL_ENV="$venv" uv pip install -q "$UPSTREAM_SPEC"
  names+=(upstream)
fi
for ref in "${refs[@]}"; do
  safe="${ref//\//-}"
  tree="$BENCH/worktree-$safe"
  git -C "$ROOT" worktree remove --force "$tree" 2>/dev/null || true
  git -C "$ROOT" worktree add -q --detach "$tree" "$ref"
  install_build "$safe" "$tree"
  names+=("$safe")
done
install_build current "$ROOT"
names+=(current)

workload_args() {
  case "$1" in
    oneshot) echo "oneshot" ;;
    parse) echo "parse --case nxos_bgp --repeat 50" ;;
    ntc) echo "ntc --passes 1" ;;
    threads) echo "threads --threads 4 --total 64" ;;
    *) echo "$1" ;;
  esac
}

cd "$ROOT"
for w in "${workloads[@]}"; do
  args="$(workload_args "$w")"
  cmds=()
  for n in "${names[@]}"; do
    cmds+=(-n "$n" "$BENCH/venv-$n/bin/python -P scripts/bench/workload.py $args")
  done
  echo
  echo "=== $w: workload.py $args"
  "$HYPERFINE" -N --warmup 2 \
    --export-markdown "$BENCH/results/$w.md" \
    --export-json "$BENCH/results/$w.json" \
    "${hyperfine_args[@]}" "${cmds[@]}"
done
echo
echo "Results: $BENCH/results/"
