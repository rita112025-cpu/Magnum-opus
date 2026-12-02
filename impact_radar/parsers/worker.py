"""Subprocess entry point for isolated adapters.

Usage: python -m impact_radar.parsers.worker <adapter-name> <path>
Writes one JSON ParseResult to stdout. Never executes anything found inside
the document.
"""
from __future__ import annotations

import json
import sys


def main(argv: list[str]) -> int:
    from . import get_adapter

    name, path = argv[0], argv[1]
    adapter = get_adapter(name)
    result = adapter.parse(path)
    sys.stdout.write(json.dumps(result.as_dict(), ensure_ascii=False))
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
