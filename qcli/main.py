import argparse
import os
import shutil
import signal
import subprocess
import sys
import tempfile

from . import attach, builtin, voice, config, hardware, installer, mcp, server, skills, ui, __version__
from .chat import EFFORTS, Session
from .history import History, HistoryError
from .tools import Toolbox
from .agents import Agents


def plural(n, word):
    return f"{n} {word}{'' if n == 1 else 's'}"


class App:
    def __init__(self, args, st, models, profiles, rundir):
        self.args, self.st, self.models, self.profiles, self.rundir = args, st, models, profiles, rundir
        self.key = None
        self.profile = None
        self.server = None
        self.session = None
        self.toolbox = None
        self.history = History(False)
        self.transcriber = None
        self.agents = None

    def dictate(self):
        if self.transcriber is None:
            self.transcriber = voice.Transcriber(self.st["voice_model"], self.st["voice_language"])
        return voice.dictate(self.transcriber, self.rundir)

    # -- servers
    def connect(self, key):
        m = self.models[key]
        if self.st["keep_warm_minutes"] and not self.args.cold:
            return server.WarmServer(key, m, self.args.ctx or self.st["ctx"],
                                     self.args.threads or self.st["threads"], self.st["keep_warm_minutes"])
        return server.Server(key, m, self.rundir, self.args.ctx or self.st["ctx"],
                             self.args.threads or self.st["threads"])

    def load(self, key, status=True):
        conn = self.connect(key)
        if isinstance(conn, server.Server):
            if status:
                ui.status(f"loading {key}…")
            secs = conn.wait_ready()
        else:
            secs = conn.ensure((lambda s: ui.status(f"loading {key}… {s:.0f}s")) if status else None)
        ui.clear_status()
        return conn, secs

    def switch_model(self, key):
        if key not in self.models:
            raise ValueError(f"unknown model '{key}'. Known: {', '.join(sorted(self.models))}")
        if key == self.key:
            return
        new, secs = self.load(key)
        old = self.server
        self.server, self.key = new, key
        self.session.server, self.session.n_ctx = new, None
        if isinstance(old, server.WarmServer):
            old.stop()  # free its memory now instead of after the idle timeout
        else:
            old.close()
        ui.note(f"switched to {key}: {self.models[key]['name']}"
                + (f" (loaded in {secs:.1f}s)" if secs else ""))

    # -- profiles
    def apply_profile(self, name, initial=False):
        if name not in self.profiles:
            raise ValueError(f"no profile '{name}'. Known: {', '.join(sorted(self.profiles)) or 'none'}")
        p = self.profiles[name]
        self.profile = name
        if not initial:
            s = self.session
            s.system = p.get("system", self.st["system"])
            s.effort = p.get("effort", self.st["effort"])
            s.show_thinking = p.get("show_thinking", s.show_thinking)
            self.toolbox.limit_skills(p.get("skills"))
            self.toolbox.enabled = p.get("tools", True)
            if p.get("model") and p["model"] != self.key:
                self.switch_model(p["model"])
            ui.note(f"profile: {name}  ({p.get('description', '')})")

    # -- history
    def state(self):
        s = self.session
        return {"model": self.key, "profile": self.profile, "effort": s.effort, "system": s.system,
                "messages": s.history}

    def restore(self, data):
        s = self.session
        s.history = data.get("messages", [])
        s.system = data.get("system", s.system)
        s.effort = data.get("effort", s.effort)
        s.ctx_used = 0

    def save_history(self):
        try:
            self.history.save(self.state())
        except HistoryError as e:
            ui.err(f"history: {e}")
            self.history.enabled = False


