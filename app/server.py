"""HTTP-режим SwitchTerm на стандартном ThreadingHTTPServer (HTTP/1.1 keep-alive).

Нужен для работы в браузере (python main.py --serve).
Оконный режим pywebview использует собственный мост js_api напрямую.
"""
import json
import mimetypes
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")


def create_http_server(api, host="127.0.0.1", port=8765):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "SwitchTerm/1.0"

        def log_message(self, fmt, *args):
            # Не засоряем консоль каждым poll-запросом
            pass

        def _send_bytes(self, status, body, content_type):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if path == "/" or path == "":
                path = "/index.html"
            # Защита от выхода за пределы WEB_DIR
            rel = path.lstrip("/").replace("/", os.sep)
            full = os.path.abspath(os.path.join(WEB_DIR, rel))
            if not full.startswith(os.path.abspath(WEB_DIR)) or not os.path.isfile(full):
                self._send_bytes(404, b"Not found", "text/plain; charset=utf-8")
                return
            ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
            if full.endswith(".js"):
                ctype = "application/javascript; charset=utf-8"
            elif full.endswith(".css"):
                ctype = "text/css; charset=utf-8"
            elif full.endswith(".html"):
                ctype = "text/html; charset=utf-8"
            with open(full, "rb") as f:
                data = f.read()
            self._send_bytes(200, data, ctype)

        def do_POST(self):
            path = self.path.split("?", 1)[0]
            if not path.startswith("/api/"):
                self._send_bytes(404, b'{"ok":false,"error":"Not found"}', "application/json; charset=utf-8")
                return
            method = path[len("/api/"):]
            fn = getattr(api, method, None)
            if fn is None or method.startswith("_") or not callable(fn):
                self._send_bytes(404, b'{"ok":false,"error":"Unknown method"}', "application/json; charset=utf-8")
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b"{}"
                payload = json.loads(raw.decode("utf-8")) if raw else {}
                args = payload.get("args", [])
                result = fn(*args)
                body = json.dumps(result, ensure_ascii=False).encode("utf-8")
                self._send_bytes(200, body, "application/json; charset=utf-8")
            except Exception as e:
                body = json.dumps({"ok": False, "error": f"{type(e).__name__}: {e}"}, ensure_ascii=False).encode("utf-8")
                self._send_bytes(200, body, "application/json; charset=utf-8")

    class Server(ThreadingHTTPServer):
        daemon_threads = True
        allow_reuse_address = True
        request_queue_size = 128

    return Server((host, port), Handler)
