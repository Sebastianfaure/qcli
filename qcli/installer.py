"""q --setup (llama.cpp) and q --pull (models). The only code in qcli that uses the network:
downloads come from github.com (llama.cpp releases) and huggingface.co (models), and every
file is checked against the sha256 pinned in llamacpp.json / models.json."""
import ctypes.util
import hashlib
import json
import platform
import shutil
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

from .config import DATA, REPO


def _platform():
    m = platform.machine().lower()
    arch = {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64", "arm64": "arm64"}.get(m, m)
    osname = {"linux": "linux", "darwin": "macos"}.get(sys.platform, sys.platform)
    return f"{osname}-{arch}"


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 22):
            h.update(chunk)
    return h.hexdigest()


def _download(url, dest, sha256=None):
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    have = part.stat().st_size if part.exists() else 0
    headers = {"User-Agent": "qcli"}
    if have:
        headers["Range"] = f"bytes={have}-"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers)) as r:
            if have and r.status != 206:
                have = 0  # server ignored the range: start over
            total = have + int(r.headers.get("Content-Length") or 0)
            done, t0, last = have, time.time(), 0.0
            with open(part, "ab" if have else "wb") as f:
                while chunk := r.read(1 << 20):
                    f.write(chunk)
                    done += len(chunk)
                    now = time.time()
                    if now - last > 0.5:
                        last = now
                        rate = (done - have) / max(now - t0, 1e-6) / 1e6
                        pct = f"{100 * done / total:5.1f}%" if total else ""
                        sys.stderr.write(f"\r  {done / 1e9:6.2f} / {total / 1e9:.2f} GB {pct}  {rate:5.1f} MB/s ")
                        sys.stderr.flush()
            sys.stderr.write("\n")
    except urllib.error.HTTPError as e:
        if e.code != 416:  # 416 = we already have the whole file
            raise
    if sha256:
        sys.stderr.write("  verifying checksum… ")
        sys.stderr.flush()
        got = _sha256(part)
        if got != sha256:
            part.unlink()
            sys.exit(f"\nchecksum mismatch for {dest.name} (got {got}); deleted it, try again")
        sys.stderr.write("ok\n")
    part.rename(dest)


def setup_llama():
    info = json.loads((REPO / "llamacpp.json").read_text())
    plat = _platform()
    if plat.startswith("linux") and ctypes.util.find_library("vulkan"):
        plat += "-vulkan"  # GPU build (also runs on the CPU); macOS builds include Metal already
    asset = info["assets"].get(plat) or info["assets"].get(plat.replace("-vulkan", ""))
    bindir = DATA / "bin"
    version_file = bindir / "VERSION"
    wanted = f"{info['version']} {plat}"
    if version_file.exists() and version_file.read_text().strip() in (wanted, info["version"] + " " + plat):
        print(f"llama.cpp {wanted} is already installed in {bindir}")
        return
    if not asset:
        sys.exit(f"No pinned llama.cpp build for {plat}. Install llama.cpp yourself "
                 "(q uses llama-server from your PATH).")
    url = f"https://github.com/ggml-org/llama.cpp/releases/download/{info['version']}/{asset['file']}"
    print(f"Downloading llama.cpp {info['version']} for {plat}")
    DATA.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=DATA) as tmp:
        tgz = Path(tmp) / asset["file"]
        _download(url, tgz, asset["sha256"])
        out = Path(tmp) / "x"
        with tarfile.open(tgz) as t:
            if hasattr(tarfile, "data_filter"):
                t.extractall(out, filter="data")
            else:
                t.extractall(out)
        entries = list(out.iterdir())
        top = entries[0] if len(entries) == 1 and entries[0].is_dir() else out
        if bindir.exists():
            shutil.rmtree(bindir)
        shutil.move(str(top), str(bindir))
    version_file.write_text(wanted + "\n")
    print(f"Installed to {bindir}")
    print("If you already have models, run: q --tune   (finds the fastest CPU/GPU setup)")


def pull(models, which):
    keys = sorted(models) if which == "all" else [which]
    for key in keys:
        if key not in models:
            sys.exit(f"unknown model '{key}'. Known: {', '.join(sorted(models))}, all")
        m = models[key]
        dest = DATA / "models" / m["file"]
        if dest.exists():
            print(f"{key}: already downloaded ({dest.name})")
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        free = shutil.disk_usage(dest.parent).free / 1e9
        need = m.get("size_gb", 0)
        if need and free < need + 2:
            sys.exit(f"{key}: needs {need} GB but only {free:.0f} GB is free")
        print(f"{key}: {m['name']} ({need} GB)")
        _download(f"https://huggingface.co/{m['repo']}/resolve/main/{m['file']}", dest, m.get("sha256"))
