#!/usr/bin/env bash
# One-time setup of a new dev container (devcontainer.json postCreateCommand).
set -euo pipefail
cd "$(dirname "$0")/.."

# Named volumes are created owned by root, and so is any parent directory
# Docker creates to mount one: ~/.cache, for the uv cache at ~/.cache/uv.
# Other tools (prek, pip) keep their caches in ~/.cache too.
sudo chown "$(id -u):$(id -g)" "$HOME/.cache"
sudo chown -R "$(id -u):$(id -g)" target .venv .bench "$HOME/.cache/uv"

rustup toolchain install          # the version pinned in rust-toolchain.toml
rustup component add llvm-tools   # Rust coverage: make coverage, make impact

# Prebuilt cargo tools in seconds instead of compiling them.
if ! command -v cargo-binstall >/dev/null; then
  curl -L --proto '=https' --tlsv1.2 -sSf \
    https://raw.githubusercontent.com/cargo-bins/cargo-binstall/main/install-from-binstall-release.sh | bash
fi
cargo binstall -y cargo-deny cargo-llvm-cov   # make deny; make coverage

uv python install 3.15 3.15t      # standard for .venv, free-threaded for make test-ft
make sync                         # .venv on 3.15+gil, editable build, dev tools
make refs                         # textfsm and ntc-templates submodules

# Git hooks are not installed: run `make hooks` if you want lint checks on
# every commit.
