"""Paths and settings.

REPO    this git checkout (code, models.json, shared skills) - safe to sync
CONFIG  ~/.config/qcli: your private settings, mcp.json, personal skills - never committed
DATA    ~/.local/share/qcli: llama.cpp binaries and model files - downloaded per device
"""
import json
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
CONFIG = Path(os.environ.get("QCLI_CONFIG") or "~/.config/qcli").expanduser()
DATA = Path(os.environ.get("QCLI_DATA") or "~/.local/share/qcli").expanduser()

DEFAULTS = {
    "model": "small",
    "effort": "medium",
    "system": "",
    "show_thinking": False,
    "ctx": None,
    "threads": None,
    "max_tool_rounds": 20,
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


def mcp_servers():
    return load_json(CONFIG / "mcp.json", {}).get("mcpServers", {})
