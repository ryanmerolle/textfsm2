"""Rewrite relative image and file URLs in README.md for PyPI builds.

PyPI renders README.md outside the GitHub repository, so relative paths such as
`docs/assets/benchmark-ntc-light.svg` or `CONTRIBUTING.md` break unless turned
into absolute GitHub URLs. The release workflow runs this right before building
wheels and the sdist, pinned to the release tag (or `main` on dry runs).
"""

import argparse
import re
import sys
from pathlib import Path

DEFAULT_REPO = "ryanmerolle/textfsm2"

# HTML image attributes: src="docs/assets/..." or srcset="docs/assets/..."
_HTML_ASSET_RE = re.compile(
    r'(?P<attr>\b(?:src|srcset)=")(?!(?:https?://|data:|/))(?P<path>[^"]+)"'
)
# Markdown links: [label](relative/path) (skip images, anchors, and full URLs)
_MD_LINK_RE = re.compile(
    r"(?<!\!)(?P<prefix>\[[^\]]+\]\()(?!(?:https?://|mailto:|#|/))(?P<path>[^)\s]+)\)"
)


def rewrite_readme(text: str, *, repo: str, ref: str) -> str:
    """Replace relative HTML asset paths and Markdown file links with GitHub URLs."""
    raw_base = f"https://raw.githubusercontent.com/{repo}/{ref}/"
    blob_base = f"https://github.com/{repo}/blob/{ref}/"

    def _replace_asset(match: re.Match[str]) -> str:
        attr = match.group("attr")
        path = match.group("path").removeprefix("./")
        return f'{attr}{raw_base}{path}"'

    def _replace_link(match: re.Match[str]) -> str:
        prefix = match.group("prefix")
        path = match.group("path").removeprefix("./")
        return f"{prefix}{blob_base}{path})"

    updated = _HTML_ASSET_RE.sub(_replace_asset, text)
    return _MD_LINK_RE.sub(_replace_link, updated)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("readme", type=Path, default=Path("README.md"), nargs="?")
    ap.add_argument("--repo", default=DEFAULT_REPO, help="GitHub owner/repo")
    ap.add_argument("--ref", default="main", help="Git ref (tag or branch)")
    args = ap.parse_args(argv)

    original = args.readme.read_text(encoding="utf-8")
    updated = rewrite_readme(original, repo=args.repo, ref=args.ref)
    if updated != original:
        args.readme.write_text(updated, encoding="utf-8")
        print(f"rewrote relative URLs in {args.readme} -> {args.repo}@{args.ref}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
