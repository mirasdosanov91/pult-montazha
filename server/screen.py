"""Экраны клиники: у каждого свой список роликов и картинок, порядок, бегущая строка и настройки.

Папки:  <root>/экран/<id экрана>/...      — ролики, добавленные вручную
        <root>/экран/_instagram/...       — рилсы, скачанные из Instagram (общие для всех экранов)
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path
from urllib.parse import quote

from . import core

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp"}
SCREEN_EXT = {".mp4", ".mov", ".m4v", ".webm"} | IMAGE_EXT
IMAGE_SECONDS = 12
IG_DIR = "_instagram"

DEFAULT_SCREENS = [
    {"id": "zal", "name": "Зал ожидания",
     "settings": {"sound": True, "clock": True, "ticker": True, "instagram": True, "fit": "frame"}},
    {"id": "ulica", "name": "Улица",
     "settings": {"sound": False, "clock": False, "ticker": True, "instagram": True, "fit": "full"}},
]
SETTING_KEYS = {"sound": bool, "clock": bool, "ticker": bool, "instagram": bool, "fit": str}
FITS = {"frame", "full"}


def _read_json(p: Path, default):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _media_files(d: Path) -> list[Path]:
    if not d.exists():
        return []
    return [p for p in d.iterdir()
            if p.is_file() and p.suffix.lower() in SCREEN_EXT and not p.name.startswith(".")]


def _safe_file(d: Path, name: str) -> Path:
    if not name or name != Path(name).name or "\\" in name or name.startswith("."):
        raise KeyError(name)
    p = d / name
    if not core.inside(d, p) or not p.is_file() or p.suffix.lower() not in SCREEN_EXT:
        raise KeyError(name)
    return p


class Display:
    """Один экран: зал ожидания или улица."""

    def __init__(self, base: Path, sid: str, name: str, defaults: dict):
        self.id, self.name, self.defaults = sid, name, defaults
        self.dir = base / sid
        self.ig_dir = base / IG_DIR
        self.dir.mkdir(parents=True, exist_ok=True)
        self.order_file = self.dir / "порядок.json"
        self.ticker_file = self.dir / "бегущая строка.txt"
        self.settings_file = self.dir / "настройки.json"
        self.trash = self.dir / ".убрано"
        self.lock = threading.Lock()

    # ---- настройки
    def settings(self) -> dict:
        s = dict(self.defaults)
        s.update({k: v for k, v in _read_json(self.settings_file, {}).items() if k in SETTING_KEYS})
        return s

    def set_settings(self, new: dict) -> dict:
        if not isinstance(new, dict):
            raise ValueError("bad settings")
        s = self.settings()
        for k, v in new.items():
            if k not in SETTING_KEYS or not isinstance(v, SETTING_KEYS[k]):
                raise ValueError(f"bad setting {k}")
            if k == "fit" and v not in FITS:
                raise ValueError("bad fit")
            s[k] = v
        self.settings_file.write_text(json.dumps(s, ensure_ascii=False), encoding="utf-8")
        return s

    # ---- файлы: свои + из Instagram; ключ — «имя» или «ig/имя»
    def _all(self) -> dict[str, Path]:
        files = {p.name: p for p in _media_files(self.dir)}
        if self.settings()["instagram"]:
            files.update({"ig/" + p.name: p for p in _media_files(self.ig_dir)})
        return files

    def file(self, key: str) -> Path:
        if key.startswith("ig/"):
            return _safe_file(self.ig_dir, key[3:])
        return _safe_file(self.dir, key)

    def items(self) -> list[dict]:
        files = self._all()
        order = [n for n in _read_json(self.order_file, []) if n in files]
        # новое — в конец; своё по времени появления, Instagram — свежие первыми
        mine = sorted((n for n in files if n not in order and not n.startswith("ig/")), key=lambda n: files[n].stat().st_mtime)
        ig = sorted((n for n in files if n not in order and n.startswith("ig/")), reverse=True)  # «IG <дата> <id>» — свежие первыми
        out = []
        for n in order + mine + ig:
            p = files[n]
            img = p.suffix.lower() in IMAGE_EXT
            out.append({"name": n, "title": p.name, "source": "instagram" if n.startswith("ig/") else "manual",
                        "type": "image" if img else "video", "size": p.stat().st_size, "mtime": p.stat().st_mtime,
                        "seconds": IMAGE_SECONDS if img else None,
                        "url": f"/screen/{self.id}/media/" + quote(n, safe="/")})
        return out

    def set_order(self, names: list[str]) -> list[dict]:
        if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
            raise ValueError("bad order")
        known = set(self._all())
        with self.lock:
            self.order_file.write_text(json.dumps([n for n in names if n in known], ensure_ascii=False),
                                       encoding="utf-8")
        return self.items()

    def remove(self, key: str) -> None:
        """Не удаляет навсегда: переносит в скрытую папку .убрано."""
        p = self.file(key)
        trash = p.parent / ".убрано"
        trash.mkdir(exist_ok=True)
        os.replace(p, core.unique_path(trash, p.name))

    # ---- бегущая строка
    def ticker(self) -> str:
        try:
            return self.ticker_file.read_text(encoding="utf-8").strip()
        except OSError:
            return ""

    def set_ticker(self, text: str) -> str:
        text = " ".join(str(text or "").split())[:500]
        self.ticker_file.write_text(text, encoding="utf-8")
        return text

    def playlist(self) -> dict:
        items = self.items()
        marks = [i["mtime"] for i in items] + [f.stat().st_mtime for f in
                 (self.order_file, self.ticker_file, self.settings_file) if f.exists()]
        settings = self.settings()
        return {"id": self.id, "name": self.name, "items": items, "ticker": self.ticker(), "settings": settings,
                "version": f"{len(items)}-{max(marks + [0]):.0f}-{json.dumps(settings, sort_keys=True)}",
                "time": time.time()}


class Screens:
    def __init__(self, cfg: core.Config, screens: list[dict] | None = None):
        self.base = cfg.screen
        self.base.mkdir(parents=True, exist_ok=True)
        self.displays = {s["id"]: Display(self.base, s["id"], s["name"], s["settings"])
                         for s in (screens or DEFAULT_SCREENS)}

    def get(self, sid: str) -> Display:
        if sid not in self.displays:
            raise KeyError(sid)
        return self.displays[sid]

    def list(self) -> list[dict]:
        return [{"id": d.id, "name": d.name} for d in self.displays.values()]

    @property
    def ig_dir(self) -> Path:
        return self.base / IG_DIR


def valid_screen_id(sid: str) -> bool:
    return bool(re.fullmatch(r"[a-z0-9_-]{1,20}", sid or ""))
