import argparse
import os
import shutil
import signal
import sys
import tempfile

from . import config, installer, mcp, skills, ui, __version__
from .chat import EFFORTS, Session
from .server import Server, sweep_stale
from .tools import Toolbox


def plural(n, word):
    return f"{n} {word}{'' if n == 1 else 's'}"


class App:
    def __init__(self, args, models, rundir):
        self.args, self.models, self.rundir = args, models, rundir
        self.key = args.model
        self.server = None

    def start_server(self, key):
        return Server(key, self.models[key], self.rundir, self.args.ctx, self.args.threads)

    def switch_model(self, key):
        if key not in self.models:
            raise ValueError(f"unknown model '{key}'. Known: {', '.join(sorted(self.models))}")
        if key == self.key:
            return
        ui.status(f"loading {key}…")
        new = self.start_server(key)
        try:
            secs = new.wait_ready()
        except BaseException:
            new.close()
            ui.clear_status()
            raise
        self.server.close()
        self.server, self.key = new, key
        self.session.server = new
        ui.clear_status()
        ui.note(f"switched to {key}: {self.models[key]['name']} (loaded in {secs:.1f}s)")


def main():
    st = config.settings()
    models = config.models()
    ap = argparse.ArgumentParser(
        prog="q", description="Private, local, uncensored Qwen. Nothing leaves this machine.",
        epilog="examples:  q   |   q -m tiny -e high   |   q \"question\"   |   cat file | q \"summarize\"")
    ap.add_argument("prompt", nargs="*", help="one-shot prompt; leave out for a chat")
    ap.add_argument("-m", "--model", choices=sorted(models), default=st["model"])
    ap.add_argument("-e", "--effort", choices=list(EFFORTS), default=st["effort"],
                    help="low = no thinking, medium/high = budgeted thinking, max = unlimited")
    ap.add_argument("-s", "--system", default=st["system"], help="system prompt")
    ap.add_argument("--think", action="store_true", default=st["show_thinking"], help="show reasoning")
    ap.add_argument("--no-tools", action="store_true", help="no skills or MCP servers this run")
    ap.add_argument("-c", "--ctx", type=int, default=st["ctx"], help="context size in tokens")
    ap.add_argument("-t", "--threads", type=int, default=st["threads"], help="CPU threads")
    ap.add_argument("--models", action="store_true", help="list models and which are downloaded")
    ap.add_argument("--setup", action="store_true", help="download llama.cpp for this machine")
    ap.add_argument("--pull", metavar="MODEL", help="download a model (or 'all')")
    ap.add_argument("--version", action="version", version=f"qcli {__version__}")
    a = ap.parse_args()

    if a.setup:
        return installer.setup_llama()
    if a.pull:
        return installer.pull(models, a.pull)
    if a.models:
        for k, m in sorted(models.items()):
            have = (config.DATA / "models" / m["file"]).exists()
            print(f"  {k:8} {'✓' if have else '·'} {m['name']}  ({m.get('size_gb', '?')} GB)")
        return
    if a.model not in models:
        sys.exit(f"unknown model '{a.model}'")

    prompt = " ".join(a.prompt)
    if not sys.stdin.isatty():
        piped = sys.stdin.read()
        prompt = f"{prompt}\n\n{piped}" if prompt else piped
    interactive = not prompt.strip()

    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, lambda *_: sys.exit(1))
    base = os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir()
    sweep_stale(base)
    rundir = tempfile.mkdtemp(prefix="qcli-", dir=base)  # mode 0700: only you can reach the socket
    with open(os.path.join(rundir, "owner"), "w") as f:
        f.write(str(os.getpid()))
    app = App(a, models, rundir)
    mcps = []
    try:
        app.server = app.start_server(a.model)
        found = {} if a.no_tools else skills.discover()

        mcp_report = []
        if not a.no_tools and config.mcp_servers():
            ui.status("starting MCP servers…")
            mcps = mcp.start_all(config.mcp_servers(), rundir,
                                 lambda n, ok, d: mcp_report.append((n, ok, d)))
            ui.clear_status()
        for name, ok, detail in mcp_report:
            if not ok:
                ui.err(f"mcp {name}: {detail}")

        if interactive:
            ui.status(f"loading {a.model} model…")
        secs = app.server.wait_ready()
        ui.clear_status()

        app.toolbox = Toolbox(found, mcps)
        app.session = Session(app.server, app.toolbox, a.effort, a.think, a.system,
                              st["max_tool_rounds"], stats=interactive)
        if interactive:
            m = models[a.model]
            ntools = sum(len(s.tools) for s in mcps)
            ui.banner([
                f"{ui.BOLD}q{ui.RESET}  {ui.DIM}private local qwen · v{__version__}{ui.RESET}",
                "",
                f"{ui.DIM}model {ui.RESET} {m['name']} {ui.DIM}(loaded in {secs:.1f}s){ui.RESET}",
                f"{ui.DIM}effort{ui.RESET} {a.effort}",
                f"{ui.DIM}skills{ui.RESET} {len(found)}   {ui.DIM}mcp{ui.RESET} {plural(len(mcps), 'server')}, {plural(ntools, 'tool')}",
                "",
                f"{ui.DIM}offline · no logs · no telemetry{ui.RESET}",
                f"{ui.DIM}/help for commands · Ctrl-C twice to quit{ui.RESET}",
            ])
            from .repl import Repl
            Repl(app).run()
        else:
            app.session.ask(prompt)
    except KeyboardInterrupt:
        print()
    except RuntimeError as e:
        ui.clear_status()
        ui.err(str(e))
        sys.exit(1)
    finally:
        if app.server:
            app.server.close()
        for s in mcps:
            s.close()
        shutil.rmtree(rundir, ignore_errors=True)
