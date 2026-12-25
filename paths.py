"""
paths.py — Where MealAgent's own files and the user's data live.

Run from source, both are the project folder. The installed app keeps them
apart: Windows replaces the program folder on every update, so the user's
answers, history and API key go in %LOCALAPPDATA%\\MealAgent instead.
Set MEALAGENT_DATA to use some other data folder, e.g. to try the first run.
"""

import os
import sys
from pathlib import Path

VERSION = "1.0"

FROZEN = bool(getattr(sys, "frozen", False))
CODE_DIR = Path(sys._MEIPASS) if FROZEN else Path(__file__).parent


def _data_dir() -> Path:
    if chosen := os.environ.get("MEALAGENT_DATA"):
        return Path(chosen)
    if FROZEN:
        return Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "MealAgent"
    return CODE_DIR


DATA_DIR = _data_dir()
DATA_DIR.mkdir(parents=True, exist_ok=True)
ENV_FILE = DATA_DIR / ".env"
