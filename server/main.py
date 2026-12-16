"""Запуск pult.exe: настройки рядом с exe, журнал, автозапуск, tailscale serve, сервер."""
from __future__ import annotations

import logging
import shutil
import subprocess
import sys
from pathlib import Path

if __package__ in (None, ""):  # запуск как скрипт или из PyInstaller
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    __package__ = "server"

import uvicorn  # noqa: E402

from server import core  # noqa: E402
from server.app import create_app  # noqa: E402
from server.push import Push, Watcher  # noqa: E402

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def home() -> Path:
    return Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path.cwd()


def tailscale_exe() -> str | None:
    for c in (shutil.which("tailscale"), r"C:\Program Files\Tailscale\tailscale.exe"):
        if c and Path(c).exists():
            return c
    return None


def setup_tailscale(port: int, log: logging.Logger) -> None:
    """Открывает пульт в закрытой сети Tailscale по HTTPS (только для своих устройств)."""
    ts = tailscale_exe()
    if not ts:
        log.warning("Tailscale не найден — пульт доступен только на этом ноутбуке")
        return
    r = subprocess.run([ts, "serve", "--bg", "--https=443", f"http://127.0.0.1:{port}"],
                       capture_output=True, text=True, timeout=60, creationflags=NO_WINDOW)
    log.info("tailscale serve: %s %s", r.returncode, (r.stdout + r.stderr).strip()[:500])


def enable_autostart(log: logging.Logger) -> None:
    """Автозапуск при входе в Windows (только для текущего пользователя)."""
    if not getattr(sys, "frozen", False) or sys.platform != "win32":
        return
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run",
                            0, winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, "PultMontazha", 0, winreg.REG_SZ, f'"{sys.executable}"')
    except OSError as e:
        log.warning("автозапуск не включён: %s", e)


def main() -> None:
    import os
    if sys.stdout is None:  # pult.exe без окна консоли
        sys.stdout = open(os.devnull, "w")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w")
    base = home()
    logging.basicConfig(filename=base / "pult.log", level=logging.INFO, encoding="utf-8",
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    log = logging.getLogger("pult")
    cfg = core.load_config(base / "config.json")
    log.info("start %s root=%s port=%s", core.VERSION, cfg.root, cfg.port)
    enable_autostart(log)
    try:
        setup_tailscale(cfg.port, log)
    except Exception as e:
        log.warning("tailscale: %s", e)
    push = Push(cfg)
    Watcher(cfg, push).start()
    uvicorn.run(create_app(cfg, push), host="127.0.0.1", port=cfg.port, log_config=None,
                proxy_headers=True, forwarded_allow_ips="127.0.0.1")


if __name__ == "__main__":
    main()
