# Common tasks for textfsm2. Run `make` or `make help` for the list.
#
# Targets are thin wrappers around the commands in AGENTS.md and README.md;
# CI runs the same tools through prek and pytest.

.DEFAULT_GOAL := help
SHELL := bash

UV_RUN := uv run --no-sync
PY := .venv/bin/python
# The standard (GIL) build of the Python in .python-version: a bare `3.15`
# can resolve to the free-threaded 3.15t when both are installed, and some
# tools (zensical for `make docs`) have no 3.15t wheels.
STD_PYTHON := $(shell cat .python-version)+gil

# Extra arguments, e.g. `make test ARGS='-k clitable'` or
# `make bench ARGS='--ref main -w ntc'`.
ARGS ?=

.PHONY: help
help: ## Show this help
	@echo "Usage: make <target> [ARGS='...']"
	@awk 'BEGIN {FS = ":.*## "} \
		/^##@/ {printf "\n\033[1m%s\033[0m\n", substr($$0, 5); next} \
		/^[a-zA-Z0-9_-]+:.*## / {printf "  \033[36m%-16s\033[0m %s\n", $$1, $$2}' \
		$(MAKEFILE_LIST)

##@ Setup

.PHONY: sync
sync: ## Build the extension (editable profile) and install dev tools
	@# --reinstall-package: the editable build puts _core.abi3.so in
	@# python/textfsm2/, which the dev container shares with the host; always
	@# rebuild it for this platform (seconds, the build is incremental).
	uv sync --python $(STD_PYTHON) --group dev --reinstall-package textfsm2
	@# `uv sync` removes the editable ntc-templates install; restore it.
	@if [ -f reference/ntc-templates/pyproject.toml ]; then uv pip install -q --no-deps -e ./reference/ntc-templates; fi

.PHONY: hooks
hooks: ## Install the prek git hooks
	$(UV_RUN) prek install

.PHONY: refs
refs: ## Check out the pinned textfsm and ntc-templates submodules
	git submodule update --init --depth 1
	uv pip install -q --no-deps -e ./reference/ntc-templates

##@ Test

.PHONY: test
test: ## Run the project test suite (fast cases)
	$(UV_RUN) pytest $(ARGS)

.PHONY: test-all
test-all: ## Run the project test suite including slow cases
	$(UV_RUN) pytest -m '' $(ARGS)

.PHONY: test-151
test-151: ## Run the upstream textfsm suite with google/textfsm#151 behaviour
	TEXTFSM_SKIP_NONPARTICIPATING_GROUPS=1 $(UV_RUN) pytest -q tests/upstream_textfsm $(ARGS)

FT_ENV := .bench/venv-ft
FT_PYTHON := $(shell cat .python-version)t

.PHONY: test-ft
test-ft: ## Run the tests on free-threaded Python (3.15t) under gilguard, as CI does
	UV_PROJECT_ENVIRONMENT=$(FT_ENV) uv sync -q --python $(FT_PYTHON) --no-default-groups --group test
	@if [ -f reference/ntc-templates/pyproject.toml ]; then VIRTUAL_ENV=$(FT_ENV) uv pip install -q --no-deps -e ./reference/ntc-templates; fi
	UV_PROJECT_ENVIRONMENT=$(FT_ENV) uv run --no-sync pytest -q -p gilguard $(ARGS)

.PHONY: test-rust
test-rust: ## Run the Rust unit tests
	cargo test --lib $(ARGS)

.PHONY: fuzz
fuzz: ## Run a longer regex-translation fuzz (SEEDS=400)
	TEXTFSM_FUZZ_SEEDS=$(or $(SEEDS),400) $(UV_RUN) pytest tests/test_regex_fuzz.py $(ARGS)

# pytest with `import textfsm` redirected to textfsm2, for suites written
# against textfsm. Run from a submodule directory, hence the absolute path.
ALIASED_PYTEST := $(CURDIR)/$(PY) -c "import textfsm2, pytest, sys; textfsm2.alias_textfsm(); sys.exit(pytest.main(sys.argv[1:]))"
# textfsm's tests for google/textfsm#151, which textfsm2 does not follow by
# default (docs/explanation/compatibility.md). The default-mode run leaves
# them out; the opt-in run includes them and they must pass. Default-mode
# behaviour is checked by tests/upstream_textfsm (strict xfail) and
# upstream/repros/issue_151_nonparticipating_group.py. The IDs are relative
# to the repository root: pytest takes its rootdir from our pyproject.toml.
ISSUE_151_TESTS := \
	reference/textfsm/tests/textfsm_test.py::UnitTestFSM::testAlternationWithoutValueGroup \
	reference/textfsm/tests/textfsm_test.py::UnitTestFSM::testFilldownAlternationWithoutValueGroup

.PHONY: reference
reference: refs ## Run the textfsm and ntc-templates reference suites
	cd reference/textfsm && $(ALIASED_PYTEST) -q --import-mode=importlib tests $(addprefix --deselect ,$(ISSUE_151_TESTS))
	cd reference/textfsm && TEXTFSM_SKIP_NONPARTICIPATING_GROUPS=1 $(ALIASED_PYTEST) -q --import-mode=importlib tests
	cd reference/ntc-templates && $(ALIASED_PYTEST) -q tests

.PHONY: differential
differential: refs ## Differential test against the reference implementation (one worker per CPU)
	$(PY) -P tests/differential.py --ref reference/textfsm/textfsm/parser.py \
		--skip-nonparticipating --templates reference/ntc-templates/ntc_templates/templates \
		--inputs reference/ntc-templates/tests --jobs 0 $(ARGS)

.PHONY: upstream
upstream: refs ## Run the upstream repros against textfsm 2.1.1, main and textfsm2 (upstream/)
	$(UV_RUN) python upstream/run.py

