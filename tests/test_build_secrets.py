"""The build secret checker finds a fake secret in every form we expect, and fails on empty targets."""

import base64
import importlib.util
import io
import zipfile
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "app" / "scripts" / "check_build_secrets.py"
spec = importlib.util.spec_from_file_location("check_build_secrets", SCRIPT)
checker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checker)

FAKE = "FAKE-SECRET-0123456789abcdef"


def scan(path, raw_only=False):
    s = checker.Scanner({"fake": FAKE}, seven_zip=None, raw_only=raw_only)
    s.scan_path(path)
    return s


@pytest.mark.parametrize(
    "content",
    [
        FAKE.encode(),
        b"prefix " + FAKE.encode("utf-16-le") + b" suffix",
        base64.b64encode(b"x" + FAKE.encode()),
        base64.b64encode(b"xy" + FAKE.encode()),
    ],
    ids=["utf8", "utf16", "base64-offset1", "base64-offset2"],
)
def test_finds_secret_encodings(tmp_path, content):
    (tmp_path / "f.bin").write_bytes(content)
    assert scan(tmp_path).hits


def test_finds_secret_inside_compressed_zip_but_plain_search_does_not(tmp_path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("inner/config.js", ("padding " * 50) + FAKE)
    (tmp_path / "bundle.zip").write_bytes(buf.getvalue())
    assert any("bundle.zip!inner/config.js" in h for h in scan(tmp_path).hits)
    assert not scan(tmp_path, raw_only=True).hits


def test_flags_env_files_but_not_env_example(tmp_path):
    (tmp_path / ".env.example").write_text("GEMINI_API_KEY=\n")
    assert not scan(tmp_path).hits
    (tmp_path / ".env").write_text("X=1\n")
    assert any(".env file found" in h for h in scan(tmp_path).hits)


def test_clean_folder_is_not_found(tmp_path):
    (tmp_path / "app.js").write_text("console.log('hello')")
    s = scan(tmp_path)
    assert not s.hits and s.files_scanned == 1


def test_missing_or_empty_target_fails(tmp_path, capsys):
    empty = tmp_path / "empty"
    empty.mkdir()
    code = checker.main(["--pre", str(empty), "--unpacked", str(tmp_path / "missing"), "--installer"])
    out = capsys.readouterr().out
    assert code == 1
    assert "NOTHING SEARCHED" in out and "MISSING" in out
    assert "RESULT: found" in out


def test_output_never_contains_the_secret(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(checker, "REPO", tmp_path)  # no real .env
    monkeypatch.setenv("TRACETALE_FAKE_SECRET", FAKE)
    (tmp_path / "leak.txt").write_text(FAKE)
    checker.main(["--pre", str(tmp_path), "--unpacked", str(tmp_path), "--installer"])
    assert FAKE not in capsys.readouterr().out
