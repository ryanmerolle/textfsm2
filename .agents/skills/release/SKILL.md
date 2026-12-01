---
name: release
description: >-
  Prepare, review and tag a textfsm2 release: run `make release`, open the
  release pull request, check what it generated (review threads, benchmark
  prose against its numbers, CHANGELOG against docs, goals, version), fix
  generator problems in the scripts rather than the generated files, and tag
  after merge. Use this for anything about cutting or reviewing a release,
  for example "release 0.2.0", "review the release PR", "is v0.1.0 ready to
  tag?", or a `release/vX.Y.Z` branch, even if the user does not say "skill".
---

# Release textfsm2

The maintainer-facing procedure is in `CONTRIBUTING.md`, "Release
(maintainers)": the commands, what `make release` does, and the checklist
for the release pull request. Read that section first and follow it. This
skill adds how an agent works through it.

## Ask before anything outward-facing

Ask before each of these, even if an earlier step was approved: committing,
pushing, opening the pull request, posting or resolving pull request
comments, running `gh workflow run release.yaml`, merging, and above all
pushing the `vX.Y.Z` tag (it publishes to PyPI, and a published version
cannot be replaced). Never merge the pull request yourself.

## Preparing (`make release VERSION=X.Y.Z`)

- Run it on a clean, up-to-date `main` after `make refs`. It takes a while
  (release builds plus benchmarks), so run it in the background.
- It commits on `release/vX.Y.Z` itself. If the gate fails, report the failed
  checks; do not rerun with `ARGS=--no-gate` unless the user asks.

## Reviewing the release pull request

Work through the checklist in `CONTRIBUTING.md` in order, and report each
item as passed, fixed, or open with the reason.

- **Review threads:** use the `coderabbit:autofix` skill. Check every claim
  against the files; one fix per approval.
- **Generated docs:** the `bench-*` blocks are generated. Fix wording in
  `scripts/bench/update_docs.py` (or the CHANGELOG wording in
  `scripts/release.py`), then regenerate from the saved run:
  `uv run --no-sync python scripts/bench/update_docs.py --from-json
  .bench/results/summary.json`. Confirm with `git diff` that only the
  intended text changed and no number moved. Hand-edit only the CHANGELOG
  section already written for this release, and keep it consistent with the
  generator.
- **Goals:** list each ✗ and each floor in `scripts/bench/gate.py` that
  lowered a check. Do not lower a floor or reword a claim to hide a miss
  (AGENTS.md, "Invariants").
- **Checks:** after any fix, run `uv run --no-sync prek run --all-files` and
  `uv run --no-sync pytest`, and report the results.

Finish with a short report: what was fixed (files), what is still open, and
whether the branch is ready to merge. Leave the changes uncommitted unless the
user asked for a commit.

## After merge

Give the user the tag commands from `CONTRIBUTING.md`, which tag the release
pull request's merge commit by SHA, never `main`'s current head. Show the SHA
and confirm it is the release merge, and run them only on explicit approval.
Afterward, check the
`Release` workflow run with `gh run list --workflow release.yaml`.
