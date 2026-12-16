import json
import os
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from server import core
from server.app import create_app
from server.push import Push, Watcher


@pytest.fixture
def env(tmp_path):
    root = tmp_path / "cloude"
    cfgp = tmp_path / "tool" / "config.json"
    cfgp.parent.mkdir()
    cfgp.write_text(json.dumps({"root": str(root), "port": 8770}), encoding="utf-8")
    cfg = core.load_config(cfgp)
    client = TestClient(create_app(cfg), base_url="https://testserver")
    return cfg, client


def authed(cfg, client):
    client.headers["x-pult-key"] = cfg.key
    return client


def test_config_creates_key_and_folders(env):
    cfg, _ = env
    assert len(cfg.key) >= 24
    assert cfg.sources.is_dir() and cfg.ready.is_dir()
    again = core.load_config(cfg.path)
    assert again.key == cfg.key


@pytest.mark.parametrize("raw,ok", [
    ("IMG_2511.MOV", "IMG_2511.mov"),
    ("../../Windows/evil.exe", "evil.exe"),
    ("..\\..\\x.mp4", "x.mp4"),
    ("сейф Береке #1?.mov", "сейф Береке 1.mov"),
    ("CON.mp4", "file.mp4"),
    ("", "file"),
])
def test_safe_name(raw, ok):
    assert core.safe_name(raw) == ok


def test_auth_required(env):
    cfg, client = env
    assert client.get("/api/me").status_code == 401
    assert client.get("/api/me", headers={"x-pult-key": "wrong"}).status_code == 401
    r = client.get(f"/pair?key={cfg.key}", follow_redirects=False)
    assert r.status_code == 303 and "pult_key" in r.headers["set-cookie"]
    assert client.get("/api/me").status_code == 200  # cookie kept


def test_static_app_shell_is_public(env):
    _, client = env
    r = client.get("/")
    assert r.status_code == 200 and "Пульт" in r.text


def test_upload_resume_and_finish(env):
    cfg, client = env
    c = authed(cfg, client)
    data = os.urandom(3 * 1024 * 1024 + 123)
    r = c.post("/api/upload/init", json={"name": "IMG_1.MOV", "size": len(data), "label": "сейф"}).json()
    uid = r["id"]
    assert r["offset"] == 0
    assert c.put(f"/api/upload/{uid}?offset=0", content=data[:1_000_000]).json()["offset"] == 1_000_000
    # wrong offset → server tells the right one, nothing written
    assert c.put(f"/api/upload/{uid}?offset=5", content=b"zzz").json()["offset"] == 1_000_000
    # "reconnect": init again gives the same id and the current offset
    r2 = c.post("/api/upload/init", json={"name": "IMG_1.MOV", "size": len(data), "label": "сейф"}).json()
    assert r2["id"] == uid and r2["offset"] == 1_000_000
    assert c.post(f"/api/upload/{uid}/finish").status_code == 409  # incomplete
    c.put(f"/api/upload/{uid}?offset=1000000", content=data[1_000_000:])
    fin = c.post(f"/api/upload/{uid}/finish").json()
    p = Path(fin["path"])
    assert p.read_bytes() == data
    assert p.parent.parent == cfg.sources and p.parent.name.endswith(" сейф") and p.name == "IMG_1.mov"


def test_no_overwrite(env):
    cfg, client = env
    c = authed(cfg, client)
    names = []
    for _ in range(2):
        r = c.post("/api/upload/init", json={"name": "a.mp4", "size": 3, "label": ""}).json()
        c.put(f"/api/upload/{r['id']}?offset=0", content=b"abc")
        names.append(c.post(f"/api/upload/{r['id']}/finish").json()["name"])
    assert names == ["a.mp4", "a (2).mp4"]


def test_upload_limits(env):
    cfg, client = env
    c = authed(cfg, client)
    assert c.post("/api/upload/init", json={"name": "a.mp4", "size": 0}).status_code == 400
    assert c.put("/api/upload/../../x?offset=0", content=b"a").status_code in (404, 405)
    r = c.post("/api/upload/init", json={"name": "b.mp4", "size": 2}).json()
    assert c.put(f"/api/upload/{r['id']}?offset=0", content=b"abc").status_code == 400  # past end


def test_jobs_and_ready(env):
    cfg, client = env
    c = authed(cfg, client)
    j = cfg.jobs / "20261216090305_38id"
    j.mkdir(parents=True)
    (j / "status.json").write_text(json.dumps({"state": "error", "step": "blender",
                                               "error": "Traceback\nValueError: bad"}), encoding="utf-8")
    jobs = c.get("/api/jobs").json()
    assert jobs[0]["state"] == "error" and jobs[0]["error"] == "ValueError: bad" and jobs[0]["step"] == "blender"
    (cfg.ready / "Ролик.mp4").write_bytes(b"0123456789")
    (cfg.ready / "secret.txt").write_text("x")
    ready = c.get("/api/ready").json()
    assert [f["name"] for f in ready] == ["Ролик.mp4"]
    r = c.get("/api/ready/Ролик.mp4", headers={"range": "bytes=2-5"})
    assert r.status_code == 206 and r.content == b"2345"
    assert c.get("/api/ready/secret.txt").status_code == 404
    assert c.get("/api/ready/..%2Fconfig.json").status_code == 404


def test_watcher_events(env):
    cfg, _ = env
    w = Watcher(cfg, Push(cfg))
    j = cfg.jobs / "20261216000000_ab12"
    j.mkdir(parents=True)
    (j / "status.json").write_text(json.dumps({"state": "running", "step": "render"}))
    assert w.tick() == []  # baseline, no spam on start
    (j / "status.json").write_text(json.dumps({"state": "done", "step": "render"}))
    (cfg.ready / "final.mp4").write_bytes(b"x")
    ev = w.tick()
    assert ("Новый ролик готов", "final.mp4") in ev and any(t == "Готово на ноутбуке" for t, _ in ev)
    assert w.tick() == []


def test_push_key_and_subscribe(env):
    cfg, client = env
    c = authed(cfg, client)
    key = c.get("/api/push/key").json()["key"]
    assert len(key) > 80
    assert c.post("/api/push/subscribe", json={"endpoint": "http://evil"}).status_code == 400
    assert c.post("/api/push/subscribe", json={"endpoint": "https://web.push.apple.com/x", "keys": {"p256dh": "a", "auth": "b"}}).json()["ok"]
