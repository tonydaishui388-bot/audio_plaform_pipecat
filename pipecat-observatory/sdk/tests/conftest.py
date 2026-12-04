"""Make the in-repo Pipecat checkout importable and keep test logs quiet."""

from __future__ import annotations

import sys
from pathlib import Path

SDK_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[3]
VENDOR_SRC = REPO_ROOT / "vendor" / "pipecat" / "src"

for path in (SDK_ROOT, VENDOR_SRC):
    entry = str(path)
    if entry not in sys.path:
        sys.path.insert(0, entry)

try:
    from loguru import logger

    logger.remove()
    logger.disable("pipecat")
except Exception:
    pass
