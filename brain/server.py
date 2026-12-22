#!/usr/bin/env python3
"""HTTP API of the brain service (see DESIGN.md)."""
import json
import logging
import os
import re
import secrets
import signal
import socket
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import callctl  # noqa: E402
import config  # noqa: E402
import db  # noqa: E402
import router  # noqa: E402

log = logging.getLogger("brain.server")
MAX_BODY = 64 * 1024


def short(s, n=200):
    s = str(s)
    return s if len(s) <= n else s[:n] + "..."


def call_me():
    """The user asked to be phoned (one-step iPhone Shortcut). Only ever dials CALL_TARGET: the request cannot
    name another number. Answers at once, before the phone rings."""
    try:
        answer = callctl.send("dial")
    except OSError as e:
        log.warning("call: voice-call service unreachable: %s", e)
        return 503, {"error": "call service unreachable", "reply": "Arama servisine ulaşamadım."}
    log.info("call: asked for by the user (%s)", answer)
    if answer == "ok":
        return 200, {"ok": True, "reply": "Arıyorum."}
    if answer == "busy":
        return 409, {"error": "already in a call", "reply": "Zaten bir arama var."}
    return 502, {"error": "call service refused", "reply": "Arama başlatılamadı."}


class Handler(BaseHTTPRequestHandler):
    server_version = "brain/1"

    def log_message(self, fmt, *args):  # never log headers/body; path only
        log.info("%s %s", self.address_string(), short(fmt % args))

    def _send(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _authed(self, body=None):
        h = self.headers.get("Authorization", "")
        alt = self.headers.get("X-Brain-Token", "")
        if not h and isinstance(body, dict) and isinstance(body.get("token"), str):
            # iOS Shortcuts did not send our headers, so the phone puts the token in the JSON body
            alt = body["token"]
        if not h and alt:
            h = "Bearer " + alt
        if not h.startswith("Bearer "):
            why = f"bad scheme {h[:7]!r}" if h else (
                f"no token (headers: {sorted(self.headers.keys())}, body keys: {sorted(body or {})})")
            log.warning("auth failed: %s", why)
            return False
        ok = secrets.compare_digest(h[7:].strip().encode(), self.server.token.encode())
        if not ok:
            log.warning("auth failed: token mismatch (got %d chars)", len(h[7:].strip()))
        return ok

    def _body(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return None, (400, "bad Content-Length")
        if n > MAX_BODY:
            return None, (413, "body too large")
        raw = self.rfile.read(n) if n else b""
        if not raw:
            return {}, None
        try:
            obj = json.loads(raw.decode("utf-8"))
        except ValueError:
            return None, (400, "bad JSON")
        if not isinstance(obj, dict):
            return None, (400, "JSON object expected")
        return obj, None

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/health":
            return self._send(200, {"ok": True})
        if not self._authed():
            return self._send(401, {"error": "unauthorized"})
        conn = db.connect()
        try:
            if path == "/jobs":
                return self._send(200, {"jobs": db.list_jobs(conn)})
            m = re.fullmatch(r"/jobs/(\d+)", path)
            if m:
                job = db.get_job(conn, int(m.group(1)))
                return self._send(200, job) if job else self._send(404, {"error": "not found"})
        finally:
            conn.close()
        self._send(404, {"error": "not found"})

    def do_POST(self):
        path = self.path.split("?")[0]
        body, err = self._body()
        if not self._authed(body):
            return self._send(401, {"error": "unauthorized"})
        if err:
            return self._send(err[0], {"error": err[1]})
        if path == "/talk":
            text = body.get("text")
            if not isinstance(text, str):
                return self._send(400, {"error": "text required"})
            cid = body.get("conversation_id")
            log.info("talk: %s", short(text) or "(silence)")
            out = router.handle_talk(text.strip(), cid if isinstance(cid, str) else None)
            return self._send(200, out)
        if path == "/call":
            return self._send(*call_me())
        m = re.fullmatch(r"/jobs/(\d+)/approve", path)
        if m:
            jid = int(m.group(1))
            conn = db.connect()
            try:
                job = db.get_job(conn, jid)
                if not job:
                    return self._send(404, {"error": "not found"})
                if not db.approve_job(conn, jid):
                    return self._send(409, {"error": f"job is {job['status']}, not ready"})
                return self._send(200, db.get_job(conn, jid))
            finally:
                conn.close()
        self._send(404, {"error": "not found"})


class Server(ThreadingHTTPServer):
    def server_bind(self):
        # At boot the service can be up before Tailscale has its address. IP_FREEBIND (Linux; 15, the socket module
        # only names it in newer Pythons) lets us listen on it already: requests arrive once the address exists.
        self.socket.setsockopt(socket.IPPROTO_IP, getattr(socket, "IP_FREEBIND", 15), 1)
        super().server_bind()


def make_server(bind=None):
    host, port = bind or config.bind()
    srv = Server((host, port), Handler)
    srv.daemon_threads = True
    srv.token = config.get_token()
    return srv


def main():
    logging.basicConfig(level=logging.INFO, stream=sys.stderr,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    srv = make_server()
    signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=srv.shutdown, daemon=True).start())
    log.info("listening on %s:%s", *srv.server_address[:2])
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
        log.info("stopped")


if __name__ == "__main__":
    main()
