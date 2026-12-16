"""Рилсы из Instagram @doctordos на экран: официальный Instagram API (Instagram Login), только свой аккаунт.

Ключ (long-lived token, 60 дней) вставляется один раз в приложении «Экран»; программа сама продлевает его раз в неделю.
Рилсы с музыкой из библиотеки Instagram API не отдаёт (нет media_url) — их пропускаем.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

from . import core

log = logging.getLogger("pult.instagram")
API = "https://graph.instagram.com"
FIELDS = "id,media_type,media_product_type,media_url,timestamp,permalink"


def _get_json(url: str, timeout: int = 30) -> dict:
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read().decode())


def _download(url: str, dest: Path, timeout: int = 120) -> None:
    tmp = dest.with_suffix(dest.suffix + ".part")
    with urllib.request.urlopen(url, timeout=timeout) as r, open(tmp, "wb") as f:
        while True:
            chunk = r.read(1024 * 1024)
            if not chunk:
                break
            f.write(chunk)
    os.replace(tmp, dest)


class Instagram:
    def __init__(self, cfg: core.Config, ig_dir: Path, get_json=_get_json, download=_download):
        self.file = cfg.state_dir / "instagram.json"
        self.dir = ig_dir
        self.dir.mkdir(parents=True, exist_ok=True)
        self.get_json, self.download = get_json, download
        self.lock = threading.Lock()

    # ---- состояние
    def state(self) -> dict:
        try:
            return json.loads(self.file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _save(self, st: dict) -> None:
        self.file.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")

    def public_state(self) -> dict:
        st = self.state()
        return {"connected": bool(st.get("token")), "username": st.get("username"), "keep": st.get("keep", 10),
                "last_sync": st.get("last_sync"), "last_error": st.get("last_error"),
                "count": len([p for p in self.dir.iterdir() if p.suffix.lower() == ".mp4"]) if self.dir.exists() else 0,
                "skipped_music": st.get("skipped_music", 0)}

    # ---- подключение
    def connect(self, token: str) -> dict:
        token = (token or "").strip()
        if len(token) < 20 or any(c.isspace() for c in token):
            raise ValueError("это не похоже на ключ Instagram")
        me = self.get_json(f"{API}/me?" + urllib.parse.urlencode({"fields": "user_id,username", "access_token": token}))
        if not me.get("username"):
            raise ValueError("Instagram не принял ключ")
        with self.lock:
            st = self.state()
            st.update({"token": token, "username": me["username"], "token_time": time.time(), "last_error": None})
            self._save(st)
        return self.public_state()

    def set_keep(self, keep: int) -> dict:
        if not isinstance(keep, int) or not 1 <= keep <= 50:
            raise ValueError("от 1 до 50")
        with self.lock:
            st = self.state()
            st["keep"] = keep
            self._save(st)
        return self.public_state()

    def disconnect(self) -> dict:
        with self.lock:
            st = self.state()
            for k in ("token", "username", "token_time"):
                st.pop(k, None)
            self._save(st)
        return self.public_state()

    # ---- продление ключа (раз в неделю; Instagram разрешает с 24 ч возраста)
    def refresh_token(self, st: dict) -> None:
        if time.time() - st.get("token_time", 0) < 7 * 86400:
            return
        r = self.get_json(f"{API}/refresh_access_token?" + urllib.parse.urlencode(
            {"grant_type": "ig_refresh_token", "access_token": st["token"]}))
        if r.get("access_token"):
            st["token"], st["token_time"] = r["access_token"], time.time()
            log.info("instagram token refreshed")

    # ---- синхронизация
    def sync(self) -> dict:
        with self.lock:
            st = self.state()
            if not st.get("token"):
                return self.public_state()
            keep = st.get("keep", 10)
            try:
                self.refresh_token(st)
                data = self.get_json(f"{API}/me/media?" + urllib.parse.urlencode(
                    {"fields": FIELDS, "limit": 50, "access_token": st["token"]}))
                videos = [m for m in data.get("data", []) if m.get("media_type") == "VIDEO"]
                videos.sort(key=lambda m: m.get("timestamp", ""), reverse=True)
                wanted, skipped = [], 0
                for m in videos:
                    if len(wanted) >= keep:
                        break
                    if not m.get("media_url"):  # музыка из библиотеки Instagram — API не отдаёт файл
                        skipped += 1
                        continue
                    wanted.append(m)
                removed = set(st.get("removed", []))
                names = {}
                for m in wanted:
                    if m["id"] in removed:
                        continue
                    day = (m.get("timestamp") or "")[:10] or "reel"
                    name = core.safe_name(f"IG {day} {m['id']}.mp4", f"IG {m['id']}.mp4")
                    names[name] = m
                    if not (self.dir / name).exists():
                        self.download(m["media_url"], self.dir / name)
                        log.info("instagram downloaded %s", name)
                # старое (не входит в последние N) — в .убрано
                for p in self.dir.glob("IG *.mp4"):
                    if p.name not in names:
                        trash = self.dir / ".убрано"
                        trash.mkdir(exist_ok=True)
                        os.replace(p, core.unique_path(trash, p.name))
                st.update({"last_sync": time.time(), "last_error": None, "skipped_music": skipped})
            except Exception as e:  # сеть, просроченный ключ и т.п.
                st.update({"last_sync": time.time(), "last_error": str(e)[:300]})
                log.warning("instagram sync: %s", e)
            self._save(st)
        return self.public_state()

    def forget(self, filename: str) -> None:
        """Рилс убрали с экрана вручную — больше не скачиваем его."""
        mid = filename.rsplit(" ", 1)[-1].removesuffix(".mp4")
        with self.lock:
            st = self.state()
            st["removed"] = sorted(set(st.get("removed", [])) | {mid})[-500:]
            self._save(st)


class Syncer(threading.Thread):
    def __init__(self, ig: Instagram, every_hours: float = 3):
        super().__init__(daemon=True)
        self.ig, self.every = ig, every_hours * 3600

    def run(self) -> None:
        time.sleep(20)
        while True:
            try:
                self.ig.sync()
            except Exception as e:
                log.warning("syncer: %s", e)
            time.sleep(self.every)
