"""q --web: a private chat page for your phone or other devices.

It listens on 127.0.0.1 by default. Reach it from elsewhere only through your own private
network: `tailscale serve` (HTTPS inside your tailnet, never the public internet) or a
WireGuard address given with --bind. Every request needs your web key (a long random
secret in ~/.config/qcli/web.json); the page uses no outside resources, keeps chats only in
the open tab, and has no tools, so a browser can never run commands on this machine.
"""
import hashlib
import hmac
import http.server
import json
import os
import secrets
import shutil
import socketserver
import threading
import time
from http import HTTPStatus
from pathlib import Path
from urllib.parse import parse_qs

from . import config, server, voice
from .chat import EFFORTS
from .server import UnixHTTPConnection

STATIC = Path(__file__).parent / "webui"
KEY_FILE = config.CONFIG / "web.json"
COOKIE = "q_session"
MAX_BODY = 2 * 1024 * 1024        # chat requests
MAX_AUDIO = 25 * 1024 * 1024      # a few minutes of compressed audio
SESSION_DAYS = 30
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
         ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml", ".json": "application/manifest+json"}
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
       "connect-src 'self'; media-src 'self' blob:; manifest-src 'self'; form-action 'self'; "
       "base-uri 'none'; frame-ancestors 'none'")


def web_key(new=False):
    """The secret you type once on each device. Created on first use, mode 600."""
    if KEY_FILE.exists() and not new:
        return json.loads(KEY_FILE.read_text())["key"]
    KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
    key = secrets.token_urlsafe(24)
    fd = os.open(KEY_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({"key": key}, f)
    return key


def _session_value(key):
    # the cookie proves you knew the key without storing the key itself in the browser;
    # changing the key (q --web-key) signs every device out
    return hmac.new(key.encode(), b"q web session v1", hashlib.sha256).hexdigest()


class Backend:
    """Shared state: warm model servers, the Whisper worker, and one-at-a-time generation."""

    def __init__(self, st, models, rundir):
        self.st, self.models, self.rundir = st, models, rundir
        self.key = web_key()
        self.session = _session_value(self.key)
        self.servers = {}
        self.gen_lock = threading.Lock()   # one GPU: answers take turns
        self.voice_lock = threading.Lock()
        self.transcriber = None

    def available(self):
        return sorted(k for k, m in self.models.items() if (config.DATA / "models" / m["file"]).exists())

    def server_for(self, key):
        if key not in self.servers:
            m = self.models[key]
            self.servers[key] = server.WarmServer(key, m, self.st["ctx"], self.st["threads"],
                                                  max(self.st["keep_warm_minutes"], 1))
        return self.servers[key]

    def transcribe(self, audio, suffix):
        if not voice.installed():
            raise voice.VoiceError("voice isn't set up on this machine (q --voice-setup)")
        stamp = time.time_ns()
        src = Path(self.rundir) / f"web-{stamp}{suffix}"
        wav = Path(self.rundir) / f"web-{stamp}.wav"
        try:
            src.write_bytes(audio)
            voice.to_wav(src, wav)
            with self.voice_lock:
                if self.transcriber is None:
                    self.transcriber = voice.Transcriber(self.st["voice_model"], self.st["voice_language"])
                return self.transcriber.transcribe(wav)
        finally:
            for p in (src, wav):
                p.unlink(missing_ok=True)

    def close(self):
        if self.transcriber:
            self.transcriber.close()


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "q"
    sys_version = ""
    backend: Backend = None

    def log_message(self, *args):  # no access logs: nothing about your use is written down
        pass

    # ---------------------------------------------------------------- helpers
    def _headers(self, status, ctype=None, length=None, extra=()):
        self.send_response(status)
        if ctype:
            self.send_header("Content-Type", ctype)
        if length is not None:
            self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Permissions-Policy", "microphone=(self), camera=(), geolocation=()")
        for k, v in extra:
            self.send_header(k, v)
        self.end_headers()

    def _send(self, status, body=b"", ctype="text/plain; charset=utf-8", extra=()):
        if isinstance(body, str):
            body = body.encode()
        self._headers(status, ctype, len(body), extra)
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status, obj):
        self._send(status, json.dumps(obj), "application/json")

    def _authed(self):
        for part in self.headers.get("Cookie", "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == COOKIE and hmac.compare_digest(value, self.backend.session):
                return True
        return False

    def _secure(self):
        host = self.headers.get("Host", "").split(":")[0]
        return self.headers.get("X-Forwarded-Proto") == "https" or host.endswith(".ts.net")

    def _body(self, limit):
        n = int(self.headers.get("Content-Length") or 0)
        if n > limit:
            raise ValueError("too large")
        return self.rfile.read(n)

    def _static(self, name):
        path = (STATIC / name).resolve()
        if not path.is_file() or STATIC.resolve() not in path.parents:
            return self._send(HTTPStatus.NOT_FOUND, "not found")
        self._send(HTTPStatus.OK, path.read_bytes(), TYPES.get(path.suffix, "application/octet-stream"))

    # ---------------------------------------------------------------- routes
    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        path = self.path.split("?")[0]
        if path in ("/app.css", "/logo.svg", "/manifest.json", "/login.js"):
            return self._static(path[1:])
        if not self._authed():
            if path == "/":
                return self._static("login.html")
            return self._json(HTTPStatus.UNAUTHORIZED, {"error": "sign in first"})
        if path == "/":
            return self._static("index.html")
        if path == "/app.js":
            return self._static("app.js")
        if path == "/api/info":
            b = self.backend
            return self._json(HTTPStatus.OK, {
                "models": [{"key": k, "name": b.models[k]["name"]} for k in b.available()],
                "model": b.st["model"], "efforts": list(EFFORTS), "effort": b.st["effort"],
                "voice": voice.installed() and bool(shutil.which("ffmpeg"))})
        self._send(HTTPStatus.NOT_FOUND, "not found")

    def do_POST(self):
        path = self.path.split("?")[0]
        if path == "/login":
            return self._login()
        if not self._authed():
            return self._json(HTTPStatus.UNAUTHORIZED, {"error": "sign in first"})
        if self.headers.get("X-Q") != "1":  # only our own page sends this (blocks cross-site posts)
            return self._json(HTTPStatus.FORBIDDEN, {"error": "bad request"})
        if path == "/logout":
            return self._send(HTTPStatus.NO_CONTENT, extra=[("Set-Cookie", f"{COOKIE}=; Path=/; Max-Age=0")])
        if path == "/api/chat":
            return self._chat()
        if path == "/api/transcribe":
            return self._transcribe()
        self._send(HTTPStatus.NOT_FOUND, "not found")

    def _login(self):
        try:
            form = parse_qs(self._body(4096).decode())
        except (ValueError, UnicodeDecodeError):
            return self._send(HTTPStatus.BAD_REQUEST, "bad request")
        given = (form.get("key") or [""])[0].strip()
        if not hmac.compare_digest(given.encode(), self.backend.key.encode()):
            time.sleep(1.5)  # slow down guessing
            return self._send(HTTPStatus.SEE_OTHER, extra=[("Location", "/?wrong")])
        cookie = (f"{COOKIE}={self.backend.session}; Path=/; HttpOnly; SameSite=Strict; "
                  f"Max-Age={SESSION_DAYS * 86400}" + ("; Secure" if self._secure() else ""))
        self._send(HTTPStatus.SEE_OTHER, extra=[("Location", "/"), ("Set-Cookie", cookie)])

    def _transcribe(self):
        ctype = self.headers.get("Content-Type", "")
        suffix = ".mp4" if "mp4" in ctype else ".ogg" if "ogg" in ctype else ".webm"
        try:
            text = self.backend.transcribe(self._body(MAX_AUDIO), suffix)
        except ValueError:
            return self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "recording too long"})
        except voice.VoiceError as e:
            return self._json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": str(e)})
        self._json(HTTPStatus.OK, {"text": text})

    def _chat(self):
        b = self.backend
        try:
            req = json.loads(self._body(MAX_BODY))
            msgs = [{"role": m["role"], "content": str(m["content"])} for m in req["messages"]
                    if m.get("role") in ("user", "assistant")]
            model = req.get("model") or b.st["model"]
            effort = req.get("effort") or b.st["effort"]
            if model not in b.available() or effort not in EFFORTS or not msgs or msgs[-1]["role"] != "user":
                raise ValueError
        except (ValueError, KeyError, TypeError):
            return self._json(HTTPStatus.BAD_REQUEST, {"error": "bad request"})

        think, budget = EFFORTS[effort]
        system = b.st.get("system") or ""
        body = {"messages": ([{"role": "system", "content": system}] if system else []) + msgs,
                "stream": True, "stream_options": {"include_usage": True},
                "chat_template_kwargs": {"enable_thinking": think}}
        if think and budget > 0:
            body["thinking_budget_tokens"] = budget

        self._headers(HTTPStatus.OK, "application/x-ndjson")

        def emit(obj):
            self.wfile.write((json.dumps(obj) + "\n").encode())
            self.wfile.flush()

        t0 = time.time()
        conn = None
        try:
            if not b.gen_lock.acquire(blocking=False):
                emit({"type": "status", "text": "waiting for another answer to finish…"})
                b.gen_lock.acquire()
            try:
                srv = b.server_for(model)
                if not server.healthy(srv.sock):
                    emit({"type": "status", "text": "loading the model…"})
                srv.ensure()
                n_ctx = srv.n_ctx()
                conn = UnixHTTPConnection(srv.sock)
                conn.request("POST", "/v1/chat/completions", json.dumps(body), {"Content-Type": "application/json"})
                r = conn.getresponse()
                if r.status != 200:
                    detail = r.read().decode(errors="replace")
                    try:
                        detail = json.loads(detail)["error"]["message"]
                    except Exception:
                        pass
                    if "context" in detail.lower() or "exceed" in detail.lower():
                        detail = "this chat is too long for the model's memory. Start a new chat."
                    return emit({"type": "error", "text": detail[:300]})
                usage, timings, thought = None, None, 0
                for raw in r:
                    line = raw.decode(errors="replace").strip()
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    chunk = json.loads(data)
                    usage = chunk.get("usage") or usage
                    timings = chunk.get("timings") or timings
                    srv.touch()
                    for ch in chunk.get("choices") or []:
                        d = ch.get("delta") or {}
                        if d.get("reasoning_content"):
                            thought += 1
                            emit({"type": "think", "text": d["reasoning_content"]})
                        if d.get("content"):
                            emit({"type": "text", "text": d["content"]})
                used = (usage or {}).get("prompt_tokens", 0) + (usage or {}).get("completion_tokens", 0)
                emit({"type": "done", "secs": round(time.time() - t0, 1),
                      "tokens": (usage or {}).get("completion_tokens") or (timings or {}).get("predicted_n", 0),
                      "thought": thought, "tps": round((timings or {}).get("predicted_per_second", 0.0), 1),
                      "ctx": used, "n_ctx": n_ctx, "effort": effort, "model": model})
            finally:
                b.gen_lock.release()
        except (BrokenPipeError, ConnectionResetError):
            pass  # the page was closed or stopped: closing the model connection stops generation
        except Exception as e:  # report instead of dropping the stream
            try:
                emit({"type": "error", "text": f"{type(e).__name__}: {e}"[:300]})
            except OSError:
                pass
        finally:
            if conn:
                conn.close()


class ThreadingServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def serve(st, models, rundir, binds, port):
    import ipaddress
    for host in binds:
        ip = ipaddress.ip_address(host)
        if ip.is_unspecified or ip.is_global:
            raise SystemExit(f"refusing to listen on {host}: use 127.0.0.1, a Tailscale (100.x) or "
                             "WireGuard (private) address, so the page is never on the open internet")
    backend = Backend(st, models, rundir)
    Handler.backend = backend
    servers = [ThreadingServer((h, port), Handler) for h in binds]
    for s in servers[1:]:
        threading.Thread(target=s.serve_forever, daemon=True).start()
    where = ", ".join(f"http://{h}:{port}" for h in binds)
    print(f"q web is running on {where}")
    print(f"Your web key is saved in {KEY_FILE} (show it with: q --web-key)")
    print("Stop with Ctrl-C.", flush=True)
    try:
        servers[0].serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        backend.close()
        for s in servers:
            s.server_close()
