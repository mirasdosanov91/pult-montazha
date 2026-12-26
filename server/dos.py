"""Мостик к помощнику «Дос» (127.0.0.1:8771). Ключ помощника на телефон не уходит."""
from __future__ import annotations

import json
import urllib.error
import urllib.request

from . import core

PORT = 8771
LIMIT = 12 * 1024 * 1024
OFF = """<!DOCTYPE html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<body style="margin:0;padding:24px 20px;background:#0b0906;color:#f4eee3;font:17px/1.45 -apple-system,sans-serif">
<h1 style="margin:0 0 10px;font-size:24px;color:#f6c977">Дос не запущен</h1>
<p style="margin:0 0 18px">На компьютере открой папку D:\\cloude\\tools\\dos и дважды щёлкни Zapustit_Dosa.</p>
<button onclick="location.reload()" style="height:52px;padding:0 22px;border:1px solid #f0b050;border-radius:12px;background:none;color:#f6c977;font:700 17px -apple-system,sans-serif">Проверить снова</button></body></html>"""


def ask(cfg: core.Config, method: str, path: str, body: bytes | None, ctype: str, mark: str) -> tuple[int, str, bytes]:
    try:
        key = (cfg.root / "tools" / "dos" / "key.txt").read_text(encoding="ascii").strip()
        req = urllib.request.Request(f"http://127.0.0.1:{PORT}/{path}", data=body, method=method,
                                     headers={"x-dos-key": key, "x-dos": mark, "content-type": ctype or "application/octet-stream"})
        with urllib.request.urlopen(req, timeout=90) as r:
            return r.status, r.headers.get("content-type", "application/json"), r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("content-type", "application/json"), e.read()
    except OSError:
        if path:
            return 503, "application/json", json.dumps({"error": "Дос не запущен на компьютере"}, ensure_ascii=False).encode()
        return 200, "text/html; charset=utf-8", OFF.encode()
