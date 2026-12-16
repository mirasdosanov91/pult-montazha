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


# ---------------------------------------------------------------- экран клиники
@pytest.fixture
def screen_env(tmp_path):
    cfgp = tmp_path / "screen" / "config.json"
    cfgp.parent.mkdir()
    cfgp.write_text(json.dumps({"role": "screen"}), encoding="utf-8")
    cfg = core.load_config(cfgp)
    return cfg, TestClient(create_app(cfg), base_url="https://testserver")


def test_screen_config_defaults(screen_env):
    cfg, _ = screen_env
    assert cfg.role == "screen" and cfg.port == 8780 and cfg.root == cfg.path.parent
    assert cfg.screen.is_dir() and not (cfg.root / "исходники").exists()


def test_screen_upload_playlist_order_remove(screen_env):
    cfg, client = screen_env
    c = authed(cfg, client)
    for name, data in (("Рилс сейф.mp4", b"v1"), ("акция.jpg", b"img"), ("Рилс 2.mp4", b"v2")):
        r = c.post("/api/upload/init", json={"name": name, "size": len(data)}).json()
        c.put(f"/api/upload/{r['id']}?offset=0", content=data)
        assert c.post(f"/api/upload/{r['id']}/finish").status_code == 200
    assert (cfg.screen / "Рилс сейф.mp4").exists()  # прямо в папку экрана, без папок по датам
    # плейлист публичный (для телевизора), без ключа
    anon = TestClient(create_app(cfg), base_url="http://tv")
    pl = anon.get("/screen/playlist").json()
    assert [i["name"] for i in pl["items"]] == ["Рилс сейф.mp4", "акция.jpg", "Рилс 2.mp4"]
    assert pl["items"][1]["type"] == "image" and pl["items"][1]["seconds"] == 12
    assert anon.get(pl["items"][0]["url"]).content == b"v1"
    assert anon.get("/screen").status_code == 200
    # управление — только с ключом
    assert anon.post("/api/screen/order", json={"names": []}).status_code == 401
    assert anon.delete("/api/screen/item/акция.jpg").status_code == 401
    c.post("/api/screen/order", json={"names": ["Рилс 2.mp4", "Рилс сейф.mp4", "акция.jpg", "чужое.mp4"]})
    assert [i["name"] for i in anon.get("/screen/playlist").json()["items"]] == ["Рилс 2.mp4", "Рилс сейф.mp4", "акция.jpg"]
    assert c.delete("/api/screen/item/акция.jpg").json()["ok"]
    assert not (cfg.screen / "акция.jpg").exists() and (cfg.screen / ".убрано" / "акция.jpg").exists()
    assert anon.get("/screen/media/..%2Fconfig.json").status_code == 404
    assert anon.get("/screen/media/порядок.json").status_code == 404


def test_screen_ticker(screen_env):
    cfg, client = screen_env
    c = authed(cfg, client)
    t = c.post("/api/screen/ticker", json={"text": "  Акция  «Вскрой сейф»\n до 31 декабря  "}).json()["ticker"]
    assert t == "Акция «Вскрой сейф» до 31 декабря"
    assert TestClient(create_app(cfg)).get("/screen/playlist").json()["ticker"] == t


def test_pult_role_has_no_screen(env):
    _, client = env
    assert client.get("/screen/playlist").status_code == 404


def test_setup_only_local(screen_env):
    cfg, _ = screen_env
    cfg.ts_name, cfg.lan_url = "clinic.tail.ts.net", "http://192.168.1.5:8780/screen"
    import asyncio
    import httpx
    app = create_app(cfg)

    async def get(client_ip, headers=None):
        tr = httpx.ASGITransport(app=app, client=(client_ip, 5000))
        async with httpx.AsyncClient(transport=tr, base_url="http://localhost") as c:
            return await c.get("/setup", headers=headers or {})

    assert asyncio.run(get("192.168.1.20")).status_code == 403
    assert asyncio.run(get("127.0.0.1", {"x-forwarded-for": "100.1.2.3"})).status_code == 403
    r = asyncio.run(get("127.0.0.1"))
    assert r.status_code == 200 and "192.168.1.5:8780/screen" in r.text and "<svg" in r.text
