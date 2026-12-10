#!/usr/bin/env bash
# Launch q under its own name, so tmux, ps and terminal tabs show "q" instead of python3.
src="$0"
while [ -L "$src" ]; do
  dir="$(cd -P "$(dirname "$src")" && pwd)"
  src="$(readlink "$src")"
  case "$src" in /*) ;; *) src="$dir/$src" ;; esac
done
here="$(cd -P "$(dirname "$src")" && pwd)"
py="${QCLI_PYTHON:-$(command -v python3)}"
[ -n "$py" ] || { echo "q needs python3" >&2; exit 1; }
export QCLI_PYTHON="$py"   # the real interpreter, for starting the background model server
exec -a q "$py" "$here/qcli/__main__.py" "$@"
