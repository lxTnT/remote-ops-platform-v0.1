#!/usr/bin/env python3
"""Source checkout entry for the same implementation installed with releases."""

import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from runtime_release.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
