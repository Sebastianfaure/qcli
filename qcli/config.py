"""Paths and settings.

REPO    this git checkout (code, models.json, profiles.json, shared skills) - safe to sync
CONFIG  ~/.config/qcli: your private settings, mcp.json, personal skills/profiles - never committed
DATA    ~/.local/share/qcli: llama.cpp, models, tuning results, encrypted history - per device
"""
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
CONFIG = Path(os.environ.get("QCLI_CONFIG") or "~/.config/qcli").expanduser()
DATA = Path(os.environ.get("QCLI_DATA") or "~/.local/share/qcli").expanduser()
RUNTIME = Path(os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir())

DEFAULTS = {
    "model": "tiny",
    "effort": "medium",
    "system": "",
    "show_thinking": False,
    "ctx": None,
    "threads": None,
    "max_tool_rounds": 20,
    "keep_warm_minutes": 10,     # keep the model loaded between runs; 0 = load it every time
    "builtin_tools": True,       # read/search files, write/edit files, run shell commands
    "auto_approve": ["read_file", "list_dir", "search_files"],
    "history": False,            # save chats encrypted (gpg, passphrase asked once per run)
    "markdown": True,            # format answers in the terminal
    "auto_compact": True,        # summarize old messages when the context is nearly full
    "agents": True,              # helper agents: the delegate tool and /agent
    "agent_effort": "low",       # how hard helper agents think (low is fastest)
    "voice_model": "small",      # Whisper size for dictation: base (fastest), small, large-v3-turbo (best)
    "voice_language": None,      # e.g. "en"; None = detect automatically
}


def load_json(path, default):
    try:
        return json.loads(Path(path).read_text())
    except FileNotFoundError:
        return default
    except json.JSONDecodeError as e:
        sys.exit(f"{path}: invalid JSON: {e}")


def settings():
    return {**DEFAULTS, **load_json(CONFIG / "config.json", {})}


def models():
    m = load_json(REPO / "models.json", {})
    m.update(load_json(CONFIG / "models.json", {}))  # your own additions/overrides
    return m


def profiles():
    p = load_json(REPO / "profiles.json", {})
    p.update(load_json(CONFIG / "profiles.json", {}))
    return p


def mcp_servers():
    return load_json(CONFIG / "mcp.json", {}).get("mcpServers", {})


def binary(name="llama-server"):
    local = DATA / "bin" / name
    if local.exists():
        return str(local)
    found = shutil.which(name)
    if found:
        return found
    raise RuntimeError(f"{name} not found. Run: q --setup")
