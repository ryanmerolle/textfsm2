"""zensical.toml: every page in the docs navigation is listed in llms.txt."""

import tomllib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

CONFIG = Path(__file__).resolve().parents[1] / "zensical.toml"
if not CONFIG.is_file():  # not in the sdist
    pytest.skip("needs zensical.toml (a git checkout)", allow_module_level=True)


def _nav_pages(entries: list[Any]) -> Iterator[str]:
    for entry in entries:
        if isinstance(entry, str):  # a section's index page (navigation.indexes)
            yield entry
            continue
        for value in entry.values():
            if isinstance(value, list):
                yield from _nav_pages(value)
            else:
                yield value


def test_llmstxt_lists_every_nav_page() -> None:
    with CONFIG.open("rb") as f:
        project = tomllib.load(f)["project"]
    nav = set(_nav_pages(project["nav"]))
    listed = {
        next(iter(entry)) if isinstance(entry, dict) else entry
        for entries in project["plugins"]["llmstxt"]["sections"].values()
        for entry in entries
    }
    assert nav - listed == set(), "add these to [project.plugins.llmstxt.sections]"
    assert listed - nav == set(), "llms.txt lists pages that are not in nav"