.PHONY: coverage
coverage: ## Line coverage of the Python package and Rust core (needs cargo-llvm-cov)
	$(UV_RUN) python scripts/impact.py coverage --out .bench/impact/head-cov.json
	$(UV_RUN) python scripts/impact.py report --head-cov .bench/impact/head-cov.json --out .bench/impact/impact.md

.PHONY: check
check: lint test test-rust docs ## Lint, the Python and Rust tests, and a strict docs build

##@ Lint and format

.PHONY: lint
lint: ## Run every prek check, as CI does
	$(UV_RUN) prek run --all-files

.PHONY: lint-python
lint-python: ## ruff check, ruff format, ty and pyrefly
	$(UV_RUN) prek run --all-files ruff-check ruff-format ty pyrefly validate-pyproject

.PHONY: lint-rust
lint-rust: ## rustfmt and clippy (pedantic, warnings denied)
	$(UV_RUN) prek run --all-files rustfmt clippy

.PHONY: deny
deny: ## Check Rust dependencies: advisories, licenses, duplicates (needs cargo-deny)
	cargo deny --locked check

.PHONY: lint-docs
lint-docs: ## rumdl (Markdown)
	$(UV_RUN) prek run --all-files rumdl

.PHONY: lint-toml
lint-toml: ## tombi lint and format (TOML)
	$(UV_RUN) prek run --all-files tombi-lint tombi-format

.PHONY: complexity-snapshot
complexity-snapshot: ## Record today's complex functions in complexipy-snapshot.json (prek fails on new or worse ones)
	$(UV_RUN) complexipy --snapshot-create python scripts tests upstream

.PHONY: fmt
fmt: ## Format Python and Rust code
	$(UV_RUN) ruff format
	cargo fmt --all

##@ Build

.PHONY: build
build: ## Build a release wheel into dist/
	$(UV_RUN) maturin build --release --out dist

.PHONY: sdist
sdist: ## Build the sdist into dist/ and check its contents
	rm -f dist/textfsm2-*.tar.gz
	$(UV_RUN) maturin sdist --out dist
	$(UV_RUN) python scripts/check_sdist.py dist/textfsm2-*.tar.gz

##@ Docs

# Separate env on the standard (GIL) Python: zensical has no 3.15t wheels,
# and syncing `.venv` with `--group docs` would wipe the editable
# ntc-templates install.
DOCS_ENV := .bench/venv-docs

.PHONY: docs
docs: ## Build the docs site into site/ (strict: a broken link, anchor, include or macro fails it)
	UV_PROJECT_ENVIRONMENT=$(DOCS_ENV) uv sync -q --python $(STD_PYTHON) --only-group docs
	UV_PROJECT_ENVIRONMENT=$(DOCS_ENV) uv run --no-sync zensical build --strict --clean

.PHONY: docs-serve
docs-serve: ## Serve the docs site locally with live reload
	UV_PROJECT_ENVIRONMENT=$(DOCS_ENV) uv sync -q --python $(STD_PYTHON) --only-group docs
	UV_PROJECT_ENVIRONMENT=$(DOCS_ENV) uv run --no-sync zensical serve

##@ Benchmarks

.PHONY: bench
bench: ## Compare release builds with hyperfine (ARGS='--ref main -w ntc')
	scripts/bench/compare.sh $(ARGS)

.PHONY: bench-docs
bench-docs: ## Run the benchmark suite and update the docs' benchmark sections
	$(UV_RUN) python scripts/bench/update_docs.py $(ARGS)

.PHONY: gate
gate: ## Measure release builds and run the benchmark gate (ARGS='--base main --record')
	@[ -f reference/ntc-templates/pyproject.toml ] || { echo "run 'make refs' first" >&2; exit 1; }
	$(UV_RUN) python scripts/bench/gate.py run $(ARGS)

.PHONY: impact
impact: ## Coverage and ntc-templates speed of this tree vs a ref (REF=main), as CI comments on PRs
	@[ -f reference/ntc-templates/pyproject.toml ] || { echo "run 'make refs' first" >&2; exit 1; }
	git worktree remove --force .bench/impact/base-tree 2>/dev/null || true
	git worktree add --detach .bench/impact/base-tree $(or $(REF),main)
	$(UV_RUN) python scripts/impact.py coverage --out .bench/impact/head-cov.json
	$(UV_RUN) python scripts/impact.py coverage --name base --src .bench/impact/base-tree --out .bench/impact/base-cov.json
	$(UV_RUN) python scripts/impact.py perf --base-src .bench/impact/base-tree --out .bench/impact/perf.json $(ARGS)
	git worktree remove --force .bench/impact/base-tree
	$(UV_RUN) python scripts/impact.py report --head-cov .bench/impact/head-cov.json \
		--base-cov .bench/impact/base-cov.json --perf .bench/impact/perf.json --out .bench/impact/impact.md

##@ Release

.PHONY: release
release: ## Prepare release VERSION=X.Y.Z: bump, measure impact, refresh docs, commit on release/vX.Y.Z
	@[ -n "$(VERSION)" ] || { echo "usage: make release VERSION=X.Y.Z" >&2; exit 1; }
	$(UV_RUN) python scripts/release.py $(VERSION) $(ARGS)

##@ Clean

.PHONY: clean
clean: ## Remove build outputs and caches (run `make sync` afterwards)
	rm -rf dist site .cache target .pytest_cache .ruff_cache .rumdl_cache .complexipy_cache .bench/impact
	rm -f python/textfsm2/*.so python/textfsm2/*.pyd
	find . -name __pycache__ -type d -not -path './.venv/*' -prune -exec rm -rf {} +
