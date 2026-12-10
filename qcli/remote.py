"""Helpers for reaching q from other devices (see README: Access from anywhere)."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

from .config import REPO

UNIT = Path("~/.config/systemd/user/q-web.service").expanduser()


def install_service(binds, port):
    """Run `q --web` in the background as you, starting at login (and at boot with linger)."""
    if not shutil.which("systemctl"):
        sys.exit("systemd isn't available here: run `q --web` in a tmux session instead")
    python = os.environ.get("QCLI_PYTHON") or sys.executable
    args = " ".join(f"--bind {b}" for b in binds)
    UNIT.parent.mkdir(parents=True, exist_ok=True)
    UNIT.write_text(f"""[Unit]
Description=q private web chat
After=network-online.target

[Service]
Environment=QCLI_PYTHON={python}
ExecStart={REPO / "q"} --web {args} --port {port}
Restart=on-failure
RestartSec=5
NoNewPrivileges=yes

[Install]
WantedBy=default.target
""")
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "--user", "enable", "--now", "q-web.service"], check=True)
    subprocess.run(["systemctl", "--user", "restart", "q-web.service"], check=True)
    linger = subprocess.run(["loginctl", "enable-linger"], capture_output=True)
    print(f"q web runs in the background on {', '.join(binds)} port {port}.")
    print("It starts by itself " + ("at boot." if linger.returncode == 0 else "when you log in."))
    print("Stop it with: systemctl --user disable --now q-web")
