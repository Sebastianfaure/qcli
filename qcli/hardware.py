"""Find what llama.cpp can run on (CPU, each GPU, GPUs together) and pick the fastest per model.

q --tune benchmarks each candidate with llama-bench, then confirms the winner really starts with
the model's full context (a GPU can have room for the weights but not the context). Results are
per device, in DATA/tune.json, so every machine gets its own settings.
"""
import json
import re
import subprocess
import sys
import time

from . import ui
from .config import DATA, binary, load_json

TUNE_FILE = DATA / "tune.json"
DEV_RE = re.compile(r"^\s*([A-Za-z]+\d+): (.+?) \((\d+) MiB, (\d+) MiB free\)")
CPU_ONLY = ["-dev", "none", "-ngl", "0"]


def short_name(name):
    """'Intel(R) Arc(tm) A370M Graphics (DG2)' -> 'Arc A370M'."""
    name = re.sub(r"\((R|TM|tm)\)|\([^)]*\)\s*$", "", name)
    name = re.sub(r"\b(Intel|NVIDIA|AMD|Graphics|GeForce)\b", "", name)
    return " ".join(name.split()) or name


def parse_devices(text):
    out = []
    for line in text.splitlines():
        m = DEV_RE.match(line)
        if m:
            out.append({"id": m[1], "name": short_name(m[2]), "total": int(m[3]), "free": int(m[4])})
    return out


def devices():
    try:
        r = subprocess.run([binary(), "--list-devices"], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired, RuntimeError):
        return []
    return parse_devices(r.stdout + r.stderr)


def candidates(model_mib, devs):
    """(label, server args) to try, CPU first."""
    out = [("CPU", list(CPU_ONLY))]
    need = model_mib * 1.1 + 600  # weights + context + compute buffers, roughly
    # Feasibility uses total memory: an integrated GPU's "free" is just free system RAM right
    # now, which swings a lot. Anything that doesn't really fit fails its benchmark anyway.
    for d in devs:
        if d["total"] >= need:
            out.append((d["name"], ["-dev", d["id"], "-ngl", "99"]))
    if len(devs) >= 2:
        ds = sorted(devs, key=lambda d: -d["free"])
        if sum(d["total"] for d in ds) >= need + 400:
            ids = ",".join(d["id"] for d in ds)
            names = " + ".join(d["name"] for d in ds)
            splits = {",".join(str(d["free"]) for d in ds)}       # by free memory
            if len(ds) == 2:
                splits.add("3,2")                                  # lean on the first GPU
            for ts in sorted(splits):
                out.append((f"{names} (split {ts.replace(',', ':')})",
                            ["-dev", ids, "-ngl", "99", "-ts", ts]))
    return out


def _bench_args(args):
    """llama-server style args -> llama-bench style (lists use / instead of ,)."""
    out, it = [], iter(args)
    for a in it:
        v = next(it)
        out += [a, v.replace(",", "/") if a in ("-dev", "-ts") else v]
    return out


def bench(model_path, args):
    cmd = [binary("llama-bench"), "-m", str(model_path), "-p", "256", "-n", "48", "-r", "1",
           "-o", "json", *_bench_args(args)]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        rows = json.loads(r.stdout[r.stdout.index("["):])
    except (ValueError, OSError, subprocess.TimeoutExpired, json.JSONDecodeError):
        return None
    pp = next((x["avg_ts"] for x in rows if x.get("n_prompt") and not x.get("n_gen")), None)
    tg = next((x["avg_ts"] for x in rows if x.get("n_gen") and not x.get("n_prompt")), None)
    return (pp, tg) if pp and tg else None


def score(pp, tg):
    """Seconds for a typical turn: read ~600 prompt tokens, write ~250."""
    return 600 / pp + 250 / tg


def load_tune():
    return load_json(TUNE_FILE, {})


def tuned_args(model):
    entry = load_tune().get(model["file"])
    return entry["args"] if entry else None


def tune(key, model, verify):
    """Benchmark every candidate for one model; verify(args) must return True if it starts."""
    path = DATA / "models" / model["file"]
    if not path.exists():
        ui.note(f"{key}: not downloaded, skipping")
        return None
    devs = devices()
    mib = path.stat().st_size / 2**20
    results = []
    print(f"{ui.BOLD}{key}{ui.RESET}: {model['name']}")
    for label, args in candidates(mib, devs):
        ui.status(f"  benchmarking on {label}…")
        t0 = time.time()
        r = bench(path, args)
        ui.clear_status()
        if not r:
            print(f"  {label:30} {ui.DIM}doesn't fit or failed{ui.RESET}")
            continue
        pp, tg = r
        results.append((score(pp, tg), label, args, pp, tg))
        print(f"  {label:30} read {pp:7.1f} tok/s   write {tg:5.1f} tok/s  {ui.DIM}({time.time() - t0:.0f}s){ui.RESET}")
    for s, label, args, pp, tg in sorted(results):
        ui.status(f"  checking {label} with the full context…")
        ok = verify(args)
        ui.clear_status()
        if ok:
            data = load_tune()
            data[model["file"]] = {"label": label, "args": args, "pp": round(pp, 1), "tg": round(tg, 1),
                                   "tuned": time.strftime("%Y-%m-%d")}
            TUNE_FILE.parent.mkdir(parents=True, exist_ok=True)
            TUNE_FILE.write_text(json.dumps(data, indent=2) + "\n")
            print(f"  {ui.GOOD}→ using {label}{ui.RESET}\n")
            return label
        print(f"  {label}: {ui.DIM}not enough memory for the full context, trying the next best{ui.RESET}")
    ui.err(f"  {key}: nothing worked; it will run on the CPU")
    return None


if __name__ == "__main__":  # debugging aid: python3 -m qcli.hardware
    json.dump(devices(), sys.stdout, indent=2)
