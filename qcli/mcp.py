"""A minimal MCP client for local stdio servers (JSON-RPC 2.0, one message per line).

Only stdio servers are supported on purpose: they run as local processes you choose.
Whether a server itself goes online (e.g. a web-fetch server) is up to that server.
"""
import itertools
import json
import os
import queue
import re
import subprocess
import threading

from . import __version__
from .server import die_with_parent

PROTOCOL = "2025-06-18"


class Tool:
    def __init__(self, server, spec, auto):
        self.server = server
        self.name = spec["name"]
        self.qname = re.sub(r"[^A-Za-z0-9_-]", "_", f"{server.name}__{self.name}")[:64]
        self.description = (spec.get("description") or "").strip()[:1024]
        self.schema = spec.get("inputSchema") or {"type": "object", "properties": {}}
        self.auto = auto

    def call(self, args):
        return self.server.call(self.name, args)

    def preview(self, args):
        return None


class MCPServer:
    def __init__(self, name, cfg, rundir):
        self.name, self.cfg = name, cfg
        self.tools = []
        self._ids = itertools.count(1)
        self._replies = queue.Queue()
        self._lock = threading.Lock()
        log = open(os.path.join(rundir, f"mcp-{re.sub(r'[^A-Za-z0-9_-]', '_', name)}.log"), "w")
        self.proc = subprocess.Popen(
            [cfg["command"], *cfg.get("args", [])],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log,
            env={**os.environ, **cfg.get("env", {})}, cwd=cfg.get("cwd"),
            text=True, bufsize=1, start_new_session=True,
            preexec_fn=die_with_parent)
        threading.Thread(target=self._reader, daemon=True).start()

    def _send(self, msg):
        with self._lock:
            self.proc.stdin.write(json.dumps(msg) + "\n")
            self.proc.stdin.flush()

    def _reader(self):
        for line in self.proc.stdout:
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            if "method" in msg and "id" in msg:  # server->client request: we offer none
                self._send({"jsonrpc": "2.0", "id": msg["id"],
                            "error": {"code": -32601, "message": "not supported by qcli"}})
            elif "id" in msg:
                self._replies.put(msg)
        self._replies.put(None)  # process ended

    def request(self, method, params=None, timeout=60):
        rid = next(self._ids)
        self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}})
        while True:
            try:
                msg = self._replies.get(timeout=timeout)
            except queue.Empty:
                raise RuntimeError(f"{self.name}: no reply to {method} after {timeout}s")
            if msg is None:
                raise RuntimeError(f"{self.name}: server exited")
            if msg.get("id") == rid:
                if "error" in msg:
                    raise RuntimeError(f"{self.name}: {msg['error'].get('message')}")
                return msg.get("result", {})

    def start(self):
        self.request("initialize", {"protocolVersion": PROTOCOL, "capabilities": {},
                                    "clientInfo": {"name": "qcli", "version": __version__}})
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        auto = self.cfg.get("autoApprove", [])
        cursor = None
        while True:
            res = self.request("tools/list", {"cursor": cursor} if cursor else {})
            for spec in res.get("tools", []):
                self.tools.append(Tool(self, spec, auto == "*" or spec["name"] in auto))
            cursor = res.get("nextCursor")
            if not cursor:
                break

    def call(self, tool, args):
        res = self.request("tools/call", {"name": tool, "arguments": args},
                           timeout=self.cfg.get("timeout", 120))
        parts = []
        for item in res.get("content", []):
            if item.get("type") == "text":
                parts.append(item["text"])
            elif item.get("type") == "resource" and "text" in item.get("resource", {}):
                parts.append(item["resource"]["text"])
            else:
                parts.append(f"[{item.get('type')} content omitted]")
        if not parts and "structuredContent" in res:
            parts.append(json.dumps(res["structuredContent"], ensure_ascii=False))
        text = "\n".join(parts) or "(no output)"
        return ("error: " + text) if res.get("isError") else text

    def close(self):
        if self.proc.poll() is None:
            try:
                self.proc.stdin.close()
                self.proc.wait(3)
            except Exception:
                self.proc.terminate()


def start_all(configs, rundir, report):
    """Start every enabled server. report(name, ok, detail) is called for each."""
    servers = []
    for name, cfg in configs.items():
        if cfg.get("disabled"):
            continue
        try:
            s = MCPServer(name, cfg, rundir)
            s.start()
            servers.append(s)
            report(name, True, f"{len(s.tools)} tools")
        except Exception as e:  # a broken server shouldn't stop the chat
            report(name, False, str(e))
    return servers
