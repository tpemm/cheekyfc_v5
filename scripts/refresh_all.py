#!/usr/bin/env python3
"""One-command entry point for the existing commissioner refresh pipeline."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.weekly_commissioner_refresh import smart_main

if __name__ == '__main__':
    raise SystemExit(smart_main())
