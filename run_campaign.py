#!/usr/bin/env python3
"""Run a fixed simulation workload serially, in batches, or with dynamic refill."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "scripts"))
from campaign import main

if __name__ == "__main__":
    raise SystemExit(main())
