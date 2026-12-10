"""Runs llama-server on a private UNIX socket (no TCP port) and talks HTTP over it.

Two ways to run it:
  * kept warm (default): a small background supervisor ("q-server") holds the model loaded
    and shuts it down after keep_warm_minutes without use. Its socket lives in
    $XDG_RUNTIME_DIR/qcli.daemon (mode 0700), so only your user can reach it.
  * per run (keep_warm_minutes = 0): the server lives exactly as long as this q process.
"""
import fcntl
import http.client
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

from .config import DATA, REPO, RUNTIME, binary
from . import hardware

PRIVATE_FLAGS = ["--offline", "--no-webui", "--no-webui-mcp-proxy", "--no-slots", "--jinja", "--no-warmup"]
DAEMON_DIR = RUNTIME / "qcli.daemon"


def set_process_name(name):
    """Show `name` instead of python3 in tmux, ps, top and terminal tabs (Linux)."""
    if sys.platform.startswith("linux"):
        try:
            import ctypes
            ctypes.CDLL("libc.so.6").prctl(15, name.encode()[:15] + b"\0", 0, 0, 0)  # PR_SET_NAME
        except Exception:
            pass


def die_with_parent():
    """preexec_fn: on Linux, have the kernel stop this child if its parent dies, even on SIGKILL."""
    if sys.platform.startswith("linux"):
        try:
            import ctypes
            ctypes.CDLL("libc.so.6").prctl(1, signal.SIGTERM)  # PR_SET_PDEATHSIG
        except Exception:
            pass


def pid_alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def sweep_stale(base):
    """Remove run dirs of q processes that died without cleaning up, and stop their servers."""
    for d in Path(base).glob("qcli-*"):
        try:
            owner = int((d / "owner").read_text())
        except (OSError, ValueError):
            continue
        if pid_alive(owner):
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
        self.sock_path = str(path)

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.sock_path)


def healthy(sock):
    try:
        c = UnixHTTPConnection(sock, timeout=2)
        c.request("GET", "/health")
        return c.getresponse().status == 200
    except OSError:
        return False


def get_json(sock, path):
    c = UnixHTTPConnection(sock, timeout=10)
    c.request("GET", path)
    return json.loads(c.getresponse().read())


def server_args(model, ctx=None, threads=None, placement=None):
    """Everything but --host. placement: device args (from q --tune) or None for the tuned ones."""
    path = DATA / "models" / model["file"]
    args = ["-m", str(path), "-c", str(ctx or model.get("ctx", 8192)), *PRIVATE_FLAGS]
    if placement is None:
        placement = hardware.tuned_args(model) or []
    args += placement
    if threads:
        args += ["-t", str(threads)]
    return args


def try_start(model, args_extra, ctx=None):
    """Used by q --tune: does the model start with these device args and the full context?"""
    import tempfile
    d = tempfile.mkdtemp(dir=RUNTIME, prefix="qcli-tune-")
    sock = os.path.join(d, "s.sock")
    p = subprocess.Popen([binary(), *server_args(model, ctx, placement=args_extra), "--host", sock],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                         preexec_fn=die_with_parent)
    try:
        t0 = time.time()
        while time.time() - t0 < 300:
            if p.poll() is not None:
                return False
            if healthy(sock):
                return True
            time.sleep(0.5)
        return False
    finally:
        p.terminate()
        try:
            p.wait(15)
        except subprocess.TimeoutExpired:
            p.kill()
        shutil.rmtree(d, ignore_errors=True)


class Connection:
    """What the chat needs from a server: a socket, its context size, and liveness."""
    sock = None
    key = None

    def n_ctx(self):
        try:
            return get_json(self.sock, "/props")["default_generation_settings"]["n_ctx"]
        except Exception:
            return None

    def touch(self):
        pass

    def ensure(self, status=None):
        """Make sure the server is up (a warm one may have gone idle). Returns load seconds or 0."""
        return 0

    def close(self):
        pass


