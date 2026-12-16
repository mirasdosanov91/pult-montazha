"""HTTP-часть пульта. Слушает только 127.0.0.1; снаружи доступен через `tailscale serve`."""
from __future__ import annotations

import hmac
import sys
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from . import core
from .push import Push

COOKIE = "pult_key"


def web_dir() -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    return base / "web"


def create_app(cfg: core.Config, push: Push | None = None) -> FastAPI:
    app = FastAPI(title="Пульт монтажа", docs_url=None, redoc_url=None, openapi_url=None)
    uploads = core.Uploads(cfg)
    uploads.cleanup()
    push = push or Push(cfg)

    def auth(request: Request) -> None:
        got = request.cookies.get(COOKIE) or request.headers.get("x-pult-key") or ""
        if not hmac.compare_digest(got.encode(), cfg.key.encode()):
            raise HTTPException(401, "нужен ключ")

    @app.get("/pair")
    def pair(key: str = ""):
        if not hmac.compare_digest(key.encode(), cfg.key.encode()):
            raise HTTPException(401, "неверный ключ")
        r = RedirectResponse("/", status_code=303)
        r.set_cookie(COOKIE, cfg.key, max_age=10 * 365 * 86400, httponly=True, secure=True, samesite="strict")
        return r

    @app.get("/api/me", dependencies=[Depends(auth)])
    def me():
        return {"ok": True, "version": core.VERSION}

    @app.get("/api/health", dependencies=[Depends(auth)])
    def health():
        return core.health(cfg)

    # ---- загрузка
    @app.post("/api/upload/init", dependencies=[Depends(auth)])
    async def up_init(request: Request):
        body = await request.json()
        try:
            return uploads.init(str(body.get("name", "")), int(body.get("size", 0)), str(body.get("label", "")))
        except (ValueError, TypeError) as e:
            raise HTTPException(400, str(e))

    @app.get("/api/upload/{uid}", dependencies=[Depends(auth)])
    def up_state(uid: str):
        try:
            info = uploads.info(uid)
        except KeyError:
            raise HTTPException(404, "нет такой загрузки")
        return {"id": uid, "offset": uploads.offset(uid), "size": info["size"]}

    @app.put("/api/upload/{uid}", dependencies=[Depends(auth)])
    async def up_chunk(uid: str, request: Request, offset: int):
        data = await request.body()
        try:
            new = uploads.write(uid, offset, data)
        except KeyError:
            raise HTTPException(404, "нет такой загрузки")
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"offset": new}

    @app.post("/api/upload/{uid}/finish", dependencies=[Depends(auth)])
    def up_finish(uid: str):
        try:
            return uploads.finish(uid)
        except KeyError:
            raise HTTPException(404, "нет такой загрузки")
        except ValueError as e:
            raise HTTPException(409, str(e))

    # ---- задания и готовые
    @app.get("/api/jobs", dependencies=[Depends(auth)])
    def jobs():
        return core.list_jobs(cfg)

    @app.get("/api/ready", dependencies=[Depends(auth)])
    def ready():
        return core.list_ready(cfg)

    @app.get("/api/ready/{name}", dependencies=[Depends(auth)])
    def ready_get(name: str, dl: int = 0):
        try:
            p = core.ready_file(cfg, name)
        except KeyError:
            raise HTTPException(404, "нет такого файла")
        return FileResponse(p, filename=p.name if dl else None,
                            content_disposition_type="attachment" if dl else "inline")

    # ---- уведомления
    @app.get("/api/push/key", dependencies=[Depends(auth)])
    def push_key():
        return {"key": push.public_key}

    @app.post("/api/push/subscribe", dependencies=[Depends(auth)])
    async def push_sub(request: Request):
        try:
            push.subscribe(await request.json())
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"ok": True}

    @app.post("/api/push/test", dependencies=[Depends(auth)])
    def push_test():
        return {"sent": push.send("Пульт монтажа", "Уведомления работают", "/")}

    @app.exception_handler(HTTPException)
    async def http_err(_req: Request, exc: HTTPException):
        return JSONResponse({"error": exc.detail}, status_code=exc.status_code)

    app.mount("/", StaticFiles(directory=web_dir(), html=True), name="web")
    return app