def build_parser(st, models):
    ap = argparse.ArgumentParser(
        prog="q", description="Private, local Qwen models on llama.cpp. Nothing leaves this machine.",
        epilog='examples:  q   |   q -e high   |   q "question"   |   cat file | q "summarize"   |   '
               'q -f a.py "explain"   |   q -p coder')
    ap.add_argument("prompt", nargs="*", help="one-shot prompt; leave out for a chat")
    ap.add_argument("-m", "--model", choices=sorted(models))
    ap.add_argument("-e", "--effort", choices=list(EFFORTS),
                    help="low = no thinking, medium/high = budgeted thinking, max = unlimited")
    ap.add_argument("-p", "--profile", help="use a profile (see /profile)")
    ap.add_argument("-s", "--system", help="system prompt")
    ap.add_argument("-f", "--file", action="append", help="attach a file or folder (repeatable)")
    ap.add_argument("--think", action="store_true", default=None, help="show reasoning")
    ap.add_argument("--no-tools", action="store_true", help="no tools, skills or MCP this run")
    ap.add_argument("--resume", action="store_true", help="continue a chat from your encrypted history")
    ap.add_argument("--voice", action="store_true", help="dictate the question (Enter stops recording)")
    ap.add_argument("--cold", action="store_true", help="don't keep the model loaded after this run")
    ap.add_argument("-c", "--ctx", type=int, help="context size in tokens")
    ap.add_argument("-t", "--threads", type=int, help="CPU threads")
    g = ap.add_argument_group("setup")
    g.add_argument("--models", action="store_true", help="list models and which are downloaded")
    g.add_argument("--setup", action="store_true", help="download llama.cpp for this machine")
    g.add_argument("--pull", metavar="MODEL", help="download a model (or 'all'), then tune it")
    g.add_argument("--tune", nargs="?", const="all", metavar="MODEL",
                   help="find the fastest CPU/GPU setup for each model on this machine")
    g.add_argument("--voice-setup", nargs="?", const="", metavar="MODEL",
                   help="install local speech-to-text (Whisper) for dictation")
    w = ap.add_argument_group("remote access (see README: Access from anywhere)")
    w.add_argument("--web", action="store_true", help="serve the private chat page for your phone and other devices")
    w.add_argument("--bind", action="append", metavar="ADDR",
                   help="address for --web (default 127.0.0.1); a WireGuard address also works")
    w.add_argument("--port", type=int, default=8765, help="port for --web (default 8765)")
    w.add_argument("--web-key", nargs="?", const="show", choices=["show", "new"],
                   help="show the key for the web page, or make a new one (signs every device out)")
    w.add_argument("--web-install", action="store_true",
                   help="keep the web page running in the background (systemd user service)")
    g.add_argument("--status", action="store_true", help="show models kept loaded in the background")
    g.add_argument("--stop", action="store_true", help="unload background models now")
    ap.add_argument("--version", action="version", version=f"qcli {__version__}")
    ap.add_argument("--_daemon", help=argparse.SUPPRESS)
    return ap


def run_tune(models, which):
    keys = sorted(k for k in models if (config.DATA / "models" / models[k]["file"]).exists()) \
        if which == "all" else [which]
    if not keys:
        sys.exit("no models downloaded yet. Run: q --pull small")
    devs = hardware.devices()
    gpus = ", ".join(f"{d['name']} ({d['free']} MiB free)" for d in devs) or "none found"
    print(f"GPUs: {gpus}\n")
    server.stop_all()  # benchmarks need the memory
    for k in keys:
        if k not in models:
            sys.exit(f"unknown model '{k}'")
        hardware.tune(k, models[k], lambda args, m=models[k]: server.try_start(m, args))


