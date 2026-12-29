"""Prove check_build_secrets.py really finds a leaked secret, including inside compressed archives.

Builds a throwaway copy of the app in build/fake-secret-test/ with a harmless,
randomly generated fake secret placed:
  - in a plain file inside app/out (ends up in app.asar, then LZMA-compressed in the installer)
  - as a constant in a Python module of a tiny PyInstaller exe (zlib-compressed in the PYZ)
Then runs the checker (expects "found" everywhere), runs a plain byte search
(to show compressed copies are missed without extraction), and removes everything.

    .venv\\Scripts\\python "app\\scripts\\prove_secret_check.py"
"""

from __future__ import annotations

import os
import secrets
import shutil
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
APP = REPO / "app"
WORK = REPO / "build" / "fake-secret-test"
CHECK = APP / "scripts" / "check_build_secrets.py"
FAKE_NOTE = APP / "out" / "renderer" / "fake-secret-note.txt"


def run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    print(f"$ {' '.join(Path(c).name if i == 0 else c for i, c in enumerate(cmd))}")
    return subprocess.run(cmd, **kw)


def main() -> int:
    fake = "FAKE-SECRET-" + secrets.token_hex(16)
    env = {**os.environ, "TRACETALE_FAKE_SECRET": fake}
    shutil.rmtree(WORK, ignore_errors=True)
    WORK.mkdir(parents=True)
    ok = True
    try:
        # 1. Fake secret in the pre-package app files.
        FAKE_NOTE.write_text(f"leaked: {fake}\n", encoding="utf-8")

        # 2. Tiny PyInstaller exe whose module holds the fake secret.
        src = WORK / "src"
        src.mkdir()
        (src / "leaky_module.py").write_text(f'SECRET = "{fake}"\n', encoding="utf-8")
        (src / "entry.py").write_text("import leaky_module\nprint(len(leaky_module.SECRET))\n", encoding="utf-8")
        r = run(
            [sys.executable, "-m", "PyInstaller", str(src / "entry.py"), "--name", "tracetale-engine",
             "--onedir", "--noconfirm", "--log-level", "WARN", "--paths", str(src),
             "--distpath", str(WORK / "pyi-dist"), "--workpath", str(WORK / "pyi-work"),
             "--specpath", str(WORK / "pyi-work")],
            cwd=WORK,
        )
        if r.returncode:
            print("PyInstaller build failed")
            return 1
        pyi = WORK / "pyi-dist" / "tracetale-engine"

        # 3. Real installer from those files (separate output folder and config).
        config = WORK / "electron-builder-fake.yml"
        config.write_text(
            "appId: io.github.hasara-v.tracetale.fakesecrettest\n"
            "productName: TraceTale\n"
            f"directories:\n  output: {(WORK / 'release').as_posix()}\n"
            "files:\n  - out/**/*\n  - package.json\n"
            f"extraResources:\n  - from: {pyi.as_posix()}\n    to: engine\n"
            "win:\n  target:\n    - target: nsis\n      arch: x64\n"
            "nsis:\n  oneClick: true\n  artifactName: TraceTale-Setup-fake.exe\n",
            encoding="utf-8",
        )
        npx = shutil.which("npx.cmd") or shutil.which("npx")
        r = run([npx, "electron-builder", "--win", "nsis", "--config", str(config)], cwd=APP,
                capture_output=True, text=True)
        if r.returncode:
            print(r.stdout[-3000:], r.stderr[-3000:])
            print("electron-builder failed")
            return 1
        installer = WORK / "release" / "TraceTale-Setup-fake.exe"
        unpacked = WORK / "release" / "win-unpacked"

        targets = ["--pre", str(APP / "out"), str(pyi), "--unpacked", str(unpacked), "--installer", str(installer)]

        print("\n=== Full check (should be FOUND in all three groups)")
        r = run([sys.executable, str(CHECK), *targets], env=env, capture_output=True, text=True)
        print(r.stdout.replace(fake, "<fake>"))
        if r.returncode != 1 or r.stdout.count("FOUND") != 3:
            print("PROOF FAILED: the checker did not find the fake secret in every group")
            ok = False
        if "!" not in r.stdout:
            print("PROOF FAILED: no hit came from inside an archive")
            ok = False

        print("=== Plain byte search of the compressed files only (installer + engine exe)")
        r = run([sys.executable, str(CHECK), "--raw-only", "--pre", str(pyi / "tracetale-engine.exe"),
                 "--unpacked", str(pyi / "tracetale-engine.exe"), "--installer", str(installer)],
                env=env, capture_output=True, text=True)
        print(r.stdout.replace(fake, "<fake>"))
        print("(A plain search misses these, which is why the checker extracts archives.)\n")
    finally:
        FAKE_NOTE.unlink(missing_ok=True)
        shutil.rmtree(WORK, ignore_errors=True)

    leftover = FAKE_NOTE.exists() or WORK.exists()
    print(f"cleanup: fake note removed={not FAKE_NOTE.exists()}, temp build removed={not WORK.exists()}")
    print("=== Real build, still searching for the fake secret (should be not found)")
    r = run([sys.executable, str(CHECK)], env=env, capture_output=True, text=True)
    print(r.stdout)
    if r.returncode != 0 or leftover:
        ok = False
    print("PROOF PASSED" if ok else "PROOF FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
