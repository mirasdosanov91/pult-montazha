"""HTTP-часть пульта. Слушает только 127.0.0.1; снаружи доступен через `tailscale serve`."""
from __future__ import annotations

import hmac
import re
import sys
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from . import core, dos
from .push import Push
from .instagram import Instagram
from .screen import Screens, valid_screen_id

COOKIE = "pult_key"


def web_dir() -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    return base / "web"


def create_app(cfg: core.Config, push: Push | None = None) -> FastAPI:
    app = FastAPI(title="Пульт монтажа", docs_url=None, redoc_url=None, openapi_url=None)
    screen_role = cfg.role == "screen"
    uploads = core.Uploads(cfg, dest=cfg.screen, dated=False) if screen_role else core.Uploads(cfg)
    uploads.cleanup()
    push = push or Push(cfg)
    scr = Screens(cfg) if screen_role else None
    ig = Instagram(cfg, scr.ig_dir) if scr else None
    app.state.instagram = ig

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
        return {"ok": True, "version": core.VERSION, "role": cfg.role}

    @app.get("/api/health", dependencies=[Depends(auth)])
    def health():
        return core.health(cfg)

    # ---- загрузка
    @app.post("/api/upload/init", dependencies=[Depends(auth)])
    async def up_init(request: Request):
        body = await request.json()
        sub = str(body.get("screen", "")) if scr else ""
        if scr and sub not in scr.displays:
            raise HTTPException(400, "не выбран экран")
        try:
            return uploads.init(str(body.get("name", "")), int(body.get("size", 0)), str(body.get("label", "")), sub=sub)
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

    # ---- «Дос»: помощник на этом же компьютере, открывается вкладкой пульта
    if not screen_role:
        @app.post("/api/push/send", dependencies=[Depends(auth)])
        async def push_send(request: Request):
            b = await request.json()
            url = str(b.get("url", "/"))
            return {"sent": await run_in_threadpool(push.send, str(b.get("title", "Пульт"))[:80], str(b.get("body", ""))[:300],
                                                    url if url.startswith("/") and not url.startswith("//") else "/")}

        @app.post("/siri")
        async def siri(request: Request):
            """Вход для команды Siri: без ключа пульта, свой код проверяет «Дос». Больше ничего не открывает."""
            if int(request.headers.get("content-length") or 0) > 4000:
                raise HTTPException(413, "слишком длинно")
            body = b""
            async for part in request.stream():
                body += part
                if len(body) > 4000:
                    raise HTTPException(413, "слишком длинно")
            code, ctype, data = await run_in_threadpool(dos.ask, cfg, "POST", "api/siri", body, "application/json", "1")
            if code == 503 or not ctype.startswith("text/plain"):
                data = ("Дос не запущен на компьютере." if code == 503 else "Дос не смог ответить. Обнови его.").encode()
            return Response(data, status_code=code, headers={"content-type": "text/plain; charset=utf-8", "cache-control": "no-store"})

        @app.api_route("/dos/{path:path}", methods=["GET", "POST"], dependencies=[Depends(auth)])
        async def dos_proxy(path: str, request: Request):
            if path and not re.fullmatch(r"api/[a-z]{1,20}", path):
                raise HTTPException(404, "нет такой страницы")
            if int(request.headers.get("content-length") or 0) > dos.LIMIT:
                raise HTTPException(413, "слишком длинная запись")
            body = await request.body() if request.method == "POST" else None
            code, ctype, data = await run_in_threadpool(dos.ask, cfg, request.method, path, body,
                                                        request.headers.get("content-type", ""), request.headers.get("x-dos", ""))
            return Response(data, status_code=code, headers={"content-type": ctype, "cache-control": "no-store"})

    # ---- экраны клиники (только на компьютере клиники)
    if scr:
        def disp(sid: str):
            try:
                return scr.get(sid)
            except KeyError:
                raise HTTPException(404, "нет такого экрана")

        @app.get("/")
        def screen_admin():
            return FileResponse(web_dir() / "screen-admin.html")

        @app.get("/setup")
        def setup(request: Request):
            """Страница настройки — открывается только на самом компьютере клиники."""
            local = request.client and request.client.host in ("127.0.0.1", "::1")
            proxied = "x-forwarded-for" in request.headers or "tailscale-user-login" in request.headers
            if not local or proxied:
                raise HTTPException(403, "только на этом компьютере")
            import io
            import qrcode
            import qrcode.image.svg
            from fastapi.responses import HTMLResponse
            pair = f"https://{cfg.ts_name}/pair?key={cfg.key}" if cfg.ts_name else ""
            svg = ""
            if pair:
                buf = io.BytesIO()
                qrcode.make(pair, image_factory=qrcode.image.svg.SvgPathImage, box_size=12).save(buf)
                svg = buf.getvalue().decode()
            tvs = "".join(f'<p>{d["name"]}:<br><b style="font-size:34px;color:#f6c977">{cfg.lan_url}?s={d["id"]}</b></p>'
                          for d in scr.list())
            body = f"""<!DOCTYPE html><html lang="ru"><meta charset="utf-8"><title>Экран клиники — настройка</title>
<body style="font:20px/1.5 Segoe UI,sans-serif;background:#0b0906;color:#f4eee3;padding:40px;max-width:900px">
<h1 style="color:#f6c977">Экран клиники работает</h1>
<h2>1. Телевизор</h2><p>В браузере телевизора откройте адрес своего экрана:</p>{tvs}
<h2>2. iPhone</h2>
{('<p>Наведите камеру iPhone на код и откройте ссылку в Safari:</p><div style="background:#fff;display:inline-block;padding:16px">' + svg + '</div>') if svg else '<p style="color:#ff5a47">Tailscale не найден или не включён. Установите Tailscale, войдите тем же аккаунтом, что на iPhone, и перезапустите ekran.exe.</p>'}
</body></html>"""
            return HTMLResponse(body)

        @app.get("/screen")
        def tv_page():  # для телевизора по местной сети, без ключа: только публичные ролики
            return FileResponse(web_dir() / "tv.html")

        @app.get("/screen/{sid}/playlist")
        def playlist(sid: str):
            return disp(sid).playlist()

        @app.get("/screen/{sid}/media/{key:path}")
        def screen_media(sid: str, key: str):
            try:
                return FileResponse(disp(sid).file(key), headers={"Cache-Control": "public, max-age=86400"})
            except KeyError:
                raise HTTPException(404, "нет такого файла")

        @app.get("/api/screens", dependencies=[Depends(auth)])
        def screens():
            return {"screens": scr.list(), "instagram": ig.public_state()}

        @app.get("/api/screens/{sid}", dependencies=[Depends(auth)])
        def screen_items(sid: str):
            return disp(sid).playlist()

        @app.post("/api/screens/{sid}/order", dependencies=[Depends(auth)])
        async def screen_order(sid: str, request: Request):
            try:
                return disp(sid).set_order((await request.json()).get("names"))
            except (ValueError, AttributeError) as e:
                raise HTTPException(400, str(e))

        @app.delete("/api/screens/{sid}/item/{key:path}", dependencies=[Depends(auth)])
        def screen_remove(sid: str, key: str):
            try:
                disp(sid).remove(key)
            except KeyError:
                raise HTTPException(404, "нет такого файла")
            if key.startswith("ig/"):
                ig.forget(key[3:])
            return {"ok": True}

        @app.post("/api/screens/{sid}/ticker", dependencies=[Depends(auth)])
        async def screen_ticker(sid: str, request: Request):
            return {"ticker": disp(sid).set_ticker((await request.json()).get("text", ""))}

        @app.post("/api/screens/{sid}/settings", dependencies=[Depends(auth)])
        async def screen_settings(sid: str, request: Request):
            try:
                return disp(sid).set_settings(await request.json())
            except ValueError as e:
                raise HTTPException(400, str(e))

        # ---- Instagram
        @app.get("/api/instagram", dependencies=[Depends(auth)])
        def ig_state():
            return ig.public_state()

        @app.post("/api/instagram/token", dependencies=[Depends(auth)])
        async def ig_token(request: Request):
            try:
                ig.connect((await request.json()).get("token", ""))
            except ValueError as e:
                raise HTTPException(400, str(e))
            except Exception:
                raise HTTPException(400, "Instagram не принял ключ — проверьте, что скопирован целиком")
            return ig.sync()

        @app.post("/api/instagram/keep", dependencies=[Depends(auth)])
        async def ig_keep(request: Request):
            try:
                ig.set_keep(int((await request.json()).get("keep", 10)))
            except (ValueError, TypeError) as e:
                raise HTTPException(400, str(e))
            return ig.sync()

        @app.post("/api/instagram/sync", dependencies=[Depends(auth)])
        def ig_sync():
            return ig.sync()

        @app.post("/api/instagram/disconnect", dependencies=[Depends(auth)])
        def ig_off():
            return ig.disconnect()

    @app.exception_handler(HTTPException)
    async def http_err(_req: Request, exc: HTTPException):
        return JSONResponse({"error": exc.detail}, status_code=exc.status_code)

    app.mount("/", StaticFiles(directory=web_dir(), html=True), name="web")
    return app
