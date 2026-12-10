"""Encrypted chat history (off unless you turn it on).

Each chat is one file in DATA/history, encrypted with gpg (AES-256, passphrase-based).
The passphrase is asked once per q run, kept only in memory, never cached by gpg-agent
and never written anywhere. Titles and dates live inside the encrypted files too, so
the folder shows nothing but timestamps.
"""
import getpass
import json
import os
import shutil
import subprocess
import time

from .config import DATA

HIST = DATA / "history"
CHECK = HIST / ".check.gpg"
GPG_BASE = ["--batch", "--yes", "--quiet", "--no-symkey-cache", "--pinentry-mode", "loopback",
            "--passphrase-fd"]


class HistoryError(RuntimeError):
    pass


def _gpg(args, passphrase, data):
    gpg = shutil.which("gpg")
    if not gpg:
        raise HistoryError("history needs gpg (GnuPG) installed")
    r_fd, w_fd = os.pipe()
    os.write(w_fd, passphrase.encode() + b"\n")
    os.close(w_fd)
    try:
        r = subprocess.run([gpg, *GPG_BASE, str(r_fd), *args], input=data, capture_output=True,
                           pass_fds=(r_fd,))
    finally:
        os.close(r_fd)
    if r.returncode != 0:
        raise HistoryError(r.stderr.decode(errors="replace").strip() or "gpg failed")
    return r.stdout


def encrypt(passphrase, data: bytes) -> bytes:
    return _gpg(["--symmetric", "--cipher-algo", "AES256", "--output", "-"], passphrase, data)


def decrypt(passphrase, blob: bytes) -> bytes:
    return _gpg(["--decrypt"], passphrase, blob)


class History:
    def __init__(self, enabled, ask=None):
        self.enabled = enabled
        self.passphrase = None
        self.path = None  # file for the current chat
        self.ask = ask or (lambda prompt: getpass.getpass(prompt))

    def unlock(self):
        """Ask for the passphrase (choose one the first time). Returns False if cancelled."""
        if self.passphrase:
            return True
        HIST.mkdir(parents=True, exist_ok=True, mode=0o700)
        if not CHECK.exists():
            p1 = self.ask("Choose a passphrase for your encrypted chat history: ")
            if not p1:
                return False
            if self.ask("Type it again: ") != p1:
                raise HistoryError("passphrases didn't match; history is off for this run")
            _write_private(CHECK, encrypt(p1, b"qcli"))
            self.passphrase = p1
            return True
        for _ in range(3):
            p = self.ask("History passphrase: ")
            if not p:
                return False
            try:
                if decrypt(p, CHECK.read_bytes()) == b"qcli":
                    self.passphrase = p
                    return True
            except HistoryError:
                pass
            print("wrong passphrase")
        return False

    def save(self, state):
        """state: dict with messages, model, effort, system. Saved after every turn."""
        if not self.enabled or not state.get("messages"):
            return
        if not self.unlock():
            self.enabled = False
            return
        if not self.path:
            self.path = HIST / time.strftime("%Y%m%d-%H%M%S.json.gpg")
        first = next((m["content"] for m in state["messages"] if m["role"] == "user"), "")
        state = {**state, "title": " ".join(str(first).split())[:80], "saved": time.time()}
        _write_private(self.path, encrypt(self.passphrase, json.dumps(state).encode()))

    def recent(self, n=15):
        if not self.unlock():
            return []
        out = []
        for f in sorted(HIST.glob("*.json.gpg"), reverse=True)[:n]:
            try:
                d = json.loads(decrypt(self.passphrase, f.read_bytes()))
                out.append((f, d))
            except (HistoryError, ValueError):
                continue
        return out

    def load(self, path):
        self.path = path
        return json.loads(decrypt(self.passphrase, path.read_bytes()))


def _write_private(path, data):
    tmp = path.with_suffix(path.suffix + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    os.replace(tmp, path)
