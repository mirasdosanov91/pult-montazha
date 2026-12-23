"""Уведомления Web Push: ключи VAPID, подписки, слежение за заданиями и готовыми роликами."""
from __future__ import annotations

import base64
import json
import logging
import threading
import time
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from . import core

log = logging.getLogger("pult.push")


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


class Push:
    def __init__(self, cfg: core.Config):
        self.cfg = cfg
        self.key_file = cfg.state_dir / "vapid_private.pem"
        self.subs_file = cfg.state_dir / "push_subs.json"
        self.lock = threading.Lock()
        if not self.key_file.exists():
            pk = ec.generate_private_key(ec.SECP256R1())
            self.key_file.write_bytes(pk.private_bytes(serialization.Encoding.PEM,
                                                       serialization.PrivateFormat.PKCS8,
                                                       serialization.NoEncryption()))
        pk = serialization.load_pem_private_key(self.key_file.read_bytes(), None)
        self.public_key = _b64(pk.public_key().public_bytes(serialization.Encoding.X962,
                                                             serialization.PublicFormat.UncompressedPoint))

    def subs(self) -> list[dict]:
        if not self.subs_file.exists():
            return []
        try:
            return json.loads(self.subs_file.read_text(encoding="utf-8"))
        except ValueError:
            return []

    def subscribe(self, sub: dict) -> None:
        if not isinstance(sub, dict) or not str(sub.get("endpoint", "")).startswith("https://"):
            raise ValueError("bad subscription")
        with self.lock:
            subs = [s for s in self.subs() if s.get("endpoint") != sub["endpoint"]]
            subs.append({"endpoint": sub["endpoint"], "keys": sub.get("keys", {})})
            self.subs_file.write_text(json.dumps(subs[-5:]), encoding="utf-8")

    def send(self, title: str, body: str, url: str = "/") -> int:
        from pywebpush import WebPushException, webpush
        sent, keep = 0, []
        for s in self.subs():
            try:
                webpush(s, json.dumps({"title": title, "body": body, "url": url}, ensure_ascii=False),
                        vapid_private_key=str(self.key_file), vapid_claims={"sub": self.cfg.push_sub},
                        ttl=3600, timeout=15)
                sent += 1
                keep.append(s)
            except WebPushException as e:
                code = getattr(e.response, "status_code", None)
                log.warning("push failed %s: %s", code, e)
                if code not in (404, 410):  # 404/410 = подписка умерла
                    keep.append(s)
            except Exception as e:  # сеть и т.п. — подписку не теряем
                log.warning("push error: %s", e)
                keep.append(s)
        with self.lock:
            self.subs_file.write_text(json.dumps(keep), encoding="utf-8")
        return sent


DONE = {"done", "finished", "complete", "completed", "ok", "success"}
FAIL = {"error", "failed", "fail"}
# О чём присылать уведомления на телефон. Задания и ошибки видны в самом пульте.
NOTIFY = {"Новый ролик готов"}


class Watcher(threading.Thread):
    """Раз в 10 с смотрит jobs и готовые; о новых событиях шлёт уведомление."""

    def __init__(self, cfg: core.Config, push: Push, every: float = 10):
        super().__init__(daemon=True)
        self.cfg, self.push, self.every = cfg, push, every
        self.states: dict[str, str] | None = None
        self.ready: set[str] | None = None

    def tick(self) -> list[tuple[str, str]]:
        events = []
        jobs = {j["id"]: j for j in core.list_jobs(self.cfg)}
        ready = {r["name"] for r in core.list_ready(self.cfg)}
        if self.states is not None:
            for jid, j in jobs.items():
                old, new = self.states.get(jid), j["state"]
                if old == new:
                    continue
                step = j.get("step") or "задание"
                if new in DONE:
                    events.append(("Готово на ноутбуке", f"{step}: задание {jid[-4:]} завершено"))
                elif new in FAIL:
                    events.append(("Ошибка на ноутбуке", f"{step}: {j.get('error') or 'задание упало'}"))
            for name in sorted(ready - (self.ready or set())):
                events.append(("Новый ролик готов", name))
        self.states = {k: v["state"] for k, v in jobs.items()}
        self.ready = ready
        return events

    def run(self) -> None:
        while True:
            try:
                for title, body in self.tick():
                    if title in NOTIFY:
                        self.push.send(title, body, "/#ready")
            except Exception as e:
                log.warning("watcher: %s", e)
            time.sleep(self.every)
