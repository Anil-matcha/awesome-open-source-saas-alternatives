#!/usr/bin/env python3
"""Fill a Homebrew cask's `version` and `sha256` for a release. Stdlib only.

    python3 scripts/ci/fill_cask.py <cask.rb> <version> <sha256> <out.rb>

Fails when the cask does not have exactly one `version "..."` and one
`sha256 "..."` line, or the values do not look like a version and a SHA-256,
so a cask is never published half filled.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path


def fill(text: str, version: str, sha256: str) -> str:
    if not re.fullmatch(r"\d+\.\d+\.\d+(?:[-.][0-9A-Za-z.]+)?", version):
        raise SystemExit(f"not a release version: {version!r}")
    if not re.fullmatch(r"[0-9a-f]{64}", sha256):
        raise SystemExit(f"not a SHA-256: {sha256!r}")
    for key, value in (("version", version), ("sha256", sha256)):
        text, n = re.subn(rf'^(\s*){key} "[^"]*"', rf'\g<1>{key} "{value}"', text, flags=re.M)
        if n != 1:
            raise SystemExit(f"expected one {key} line in the cask, found {n}")
    return text


def main(argv: list[str]) -> int:
    if len(argv) != 4:
        raise SystemExit(__doc__)
    src, version, sha256, out = argv
    Path(out).write_text(fill(Path(src).read_text(), version, sha256))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
