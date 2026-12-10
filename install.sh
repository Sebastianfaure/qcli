#!/bin/sh
# Install q on this machine: link the command, then download llama.cpp.
# Models are downloaded separately: q --pull small   (or tiny, or all) - each pull also tunes for your GPU
set -e
cd "$(dirname "$0")"
command -v python3 >/dev/null || { echo "python3 is required"; exit 1; }
mkdir -p "$HOME/.local/bin" "$HOME/.config/qcli/skills"
ln -sf "$PWD/q" "$HOME/.local/bin/q"
ln -sf "$PWD/q" "$HOME/.local/bin/qwen"
python3 ./q --setup
case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) echo "Add ~/.local/bin to your PATH.";; esac
echo "Done. Next: q --pull small   (5.6 GB)   then just run: q"
