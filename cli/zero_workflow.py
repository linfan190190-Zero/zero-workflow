#!/usr/bin/env python3
"""Thin CLI entrypoint for Zero Workflow (works from both source repo and bundled skill/plugin)."""

from __future__ import annotations

import sys
from pathlib import Path

if "panel-check" in sys.argv[1:]:
    sys.dont_write_bytecode = True

HERE = Path(__file__).resolve().parent
for candidate in (HERE / "src", HERE.parent / "src"):
    if (candidate / "zero_workflow" / "__init__.py").is_file():
        if str(candidate) not in sys.path:
            sys.path.insert(0, str(candidate))
        break

from zero_workflow.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
