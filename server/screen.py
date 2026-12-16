"""Экран в зоне ожидания: список роликов и картинок, порядок, бегущая строка."""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from urllib.parse import quote

from . import core

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp"}
SCREEN_EXT = {".mp4", ".mov", ".m4v", ".webm"} | IMAGE_EXT
IMAGE_SECONDS = 12


class Screen:
    def __init__(self, cfg: core.Config):
        self.cfg = cfg
        self.dir = cfg.screen
        self.dir.mkdir(parents=True, exist_ok=True)
        self.order_file = self.dir / "порядок.json"
        self.ticker_file = self.dir / "бегущая строка.txt"
        self.trash = self.dir / ".убрано"
        self.lock = threading.Lock()

    # ---- файлы
    def _files(self) -> list[Path]:
        return [p for p in self.dir.iterdir()
                if p.is_file() and p.suffix.lower() in SCREEN_EXT and not p.name.startswith(".")]

    def file(self, name: str) -> Path:
        if not name or name != Path(name).name or "\\" in name or name.startswith("."):
            raise KeyError(name)
        p = self.dir / name
        if not core.inside(self.dir, p) or not p.is_file() or p.suffix.lower() not in SCREEN_EXT:
            raise KeyError(name)
        return p

    # ---- порядок
    def _order(self) -> list[str]:
        try:
            return json.loads(self.order_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []

    def items(self) -> list[dict]:
        files = {p.name: p for p in self._files()}
        order = [n for n in self._order() if n in files]
        # новые файлы — в конец, по времени появления
        new = sorted((n for n in files if n not in order), key=lambda n: files[n].stat().st_mtime)
        out = []
        for n in order + new:
            p = files[n]
            img = p.suffix.lower() in IMAGE_EXT
            out.append({"name": n, "type": "image" if img else "video", "size": p.stat().st_size,
                        "mtime": p.stat().st_mtime, "seconds": IMAGE_SECONDS if img else None})
        return out

    def set_order(self, names: list[str]) -> list[dict]:
        if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
            raise ValueError("bad order")
        known = {p.name for p in self._files()}
        with self.lock:
            self.order_file.write_text(json.dumps([n for n in names if n in known], ensure_ascii=False),
                                       encoding="utf-8")
        return self.items()

    def remove(self, name: str) -> None:
        """Не удаляет навсегда: переносит в скрытую папку .убрано."""
        p = self.file(name)
        self.trash.mkdir(exist_ok=True)
        os.replace(p, core.unique_path(self.trash, p.name))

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
        stamp = max([i["mtime"] for i in items] + [self.order_file.stat().st_mtime if self.order_file.exists() else 0,
                                                     self.ticker_file.stat().st_mtime if self.ticker_file.exists() else 0])
        for i in items:
            i["url"] = "/screen/media/" + quote(i["name"])
        return {"items": items, "ticker": self.ticker(), "version": f"{len(items)}-{stamp:.0f}", "time": time.time()}
