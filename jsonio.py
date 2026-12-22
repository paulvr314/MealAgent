"""
jsonio.py — Shared JSON file helper for MealAgent.

Every state file is written through write_json, so a crash mid-write leaves
the previous version intact instead of a truncated file.
"""

import json
import time
from pathlib import Path


def write_json(path: Path, data) -> None:
    """Write `data` to `path` as indented UTF-8 JSON, atomically."""
    path = Path(path)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.write("\n")
    # Windows refuses to replace a file while anything has it open, so a reader
    # at the wrong moment would lose the write (and possibly a paid-for plan).
    for attempt in range(20):
        try:
            tmp.replace(path)
            return
        except PermissionError:
            if attempt == 19:
                raise
            time.sleep(0.05)
