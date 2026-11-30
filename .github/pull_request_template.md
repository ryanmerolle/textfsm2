## Summary

<!-- What does this change do, and why? Link issues with "Closes #123". -->

## Type of change

- [ ] Bug fix
- [ ] Feature or performance improvement
- [ ] Housekeeping (refactoring, dependencies, CI, tooling)
- [ ] Documentation

## Checklist

- [ ] `uv run --no-sync pytest` passes (`-m ''` for slow cases if the parser changed)
- [ ] `cargo test --lib` passes
- [ ] `uv run --no-sync prek run --all-files` passes
- [ ] Behaviour still matches textfsm: reference suites and
      `tests/differential.py` pass (parser or Rust core changes)
- [ ] `python/textfsm2/_core.pyi` matches `src/lib.rs` (if the extension
      API changed)
- [ ] Benchmarked with `scripts/bench/compare.sh` on release builds
      (performance changes)
- [ ] `CHANGELOG.md` updated under `## Unreleased` (user-visible changes)
