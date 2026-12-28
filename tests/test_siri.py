import json

from fastapi.testclient import TestClient

from server import core
from server.app import create_app


def app(tmp_path):
    class P:
        public_key = "k"
    f = tmp_path / "pult" / "config.json"
    f.parent.mkdir(parents=True)
    f.write_text('{"root": "%s", "key": "k1", "push_sub": "mailto:a@b.kz", "port": 8770}' % tmp_path.as_posix(), encoding="utf-8")
    return TestClient(create_app(core.load_config(f), P()))


def test_siri_door(tmp_path):
    """Вход Siri работает без ключа пульта, но ведёт только в api/siri и не пускает длинное."""
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from server import dos
    c = app(tmp_path)
    old = dos.PORT
    dos.PORT = 9
    assert c.post("/siri", json={"kod": "x", "text": "да"}).text == "Дос не запущен на компьютере."
    (tmp_path / "tools" / "dos").mkdir(parents=True, exist_ok=True)
    (tmp_path / "tools" / "dos" / "key.txt").write_text("sekret")
    seen = {}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            seen.update(path=self.path, body=json.loads(self.rfile.read(int(self.headers["content-length"]))))
            b = "Код не подошёл.".encode()
            self.send_response(403)
            self.send_header("content-type", "text/plain; charset=utf-8")
            self.send_header("content-length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

    s = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    dos.PORT = s.server_port
    try:
        r = c.post("/siri", json={"kod": "x", "text": "привет"})
        assert (r.status_code, r.text) == (403, "Код не подошёл.")
        assert seen == {"path": "/api/siri", "body": {"kod": "x", "text": "привет"}}
        assert c.post("/siri", content=b"x" * 5000).status_code == 413
        assert c.get("/siri").status_code in (404, 405)
    finally:
        dos.PORT = old
        s.shutdown()
