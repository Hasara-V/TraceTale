"""Bundle the Python engine with PyInstaller into build/engine-dist/tracetale-engine/.

Only modules the engine imports are bundled. No data files are added, so .env
can never be included. Run with the project venv:

    .venv\Scripts\python "app\scripts\build_engine.py"
"""

import shutil
import sys
from pathlib import Path

import PyInstaller.__main__

REPO = Path(__file__).resolve().parents[2]
BUILD = REPO / "build"


def main() -> int:
    dist = BUILD / "engine-dist"
    shutil.rmtree(dist / "tracetale-engine", ignore_errors=True)
    PyInstaller.__main__.run([
        str(REPO / "app" / "scripts" / "engine_entry.py"),
        "--name", "tracetale-engine",
        "--onedir",
        "--console",  # needs real stdin/stdout; Electron starts it with the window hidden
        "--noconfirm",
        "--clean",
        "--distpath", str(dist),
        "--workpath", str(BUILD / "pyinstaller"),
        "--specpath", str(BUILD / "pyinstaller"),
        "--paths", str(REPO),
        "--exclude-module", "tkinter",
        "--exclude-module", "pytest",
        # sqlglot loads its SQL dialects by name at run time, which PyInstaller cannot see.
        "--collect-submodules", "sqlglot.dialects",
        # Polars (156 MB) is only referenced by fastexcel's optional to_polars(); the engine
        # reads Excel straight to Arrow. Add it back when a stage really uses Polars.
        "--exclude-module", "polars",
        "--exclude-module", "_polars_runtime_32",
    ])
    exe = dist / "tracetale-engine" / "tracetale-engine.exe"
    if not exe.exists():
        print(f"ERROR: {exe} was not created")
        return 1
    print(f"engine built: {exe}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
