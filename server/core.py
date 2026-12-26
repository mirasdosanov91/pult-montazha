"""Логика пульта без веба: настройки, имена файлов, загрузки, задания, готовые ролики."""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import threading
import time
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

VERSION = "0.4.0"
CHUNK_MAX = 16 * 1024 * 1024
VIDEO_EXT = {".mp4", ".mov", ".m4v", ".mkv", ".webm"}
READY_EXT = VIDEO_EXT | {".png", ".jpg", ".jpeg", ".webp", ".gif"}
_WIN_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


# ---------------------------------------------------------------- настройки
@dataclass
class Config:
    root: Path
    port: int
    key: str
    push_sub: str
    path: Path
    role: str = "pult"  # "pult" — ноутбук монтажа, "screen" — компьютер с экраном в клинике
    ts_name: str = ""   # имя этого компьютера в Tailscale, например desktop-abc.tail1234.ts.net
    lan_url: str = ""   # адрес страницы экрана для телевизора в местной сети

    @property
    def sources(self) -> Path:
        return self.root / "исходники"

    @property
    def jobs(self) -> Path:
        return self.root / "jobs"

    @property
    def ready(self) -> Path:
        return self.root / "готовые"

    @property
    def screen(self) -> Path:
        return self.root / "экран"

    @property
    def state_dir(self) -> Path:
        return self.path.parent


def load_config(path: Path, default_role: str = "pult") -> Config:
    """Читает config.json; при первом запуске создаёт его со случайным ключом."""
    data = {}
    if path.exists():
        data = json.loads(path.read_text(encoding="utf-8"))
    if "role" not in data and default_role != "pult":
        data["role"] = default_role
    changed = False
    role = data.get("role", "pult")
    changed = changed or ("role" in data and not path.exists())
    if role == "screen":
        defaults = {"root": str(path.parent), "port": 8780, "push_sub": "mailto:pult@example.com"}
    else:
        defaults = {"root": "D:\\cloude", "port": 8770, "push_sub": "mailto:pult@example.com"}
    for k, v in defaults.items():
        if k not in data:
            data[k] = v
            changed = True
    if not data.get("key"):
        data["key"] = secrets.token_urlsafe(24)
        changed = True
    if changed:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    cfg = Config(root=Path(data["root"]), port=int(data["port"]), key=data["key"],
                 push_sub=data["push_sub"], path=path, role=role)
    for d in ((cfg.screen,) if role == "screen" else (cfg.sources, cfg.ready)):
        d.mkdir(parents=True, exist_ok=True)
    return cfg


# ---------------------------------------------------------------- имена
def safe_name(name: str, fallback: str = "file", keep_ext: bool = True) -> str:
    """Оставляет буквы любых языков, цифры, пробел и . _ - ( ). Никаких путей."""
    name = unicodedata.normalize("NFC", name or "")
    name = name.replace("\\", "/").split("/")[-1]
    stem, ext = os.path.splitext(name) if keep_ext else (name, "")
    stem = "".join(ch for ch in stem if ch.isalnum() or ch in " ._-()")
    stem = re.sub(r"\s+", " ", stem).strip(" .")
    ext = "".join(ch for ch in ext.lower() if ch.isalnum() or ch == ".")[:8]
    if not stem or stem.upper() in _WIN_RESERVED:
        stem = fallback
    return (stem[:100] + ext) if ext.startswith(".") or not ext else stem[:100]


def unique_path(folder: Path, name: str) -> Path:
    """Не перезаписывает: «a.mov» → «a (2).mov» → «a (3).mov»."""
    p = folder / name
    stem, ext = os.path.splitext(name)
    i = 2
    while p.exists():
        p = folder / f"{stem} ({i}){ext}"
        i += 1
    return p


def inside(base: Path, p: Path) -> bool:
    try:
        p.resolve().relative_to(base.resolve())
        return True
    except ValueError:
        return False


