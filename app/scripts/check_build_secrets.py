"""Check that the Gemini key (and any .env file) is not inside the build.

Searches, in order:
  1. files before packaging:  app/out and build/engine-dist
  2. the unpacked app:        app/release/win-unpacked
  3. the installer, extracted: app/release/TraceTale-Setup-*.exe (via 7-Zip)
Inside each, it also opens zip files, PyInstaller archives (the compressed PYZ
of Python modules) and nested 7z files, because a key inside a compressed
archive would not show up in a plain byte search.

It looks for the key as UTF-8, UTF-16 and base64. It prints only "found" or
"not found" and the file where it was found, never the key itself.

    .venv\\Scripts\\python "app\\scripts\\check_build_secrets.py"

TRACETALE_FAKE_SECRET (optional) adds an extra value to search for; used to
prove the check works. Exit code 1 if anything is found.
"""

from __future__ import annotations

import argparse
import base64
import glob
import io
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

from dotenv import dotenv_values

REPO = Path(__file__).resolve().parents[2]
APP = REPO / "app"
MIN_SECRET_LEN = 8


def secret_variants(secret: str) -> list[bytes]:
    raw = secret.encode("utf-8")
    variants = [raw, secret.encode("utf-16-le")]
    # base64 output depends on where the value starts within a 3-byte group,
    # so search for the stable middle part of all three alignments.
    for i in range(3):
        part = raw[i:]
        encoded = base64.b64encode(part)[: (len(part) // 3) * 4]
        if len(encoded) >= MIN_SECRET_LEN:
            variants.append(encoded)
    return variants


class Scanner:
    def __init__(self, secrets: dict[str, str], seven_zip: str | None, raw_only: bool = False) -> None:
        self.needles = {label: secret_variants(value) for label, value in secrets.items()}
        self.seven_zip = seven_zip
        self.raw_only = raw_only
        self.hits: list[str] = []
        self.files_scanned = 0

    def _check_bytes(self, data: bytes, where: str) -> None:
        for label, variants in self.needles.items():
            if any(v in data for v in variants):
                self.hits.append(f"{label} found in {where}")

    def _check_name(self, name: str, where: str) -> None:
        base = name.replace("\\", "/").rsplit("/", 1)[-1]
        if base == ".env" or (base.startswith(".env.") and base != ".env.example"):
            self.hits.append(f".env file found: {where}")

    def scan_bytes(self, data: bytes, where: str, depth: int = 0) -> None:
        self.files_scanned += 1
        self._check_bytes(data, where)
        if self.raw_only or depth > 4:
            return
        if data[:4] == b"PK\x03\x04" or (len(data) > 22 and b"PK\x05\x06" in data[-65_536:]):
            self._scan_zip(data, where, depth)

    def _scan_zip(self, data: bytes, where: str, depth: int) -> None:
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                for name in zf.namelist():
                    self._check_name(name, f"{where}!{name}")
                    self.scan_bytes(zf.read(name), f"{where}!{name}", depth + 1)
        except (zipfile.BadZipFile, NotImplementedError, OSError):
            pass  # not really a zip (many exes contain "PK" bytes)

    def _scan_pyinstaller(self, path: Path, where: str) -> None:
        from PyInstaller.archive.readers import CArchiveReader, ZlibArchiveReader

        try:
            pkg = CArchiveReader(str(path))
        except Exception:  # most exes are not PyInstaller archives (ArchiveReadError, NotAnArchiveError)
            if path.name == "tracetale-engine.exe":
                self.hits.append(f"could not open the engine archive {where}; treat as unchecked")
            return
        for name, entry in pkg.toc.items():
            typecode = entry[-1]
            data = pkg.extract(name)  # decompressed
            self._check_name(name, f"{where}!{name}")
            self.scan_bytes(data, f"{where}!{name}", 1)
            if typecode == "z":  # PYZ: zlib-compressed Python modules
                pyz = pkg.open_embedded_archive(name)
                assert isinstance(pyz, ZlibArchiveReader)
                for mod in pyz.toc:
                    blob = pyz.extract(mod, raw=True)
                    if blob:
                        self.scan_bytes(blob, f"{where}!{name}!{mod}", 2)

    def _scan_7z(self, path: Path, where: str) -> None:
        if not self.seven_zip:
            self.hits.append(f"cannot open {where}: 7-Zip not found (treat as unchecked)")
            return
        with tempfile.TemporaryDirectory(prefix="tt-secret-scan-") as tmp:
            r = subprocess.run(
                [self.seven_zip, "x", "-y", f"-o{tmp}", str(path)],
                capture_output=True, text=True,
            )
            if r.returncode not in (0, 1):  # 1 = warnings (NSIS headers), still extracted
                self.hits.append(f"7-Zip could not extract {where} (exit {r.returncode}); treat as unchecked")
                return
            self.scan_dir(Path(tmp), f"{where}!")

    def scan_file(self, path: Path, where: str) -> None:
        self._check_name(path.name, where)
        self.scan_bytes(path.read_bytes(), where)
        if self.raw_only:
            return
        suffix = path.suffix.lower()
        if suffix in (".exe", ".pkg"):
            self._scan_pyinstaller(path, where)
        if suffix == ".7z":
            self._scan_7z(path, where)
        # .asar stores files uncompressed, so the byte search above covers it.

    def scan_dir(self, root: Path, prefix: str = "") -> None:
        for dirpath, dirnames, filenames in os.walk(root):
            for d in dirnames:
                self._check_name(d, f"{prefix}{Path(dirpath, d).relative_to(root)}")
            for f in filenames:
                p = Path(dirpath, f)
                self.scan_file(p, f"{prefix}{p.relative_to(root).as_posix()}")

    def scan_installer(self, path: Path) -> None:
        self.scan_bytes(path.read_bytes(), path.name)
        if not self.raw_only:
            self._scan_7z(path, path.name)

    def scan_path(self, path: Path) -> None:
        if path.is_file():
            self.scan_file(path, path.name)
        else:
            self.scan_dir(path, f"{path.name}/")


def find_7zip() -> str | None:
    for candidate in [
        shutil.which("7z"),
        r"C:\Program Files\7-Zip\7z.exe",
        *glob.glob(os.path.expandvars(r"%LOCALAPPDATA%\electron-builder\Cache\7zip*\*\bin\7za.exe")),
        *glob.glob(str(APP / "node_modules" / "7zip-bin" / "win" / "x64" / "7za.exe")),
    ]:
        if candidate and Path(candidate).exists():
            return candidate
    return None


def load_secrets() -> dict[str, str]:
    secrets = {}
    env = REPO / ".env"
    key = (dotenv_values(env).get("GEMINI_API_KEY") or "").strip() if env.exists() else ""
    if len(key) >= MIN_SECRET_LEN:
        secrets["GEMINI_API_KEY"] = key
    fake = os.environ.get("TRACETALE_FAKE_SECRET", "")
    if len(fake) >= MIN_SECRET_LEN:
        secrets["fake test secret"] = fake
    return secrets


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--pre", nargs="*", default=[str(APP / "out"), str(REPO / "build" / "engine-dist")])
    parser.add_argument("--unpacked", nargs="*", default=[str(APP / "release" / "win-unpacked")])
    parser.add_argument("--installer", nargs="*", default=sorted(glob.glob(str(APP / "release" / "TraceTale-Setup-*.exe"))))
    parser.add_argument("--raw-only", action="store_true", help="plain byte search only (to show why extraction matters)")
    args = parser.parse_args(argv)

    secrets = load_secrets()
    if not secrets:
        print("No GEMINI_API_KEY in .env, so only checking for .env files in the build.")
    scanner = Scanner(secrets, None if args.raw_only else find_7zip(), raw_only=args.raw_only)

    groups = [
        ("files before packaging", [Path(p) for p in args.pre], "dir"),
        ("unpacked app", [Path(p) for p in args.unpacked], "dir"),
        ("installer (extracted)", [Path(p) for p in args.installer], "installer"),
    ]
    overall_found = False
    for title, paths, kind in groups:
        missing = [p for p in paths if not p.exists()]
        if not paths or missing:
            print(f"{title:<24} MISSING: {', '.join(str(m) for m in missing) or 'nothing to check'}")
            overall_found = True  # an unchecked target is a failure, never a silent pass
            continue
        before, scanned_before = len(scanner.hits), scanner.files_scanned
        for p in paths:
            scanner.scan_installer(p) if kind == "installer" else scanner.scan_path(p)
        new = scanner.hits[before:]
        if scanner.files_scanned == scanned_before:
            print(f"{title:<24} NOTHING SEARCHED (empty target), treated as a failure")
            overall_found = True
            continue
        print(f"{title:<24} {'FOUND' if new else 'not found'}")
        for hit in new[:10]:
            print(f"    {hit}")
        overall_found |= bool(new)

    print(f"({scanner.files_scanned:,} files and archive entries searched)")
    print("RESULT: found" if overall_found else "RESULT: not found")
    return 1 if overall_found else 0


if __name__ == "__main__":
    sys.exit(main())
