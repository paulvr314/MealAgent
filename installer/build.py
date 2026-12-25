"""
build.py — Make dist/MealAgent-Setup.exe, the installer to give to friends.

Run: python installer/build.py
Needs requirements-build.txt and Inno Setup 6
(winget install JRSoftware.InnoSetup --scope user).

Only the files in DATA, plus the Python code app.py imports, go in. The result
is searched for personal files and the API key before the installer is made.
"""

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import paths  # noqa: E402

DATA = [
    "meal_planner_prompt.md",
    "starter/profile.json", "starter/pantry.json",
    "ui/index.html", "ui/app.js", "ui/style.css",
    "extension/manifest.json", "extension/background.js",
    "extension/bridge.js", "extension/store.js",
]
PERSONAL = {
    ".env", "profile.json", "pantry.json", "feedback.json", "product_map.json",
    "meal_plan.json", "shopping_list.json", "pantry_snapshot.json", "order.json",
    "order_debug.json",
}


def build_app() -> Path:
    command = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--windowed",
               "--name", "MealAgent", "--icon", str(ROOT / "installer/icon.ico"),
               "--distpath", str(ROOT / "dist"), "--workpath", str(ROOT / "build"),
               "--specpath", str(ROOT / "build"), "--log-level", "WARN"]
    for name in DATA:
        command += ["--add-data", f"{ROOT / name}{os.pathsep}{Path(name).parent}"]
    for name in ("pytest", "_pytest", "pip", "setuptools", "tkinter", "IPython", "numpy"):
        command += ["--exclude-module", name]
    # PyInstaller takes DLLs from PATH, so another program's copies could get in.
    windows = Path(os.environ["SystemRoot"])
    clean = os.environ | {"PATH": f"{windows / 'System32'}{os.pathsep}{windows}"}
    subprocess.run([*command, str(ROOT / "app.py")], check=True, env=clean)
    return ROOT / "dist" / "MealAgent"


def check_nothing_personal(folder: Path) -> None:
    env = ROOT / ".env"
    secrets = [line.split("=", 1)[1].strip().strip("'\"").encode()
               for line in (env.read_text(encoding="utf-8").splitlines() if env.exists() else [])
               if "=" in line]
    for file in folder.rglob("*"):
        if not file.is_file():
            continue
        if ((file.name in PERSONAL or file.name.endswith(".backup.json"))
                and file.parent.name != "starter"):
            sys.exit(f"[error] Personal file in the build: {file}")
        content = file.read_bytes()
        if any(len(s) > 8 and s in content for s in secrets):
            sys.exit(f"[error] A value from .env is in the build: {file}")


def find_inno() -> Path:
    for base in ("LOCALAPPDATA", "ProgramFiles(x86)", "ProgramFiles"):
        folder = Path(os.environ.get(base, ""))
        if base == "LOCALAPPDATA":
            folder /= "Programs"
        if (compiler := folder / "Inno Setup 6" / "ISCC.exe").exists():
            return compiler
    sys.exit("[error] Inno Setup 6 not found. "
             "Run: winget install JRSoftware.InnoSetup --scope user")


def main() -> None:
    inno = find_inno()
    folder = build_app()
    check_nothing_personal(folder)
    subprocess.run([str(inno), "/Q", f"/DVersion={paths.VERSION}",
                    str(ROOT / "installer/MealAgent.iss")], check=True)
    print(f"Built {ROOT / 'dist' / 'MealAgent-Setup.exe'}")


if __name__ == "__main__":
    main()
