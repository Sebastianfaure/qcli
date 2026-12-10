"""Runs llama-server on a private UNIX socket (no TCP port) and talks HTTP over it."""
import http.client
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

from .config import DATA


def die_with_parent():
    """preexec_fn: on Linux, have the kernel stop this child if q dies, even on SIGKILL."""
    if sys.platform.startswith("linux"):
        try:
            import ctypes
            ctypes.CDLL("libc.so.6").prctl(1, signal.SIGTERM)  # PR_SET_PDEATHSIG
        except Exception:
            pass


def sweep_stale(base):
    """Remove run dirs of q processes that died without cleaning up, and stop their servers."""
    for d in Path(base).glob("qcli-*"):
        try:
            owner = int((d / "owner").read_text())
        except (OSError, ValueError):
            continue
        try:
            os.kill(owner, 0)
            continue  # that q is still running
        except ProcessLookupError:
            pass
        except PermissionError:
            continue
        for line in (d / "pids").read_text().split() if (d / "pids").exists() else []:
            try:
                cmd = subprocess.run(["ps", "-p", line, "-o", "command="],
                                     capture_output=True, text=True).stdout
                if str(d) in cmd:  # only a llama-server started for that run dir
                    os.kill(int(line), signal.SIGTERM)
            except (OSError, ValueError):
                pass
        shutil.rmtree(d, ignore_errors=True)


class UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, path, timeout=None):
        super().__init__("localhost", timeout=timeout)
        self.sock_path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.sock_path)


def server_binary():
    local = DATA / "bin" / "llama-server"
    if local.exists():
        return str(local)
    found = shutil.which("llama-server")
    if found:
        return found
    raise RuntimeError("llama-server not found. Run: q --setup")


class Server:
    def __init__(self, key, model, rundir, ctx=None, threads=None):
        self.key, self.model = key, model
        path = DATA / "models" / model["file"]
        if not path.exists():
            raise RuntimeError(f"model '{key}' is not downloaded yet. Run: q --pull {key}")
        self.sock = os.path.join(rundir, f"llama-{key}.sock")
        if os.path.exists(self.sock):
            os.unlink(self.sock)
        self.log = open(os.path.join(rundir, f"llama-{key}.log"), "w+")
        cmd = [server_binary(), "-m", str(path), "--host", self.sock,
               "-c", str(ctx or model.get("ctx", 8192)),
               "--offline", "--no-webui", "--no-webui-mcp-proxy", "--no-slots",
               "--jinja", "--no-warmup"]
        if threads:
            cmd += ["-t", str(threads)]
        self.proc = subprocess.Popen(cmd, stdout=self.log, stderr=subprocess.STDOUT,
                                     stdin=subprocess.DEVNULL, start_new_session=True,
                                     preexec_fn=die_with_parent)
        with open(os.path.join(rundir, "pids"), "a") as f:
            f.write(f"{self.proc.pid}\n")

    def wait_ready(self):
        t0 = time.time()
        while True:
            if self.proc.poll() is not None:
                self.log.seek(0)
                tail = "".join(self.log.readlines()[-15:])
                raise RuntimeError(f"llama-server exited while loading:\n{tail}")
            try:
                c = UnixHTTPConnection(self.sock, timeout=2)
                c.request("GET", "/health")
                if c.getresponse().status == 200:
                    return time.time() - t0
            except OSError:
                pass
            time.sleep(0.25)

    def close(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.log.close()