class Server(Connection):
    """A server that lives exactly as long as this q process."""

    def __init__(self, key, model, rundir, ctx=None, threads=None):
        self.key, self.model = key, model
        if not (DATA / "models" / model["file"]).exists():
            raise RuntimeError(f"model '{key}' is not downloaded yet. Run: q --pull {key}")
        self.rundir, self.ctx, self.threads = rundir, ctx, threads
        self.sock = os.path.join(rundir, f"llama-{key}.sock")
        self.proc = None
        self.fell_back = False
        self._start(server_args(model, ctx, threads))

    def _start(self, args):
        if os.path.exists(self.sock):
            os.unlink(self.sock)
        self.log = open(os.path.join(self.rundir, f"llama-{self.key}.log"), "w+")
        self.proc = subprocess.Popen([binary(), *args, "--host", self.sock],
                                     stdout=self.log, stderr=subprocess.STDOUT,
                                     stdin=subprocess.DEVNULL, start_new_session=True,
                                     preexec_fn=die_with_parent)
        with open(os.path.join(self.rundir, "pids"), "a") as f:
            f.write(f"{self.proc.pid}\n")

    def wait_ready(self):
        t0 = time.time()
        while True:
            if self.proc.poll() is not None:
                self.log.seek(0)
                tail = "".join(self.log.readlines()[-15:])
                if not self.fell_back and hardware.tuned_args(self.model):
                    self.fell_back = True  # tuned GPU setup failed: fall back to the CPU once
                    self.log.close()
                    self._start(server_args(self.model, self.ctx, self.threads, hardware.CPU_ONLY))
                    hardware_note("the tuned GPU setup failed to start; using the CPU. Run: q --tune")
                    continue
                raise RuntimeError(f"llama-server exited while loading:\n{tail}")
            if healthy(self.sock):
                return time.time() - t0
            time.sleep(0.25)

    def close(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.log.close()


def hardware_note(msg):
    from . import ui
    ui.err(msg)


# ---------------------------------------------------------------- kept-warm servers

def _daemon_paths(key):
    d = DAEMON_DIR
    return {n: d / f"{key}.{n}" for n in ("sock", "json", "lock", "used", "log", "spec")}


class WarmServer(Connection):
    """Client side of a kept-warm server. Starts the supervisor if it isn't running."""

    def __init__(self, key, model, ctx=None, threads=None, idle_minutes=10):
        if not (DATA / "models" / model["file"]).exists():
            raise RuntimeError(f"model '{key}' is not downloaded yet. Run: q --pull {key}")
        self.key, self.model, self.idle = key, model, idle_minutes
        self.args = server_args(model, ctx, threads)
        self.cpu_args = server_args(model, ctx, threads, hardware.CPU_ONLY)
        self.p = _daemon_paths(key)
        self.sock = str(self.p["sock"])
        self._last_touch = 0

    def ensure(self, status=None):
        try:
            return self._ensure(status)
        except RuntimeError:
            if self.args == self.cpu_args or not hardware.tuned_args(self.model):
                raise
            hardware_note("the tuned GPU setup failed to start; using the CPU. Run: q --tune")
            self.args = self.cpu_args
            return self._ensure(status)

    def _ensure(self, status=None):
        if healthy(self.sock) and self._matches():
            self.touch(force=True)
            return 0
        t0 = time.time()
        DAEMON_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(DAEMON_DIR, 0o700)
        with open(self.p["lock"], "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            meta = self._meta()
            if meta and pid_alive(meta["pid"]) and meta["args"] == self.args:
                pass  # another q is starting the same server; just wait for it
            else:
                if meta and pid_alive(meta["pid"]):
                    _stop_pid(meta["pid"])  # running with other settings: replace it
                for k in ("sock", "json", "spec"):
                    self.p[k].unlink(missing_ok=True)
                self.p["spec"].write_text(json.dumps({"args": self.args, "idle": self.idle}))
                python = os.environ.get("QCLI_PYTHON") or sys.executable
                proc = subprocess.Popen(  # argv[0] "q-server" is what ps/top show for it
                    ["q-server", str(REPO / "qcli" / "__main__.py"), "--_daemon", self.key],
                    executable=python,
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    start_new_session=True)
                self.p["json"].write_text(json.dumps({"pid": proc.pid, "args": self.args,
                                                      "model": self.model["name"], "started": time.time()}))
        while not healthy(self.sock):
            meta = self._meta()
            if not meta or not pid_alive(meta["pid"]):
                log = self.p["log"].read_text(errors="replace") if self.p["log"].exists() else ""
                raise RuntimeError("the model server stopped while loading:\n" + "\n".join(log.splitlines()[-15:]))
            if status:
                status(time.time() - t0)
            time.sleep(0.25)
        self.touch(force=True)
        return time.time() - t0

    def _meta(self):
        try:
            return json.loads(self.p["json"].read_text())
        except (OSError, ValueError):
            return None

    def _matches(self):
        m = self._meta()
        return bool(m and m.get("args") == self.args)

    def touch(self, force=False):
        now = time.time()
        if force or now - self._last_touch > 20:
            self._last_touch = now
            try:
                self.p["used"].touch()
            except OSError:
                pass

    def stop(self):
        m = self._meta()
        if m and pid_alive(m["pid"]):
            _stop_pid(m["pid"])


def _stop_pid(pid, wait=10):
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    t0 = time.time()
    while pid_alive(pid) and time.time() - t0 < wait:
        time.sleep(0.1)


def running_daemons():
    out = []
    for meta_file in sorted(DAEMON_DIR.glob("*.json")) if DAEMON_DIR.exists() else []:
        try:
            m = json.loads(meta_file.read_text())
        except (OSError, ValueError):
            continue
        if pid_alive(m["pid"]):
            used = DAEMON_DIR / (meta_file.stem + ".used")
            idle = time.time() - used.stat().st_mtime if used.exists() else 0
            spec = DAEMON_DIR / (meta_file.stem + ".spec")
            limit = json.loads(spec.read_text()).get("idle", 10) if spec.exists() else 10
            out.append({"key": meta_file.stem, "pid": m["pid"], "model": m.get("model"),
                        "idle_s": idle, "stops_in_s": max(0, limit * 60 - idle)})
    return out


def stop_all():
    stopped = []
    for d in running_daemons():
        _stop_pid(d["pid"])
        stopped.append(d["key"])
    return stopped


def run_daemon(key):
    """The supervisor process (q --_daemon KEY). Holds llama-server until idle, then exits."""
    set_process_name("q-server")
    p = _daemon_paths(key)
    spec = json.loads(p["spec"].read_text())
    idle_s = spec.get("idle", 10) * 60
    log = open(p["log"], "w")
    proc = subprocess.Popen([binary(), *spec["args"], "--host", str(p["sock"])],
                            stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                            preexec_fn=die_with_parent)
    p["used"].touch()

    def cleanup(*_):
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(15)
            except subprocess.TimeoutExpired:
                proc.kill()
        log.close()
        try:
            meta = json.loads(p["json"].read_text())
            mine = meta.get("pid") == os.getpid()
        except (OSError, ValueError):
            mine = True
        if mine:  # don't delete the files of a replacement server
            for k in ("sock", "json", "used", "spec"):
                p[k].unlink(missing_ok=True)
        if proc.returncode in (0, -signal.SIGTERM, None) or not mine:
            p["log"].unlink(missing_ok=True)
        os._exit(0)

    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, cleanup)
    while True:
        try:
            proc.wait(timeout=10)
            break  # the server exited by itself (e.g. failed to load): keep the log for the client
        except subprocess.TimeoutExpired:
            pass
        try:
            if time.time() - p["used"].stat().st_mtime > idle_s:
                break
        except OSError:
            break
    if proc.returncode not in (None, 0):
        time.sleep(3)  # give the waiting client a moment to read the log
        log.close()
        for k in ("sock", "json", "spec", "used"):
            p[k].unlink(missing_ok=True)
        os._exit(1)
    cleanup()