# ---------------------------------------------------------------- загрузки
class Uploads:
    """Загрузка кусками с докачкой. Недокачанное лежит в исходники/.pult_tmp."""

    def __init__(self, cfg: Config, dest: Path | None = None, dated: bool = True):
        self.cfg = cfg
        self.dest = dest or cfg.sources
        self.dated = dated
        self.tmp = self.dest / ".pult_tmp"
        self.tmp.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()

    def _meta(self, uid: str) -> Path:
        return self.tmp / f"{uid}.json"

    def _part(self, uid: str) -> Path:
        return self.tmp / f"{uid}.part"

    @staticmethod
    def _valid_id(uid: str) -> bool:
        return bool(re.fullmatch(r"[0-9a-f]{32}", uid or ""))

    def init(self, name: str, size: int, label: str, day: str | None = None, sub: str = "") -> dict:
        if size <= 0 or size > 50 * 1024**3:
            raise ValueError("bad size")
        if sub and not re.fullmatch(r"[a-z0-9_-]{1,20}", sub):
            raise ValueError("bad folder")
        name = safe_name(name, "video")
        label = safe_name(label, "", keep_ext=False) if label else ""
        day = day or datetime.now().strftime("%Y-%m-%d")
        uid = hashlib.sha256(f"{name}|{size}|{label}|{day}|{sub}".encode()).hexdigest()[:32]
        with self.lock:
            meta = self._meta(uid)
            if not meta.exists():
                meta.write_text(json.dumps({"name": name, "size": size, "label": label, "day": day, "sub": sub,
                                            "started": time.time()}, ensure_ascii=False), encoding="utf-8")
                self._part(uid).touch()
        return {"id": uid, "offset": self.offset(uid), "size": size}

    def info(self, uid: str) -> dict:
        if not self._valid_id(uid) or not self._meta(uid).exists():
            raise KeyError(uid)
        return json.loads(self._meta(uid).read_text(encoding="utf-8"))

    def offset(self, uid: str) -> int:
        p = self._part(uid)
        return p.stat().st_size if p.exists() else 0

    def write(self, uid: str, offset: int, data: bytes) -> int:
        meta = self.info(uid)
        if len(data) > CHUNK_MAX:
            raise ValueError("chunk too big")
        with self.lock:
            cur = self.offset(uid)
            if offset != cur:
                return cur  # клиент продолжит с правильного места
            if cur + len(data) > meta["size"]:
                raise ValueError("past end")
            with open(self._part(uid), "ab") as f:
                f.write(data)
            return cur + len(data)

    def finish(self, uid: str) -> dict:
        meta = self.info(uid)
        with self.lock:
            if self.offset(uid) != meta["size"]:
                raise ValueError("incomplete")
            if self.dated:
                folder_name = meta["day"] + (f" {meta['label']}" if meta["label"] else "")
                folder = self.dest / safe_name(folder_name, meta["day"], keep_ext=False)
            else:
                folder = self.dest / meta["sub"] if meta.get("sub") else self.dest
            folder.mkdir(parents=True, exist_ok=True)
            dest = unique_path(folder, meta["name"])
            if not inside(self.dest, dest):
                raise ValueError("bad path")
            os.replace(self._part(uid), dest)
            self._meta(uid).unlink(missing_ok=True)
        return {"path": str(dest), "folder": folder.name, "name": dest.name, "size": meta["size"]}

    def cleanup(self, days: int = 7) -> None:
        """Бросает недокачанное старше недели."""
        cut = time.time() - days * 86400
        for m in self.tmp.glob("*.json"):
            if m.stat().st_mtime < cut:
                m.unlink(missing_ok=True)
                (self.tmp / (m.stem + ".part")).unlink(missing_ok=True)


# ---------------------------------------------------------------- задания и готовые
def _job_time(name: str, fallback: float) -> float:
    try:
        return datetime.strptime(name[:14], "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return fallback


def list_jobs(cfg: Config, limit: int = 40) -> list[dict]:
    if not cfg.jobs.exists():
        return []
    dirs = [d for d in cfg.jobs.iterdir() if d.is_dir()]
    dirs.sort(key=lambda d: d.stat().st_mtime, reverse=True)
    out = []
    for d in dirs[:limit]:
        st: dict = {}
        sp = d / "status.json"
        if sp.exists():
            try:
                st = json.loads(sp.read_text(encoding="utf-8"))
            except (ValueError, OSError):
                st = {"state": "unknown"}
        state = str(st.get("state") or ("unknown" if not sp.exists() else "unknown"))
        err = st.get("error")
        if isinstance(err, str):
            err = err.strip().splitlines()[-1][:200] if err.strip() else None
        out.append({
            "id": d.name,
            "state": state,
            "step": st.get("step"),
            "progress": st.get("progress"),
            "elapsed": st.get("elapsed"),
            "error": err,
            "started": _job_time(d.name, d.stat().st_ctime),
            "updated": sp.stat().st_mtime if sp.exists() else d.stat().st_mtime,
            "outputs": sorted(p.name for p in d.iterdir() if p.suffix.lower() in VIDEO_EXT)[:5],
        })
    return out


def list_ready(cfg: Config) -> list[dict]:
    files = [p for p in cfg.ready.iterdir() if p.is_file() and p.suffix.lower() in READY_EXT]
    files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return [{"name": p.name, "size": p.stat().st_size, "mtime": p.stat().st_mtime,
             "video": p.suffix.lower() in VIDEO_EXT} for p in files]


def ready_file(cfg: Config, name: str) -> Path:
    if not name or name != Path(name).name or "\\" in name or name.startswith("."):
        raise KeyError(name)
    p = cfg.ready / name
    if not inside(cfg.ready, p) or not p.is_file() or p.suffix.lower() not in READY_EXT:
        raise KeyError(name)
    return p


def health(cfg: Config) -> dict:
    du = shutil.disk_usage(cfg.root)
    return {"ok": True, "version": VERSION, "time": time.time(),
            "disk_free": du.free, "disk_total": du.total, "gpu": gpu_status()}


def gpu_status() -> dict | None:
    exe = shutil.which("nvidia-smi")
    if not exe:
        return None
    import subprocess
    try:
        r = subprocess.run([exe, "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu",
                            "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=5,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        name, util, used, total, temp = [x.strip() for x in r.stdout.strip().splitlines()[0].split(",")]
        return {"name": name, "util": int(util), "mem_used": int(used), "mem_total": int(total), "temp": int(temp)}
    except Exception:
        return None
