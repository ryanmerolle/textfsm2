# Benchmark results

Benchmark runs worth keeping, so that a later change can be compared with them
and a decision can point at its evidence. Each run is a pair of files written
by `scripts/bench/gate.py run --record` (and by `make release`, for every
release):

- `<date>-<label>-py<python>-<machine>.json`: the raw measurements
  (`scripts/impact.py perf`) and every gate check.
- `<date>-<label>-py<python>-<machine>.md`: the same as tables.

`<machine>` is the CPU and OS (`apple-m1-pro-darwin`), never the host name;
pass `--machine` to name it yourself.

## Rules

- **Compare only results from the same machine.** Ratios (textfsm2 vs
  textfsm, free-threaded vs standard) carry over between machines roughly;
  absolute times do not.
- **Release builds only.** `gate.py` builds release wheels itself; never
  record numbers from the editable `uv sync` build.
- **Quiet machine, on AC power.** `gate.py` warns when the load average is
  high.
- **Keep the losers too.** When a prototype is measured and rejected, record
  it with a label that says so (`--label rejected-<idea>`) and say why in the
  `.md` file, so nobody measures it again.
