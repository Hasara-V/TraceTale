"""The PyInstaller engine (what the installer ships) can load every supported file type.

Catches modules left out of the bundle. Skipped until app/scripts/build_engine.py has run.
"""

import os
import secrets
import sqlite3
import subprocess
import time
from pathlib import Path

import httpx
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

REPO = Path(__file__).resolve().parent.parent
EXE = REPO / "build" / "engine-dist" / "tracetale-engine" / "tracetale-engine.exe"
pytestmark = pytest.mark.skipif(not EXE.exists(), reason="bundled engine not built")


@pytest.fixture
def files(tmp_path):
    import xlsxwriter

    csv = tmp_path / "codes file.csv"
    csv.write_bytes(b"zip,city\n01037,Sao Paulo\n")
    xlsx = tmp_path / "book.xlsx"
    wb = xlsxwriter.Workbook(str(xlsx))
    sh = wb.add_worksheet("S")
    sh.write_row(0, 0, ["zip"])
    sh.write_string(1, 0, "01037")
    wb.close()
    parquet = tmp_path / "t.parquet"
    pq.write_table(pa.table({"zip": ["01037"]}), parquet)
    db = tmp_path / "d.sqlite"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE t (zip TEXT)")
    con.execute("INSERT INTO t VALUES ('01037')")
    con.commit()
    con.close()
    return [csv, xlsx, parquet, db]


def test_bundled_engine_loads_every_file_type(tmp_path, files):
    env = {**os.environ, "LOCALAPPDATA": str(tmp_path / "appdata")}
    proc = subprocess.Popen(
        [str(EXE), "--parent-pid", str(os.getpid())],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
    )
    token = secrets.token_urlsafe(32)
    proc.stdin.write(token + "\n")
    proc.stdin.flush()
    try:
        port = int(proc.stdout.readline().split()[1])
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", headers={"Authorization": f"Bearer {token}"}) as c:
            job = c.post("/workspace/files", json={"paths": [str(f) for f in files]}).json()["job"]
            while job["state"] == "running":
                time.sleep(0.1)
                job = c.get(f"/jobs/{job['id']}").json()
            assert job["state"] == "done", job
            assert job["result"]["errors"] == []
            tables = job["result"]["tables"]
            assert len(tables) == 4
            for t in tables:
                assert c.get(f"/tables/{t['id']}/preview").json()["rows"][0][0] == "01037", t["display_name"]
                prof = c.post(f"/tables/{t['id']}/profile").json()["job"]
                while prof["state"] == "running":
                    time.sleep(0.1)
                    prof = c.get(f"/jobs/{prof['id']}").json()
                assert prof["state"] == "done", prof
    finally:
        proc.stdin.close()
        proc.wait(15)
