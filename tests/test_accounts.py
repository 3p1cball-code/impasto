"""Multi-account mode behind a gateway: separation, limits, metering, retention, deletion."""
import os
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from impasto import accounts, server

KEY = "k" * 32
SAMPLE = Path(__file__).resolve().parents[1] / "Brille_RIG_MKV_2026_Master_plate_2.gcode.3mf"
GCODE = b";TEST\nG28\nG1 X10 Y10 Z0.2 E1 F1200\nG1 X20 Y10 E2\n"


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(accounts, "DATA", tmp_path)
    monkeypatch.setattr(accounts, "GATE_KEY", KEY)
    monkeypatch.setattr(accounts, "MULTI", True)
    monkeypatch.setattr(accounts, "PRINTER", False)
    monkeypatch.setattr(accounts, "LIMITS", {"upload_mb": 0.001, "files": 2, "storage_mb": 400})
    monkeypatch.setattr(accounts, "CREATOR_LIMITS", {"upload_mb": 1, "files": 5, "storage_mb": 400})
    with TestClient(server.app) as c:
        yield c


def h(uid, op=False, tier=""):
    out = {"X-Impasto-Gate": KEY, "X-Impasto-User": str(uid)}
    if op:
        out["X-Impasto-Operator"] = "1"
    if tier:
        out["X-Impasto-Tier"] = tier
    return out


def up(c, uid, data=GCODE, name="a.gcode", **kw):
    return c.post("/api/upload", headers=h(uid, **kw), files={"file": (name, data)})


def test_gateway_required(client):
    assert client.get("/api/files").status_code == 403
    assert client.get("/api/files", headers={**h(5), "X-Impasto-Gate": "wrong"}).status_code == 403
    v = client.get("/api/version", headers=h(5)).json()
    assert v["accounts"] and v["printer"] is False and v["retention_days"]


def test_accounts_are_separate(client):
    fid = up(client, 5).json()["id"]
    assert [f["id"] for f in client.get("/api/files", headers=h(5)).json()] == [fid]
    assert client.get("/api/files", headers=h(7)).json() == []
    assert client.get(f"/api/job/{fid}", headers=h(7)).status_code == 404
    client.delete(f"/api/files/{fid}", headers=h(7))
    assert client.get("/api/files", headers=h(5)).json()


def test_limits_and_creator(client):
    big = GCODE + b";" + b"x" * 4000 + b"\n"
    assert up(client, 5, big).status_code == 413
    assert up(client, 6, big, tier="creator").status_code == 200
    assert up(client, 1, big, op=True).status_code == 200
    for i in range(2):
        assert up(client, 8, GCODE + f";{i}\n".encode(), name=f"{i}.gcode").status_code == 200
    assert up(client, 8, GCODE + b";3\n").status_code == 409


def test_printer_paths_closed(client):
    assert client.get("/api/printer/status", headers=h(1, op=True)).status_code == 404


def test_metering_retention_and_deletion(client, tmp_path):
    fid = up(client, 5).json()["id"]
    client.get(f"/api/job/{fid}", headers=h(5))     # minimal G-code: loading fails, but is metered too
    assert client.get("/api/_ops/stats", headers=h(1, op=True)).status_code == 403
    st = client.get("/api/_ops/stats", headers={"X-Impasto-Ops": KEY}).json()
    assert st["by_user"]["5"]["jobs"] >= 2 and st["by_kind"]["load"]["failed"] == 1
    old = time.time() - 30 * 86400
    for f in (tmp_path / "u" / "5" / fid).iterdir():
        os.utime(f, (old, old))
    assert client.post("/api/_ops/cleanup", headers={"X-Impasto-Ops": KEY}).json()["files"] == 1
    up(client, 5)
    r = client.delete("/api/_ops/user/5", headers={"X-Impasto-Ops": KEY}).json()
    assert r["files"] and r["usage_records"] >= 3
    assert "5" not in client.get("/api/_ops/stats", headers={"X-Impasto-Ops": KEY}).json()["by_user"]