def main():
    server.set_process_name("q")
    st = config.settings()
    models = config.models()
    profiles = config.profiles()
    a = build_parser(st, models).parse_args()

    if a._daemon:
        return server.run_daemon(a._daemon)
    if a.setup:
        return installer.setup_llama()
    if a.pull:
        installer.pull(models, a.pull)
        print("\nTuning for this machine's hardware (one time, a few minutes)…\n")
        return run_tune(models, a.pull)
    if a.tune:
        return run_tune(models, a.tune)
    if a.voice_setup is not None:
        try:
            return voice.setup(a.voice_setup or st["voice_model"])
        except (voice.VoiceError, OSError, subprocess.CalledProcessError) as e:
            sys.exit(f"voice setup failed: {e}")
    if a.web_key:
        from . import web
        print(web.web_key(new=a.web_key == "new"))
        return
    if a.web_install:
        from . import remote
        return remote.install_service(a.bind or ["127.0.0.1"], a.port)
    if a.web:
        from . import web
        base = config.RUNTIME
        server.sweep_stale(base)
        rundir = tempfile.mkdtemp(prefix="qcli-", dir=base)
        with open(os.path.join(rundir, "owner"), "w") as f:
            f.write(str(os.getpid()))
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
        try:
            return web.serve(st, models, rundir, a.bind or ["127.0.0.1"], a.port)
        finally:
            shutil.rmtree(rundir, ignore_errors=True)
    if a.status:
        running = server.running_daemons()
        if not running:
            print("no models loaded in the background")
        for d in running:
            print(f"  {d['key']:8} {d['model']}  idle {d['idle_s'] / 60:.0f} min, "
                  f"unloads in {d['stops_in_s'] / 60:.0f} min")
        return
    if a.stop:
        stopped = server.stop_all()
        print(f"unloaded: {', '.join(stopped)}" if stopped else "nothing was loaded")
        return
    if a.models:
        tune = hardware.load_tune()
        for k, m in sorted(models.items()):
            have = (config.DATA / "models" / m["file"]).exists()
            where = tune.get(m["file"], {}).get("label", "CPU (run q --tune)") if have else ""
            print(f"  {k:8} {'✓' if have else '·'} {m['name']}  ({m.get('size_gb', '?')} GB)"
                  + (f"  → {where}" if where else ""))
        return

    # settings precedence: command line > profile > config.json > defaults
    prof = {}
    if a.profile:
        if a.profile not in profiles:
            sys.exit(f"no profile '{a.profile}'. Known: {', '.join(sorted(profiles)) or 'none'}")
        prof = profiles[a.profile]
    def pick(name, key=None):
        key = key or name
        for v in (getattr(a, name), prof.get(key), st.get(key)):
            if v is not None:
                return v
        return None

    model_key = pick("model")
    if model_key not in models:
        sys.exit(f"unknown model '{model_key}'. Known: {', '.join(sorted(models))}")

    prompt = " ".join(a.prompt)
    if not sys.stdin.isatty() and not a.resume:
        piped = sys.stdin.read()
        prompt = f"{prompt}\n\n{piped}" if prompt else piped
    interactive = not prompt.strip() and not a.voice

    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, lambda *_: sys.exit(1))
    base = config.RUNTIME
    server.sweep_stale(base)
    rundir = tempfile.mkdtemp(prefix="qcli-", dir=base)  # mode 0700: only you can reach the socket
    with open(os.path.join(rundir, "owner"), "w") as f:
        f.write(str(os.getpid()))
    app = App(a, st, models, profiles, rundir)
    mcps = []
    try:
        no_tools = a.no_tools or prof.get("tools") is False
        found = {} if no_tools else skills.discover()
        if not no_tools and config.mcp_servers():
            ui.status("starting MCP servers…")
            report = []
            mcps = mcp.start_all(config.mcp_servers(), rundir, lambda n, ok, d: report.append((n, ok, d)))
            ui.clear_status()
            for name, ok, detail in report:
                if not ok:
                    ui.err(f"mcp {name}: {detail}")
        builtins = builtin.tools(st["auto_approve"]) if st["builtin_tools"] and not no_tools else []

        app.server, secs = app.load(model_key, status=interactive)
        app.key = model_key
        app.toolbox = Toolbox(found, mcps, builtins)
        app.toolbox.limit_skills(prof.get("skills"))
        if st["agents"] and not no_tools:
            app.agents = Agents(lambda: app.server, app.toolbox, st["agent_effort"], st["max_tool_rounds"])
            app.toolbox.agents = app.agents
        app.session = Session(app.server, app.toolbox, pick("effort"), bool(pick("think", "show_thinking")),
                              pick("system") or "", st["max_tool_rounds"],
                              stats=ui.TTY, markdown=st["markdown"], auto_compact=st["auto_compact"],
                              on_turn=app.save_history if interactive else None)
        if a.profile:
            app.apply_profile(a.profile, initial=True)

        if a.voice:
            ui.note("speak your question…")
            spoken = app.dictate()
            if not spoken:
                return
            prompt = f"{prompt}\n\n{spoken}".strip() if prompt.strip() else spoken
            ui.user_block(prompt.splitlines())
        if not interactive:
            text, attached, skipped = attach.expand(prompt, a.file or [])
            for path, why in skipped:
                ui.note(f"📎 {path}: {why}", ui.WARN)
            app.session.ask(text)
            return

        app.history = History(st["history"] or a.resume)
        if a.resume and not resume_pick(app):
            return
        ui.set_title("q")
        m = models[model_key]
        tune = hardware.load_tune().get(m["file"], {}).get("label", "CPU")
        ntools = len(app.toolbox.index)
        loaded = f"loaded in {secs:.1f}s" if secs else "already loaded"
        ui.banner([
            f"{ui.BOLD}q{ui.RESET}  {ui.DIM}private local qwen · v{__version__}{ui.RESET}",
            "",
            f"{ui.MUTED}model  {ui.RESET} {m['name']}",
            f"{ui.MUTED}runs on{ui.RESET} {tune} {ui.MUTED}({loaded}){ui.RESET}",
            f"{ui.MUTED}effort {ui.RESET} {app.session.effort}"
            + (f"   {ui.MUTED}profile{ui.RESET} {a.profile}" if a.profile else ""),
            f"{ui.MUTED}tools  {ui.RESET} {plural(ntools, 'tool')}, {plural(len(app.toolbox.skills), 'skill')}, "
            f"{plural(len(mcps), 'MCP server')}",
            "",
            f"{ui.MUTED}offline · no telemetry · history {'encrypted' if app.history.enabled else 'off'}{ui.RESET}",
            f"{ui.MUTED}/help · Ctrl-Space to dictate · Ctrl-C twice to quit{ui.RESET}",
        ])
        from .repl import Repl
        Repl(app).run()
    except KeyboardInterrupt:
        ui.clear_status()
        print()
    except (RuntimeError, HistoryError, voice.VoiceError) as e:
        ui.clear_status()
        ui.err(str(e))
        sys.exit(1)
    finally:
        if app.agents:
            app.agents.stop_all()
        if app.transcriber:
            app.transcriber.close()
        if isinstance(app.server, server.Server):
            app.server.close()
        for s in mcps:
            s.close()
        shutil.rmtree(rundir, ignore_errors=True)


def resume_pick(app):
    chats = app.history.recent()
    if not chats:
        ui.note("no saved chats yet (turn history on in config.json, or /history on in a chat)")
        return False
    import datetime
    for i, (_, d) in enumerate(chats, 1):
        when = datetime.datetime.fromtimestamp(d.get("saved", 0)).strftime("%b %d %H:%M")
        n = sum(1 for m in d.get("messages", []) if m["role"] == "user")
        print(f"  {ui.ACCENT}{i:2}{ui.RESET}  {ui.MUTED}{when}{ui.RESET}  {d.get('title', '')[:60]}  "
              f"{ui.MUTED}({plural(n, 'message')}){ui.RESET}")
    choice = input("resume which? ").strip()
    if not choice.isdigit() or not 1 <= int(choice) <= len(chats):
        return False
    path, data = chats[int(choice) - 1]
    app.history.path = path
    app.restore(data)
    if data.get("model") in app.models and data["model"] != app.key:
        app.switch_model(data["model"])
    ui.note(f"resumed: {data.get('title', '')[:60]}")
    return True
