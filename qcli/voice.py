"""Voice dictation: record from the microphone, transcribe locally with Whisper.

Audio never leaves the machine: recording uses PipeWire/ALSA/ffmpeg, transcription runs
faster-whisper on the CPU in its own environment (DATA/voice), offline after setup.
Recordings go to the private run folder and are deleted as soon as they are transcribed.
"""
import array
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time

from . import ui
from .config import DATA, REPO

VOICE = DATA / "voice"
VENV_PY = VOICE / "venv" / "bin" / "python"
MODELS = VOICE / "models"
WORKER = REPO / "qcli" / "voice_worker.py"
FASTER_WHISPER = "faster-whisper==1.2.1"
MAX_SECONDS = 300


class VoiceError(RuntimeError):
    pass


def installed():
    return VENV_PY.exists()


def setup(model="small"):
    """Create the voice environment and download a Whisper model (the only network use)."""
    VOICE.mkdir(parents=True, exist_ok=True)
    if not installed():
        uv = shutil.which("uv")
        print("Installing faster-whisper (local speech-to-text, ~400 MB)…")
        if uv:
            subprocess.run([uv, "venv", "-q", "--python", "3.12", str(VOICE / "venv")], check=True)
            subprocess.run([uv, "pip", "install", "-q", "--python", str(VENV_PY), FASTER_WHISPER], check=True)
        else:
            subprocess.run([sys.executable, "-m", "venv", str(VOICE / "venv")], check=True)
            subprocess.run([str(VENV_PY), "-m", "pip", "install", "-q", FASTER_WHISPER], check=True)
    print(f"Downloading the Whisper '{model}' model…")
    r = subprocess.run([str(VENV_PY), "-I", str(WORKER), model, str(MODELS), "--download"],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise VoiceError(r.stderr.strip().splitlines()[-1] if r.stderr.strip() else "download failed")
    print(f"Voice is ready. Try /voice (or Ctrl-Space) in a chat, or: q --voice")


def _recorder(path):
    """A command that records 16 kHz mono 16-bit WAV to path until SIGINT."""
    fake = os.environ.get("QCLI_TEST_AUDIO")  # tests: stream a file in real time instead of the mic
    if fake:
        return ["ffmpeg", "-loglevel", "quiet", "-y", "-re", "-i", fake, "-ac", "1", "-ar", "16000",
                "-sample_fmt", "s16", str(path)]
    if shutil.which("pw-record"):
        return ["pw-record", "--rate", "16000", "--channels", "1", "--format", "s16", str(path)]
    if shutil.which("arecord"):
        return ["arecord", "-q", "-f", "S16_LE", "-r", "16000", "-c", "1", str(path)]
    if shutil.which("ffmpeg"):
        src = ["-f", "avfoundation", "-i", ":0"] if sys.platform == "darwin" else ["-f", "pulse", "-i", "default"]
        return ["ffmpeg", "-loglevel", "quiet", "-y", *src, "-ac", "1", "-ar", "16000", "-sample_fmt", "s16", str(path)]
    raise VoiceError("no recorder found: install pipewire (pw-record), alsa-utils (arecord) or ffmpeg")


def _level(path, last=6400):
    """Peak level (0..1) of the newest audio in the file being recorded."""
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            if size <= 44:
                return 0.0
            start = max(44, size - last)
            f.seek(start - (start % 2))
            data = f.read()
        samples = array.array("h", data[:len(data) - len(data) % 2])
        if not samples:
            return 0.0
        rms = (sum(s * s for s in samples) / len(samples)) ** 0.5
        return min(1.0, (rms / 32768) * 8)  # speech RMS is small; scale so normal talk fills ~half
    except (OSError, ValueError):
        return 0.0


BARS = " ▁▂▃▄▅▆▇█"


def record(path):
    """Record until Enter (or Ctrl-C to cancel). Returns seconds recorded, or None if cancelled."""
    proc = subprocess.Popen(_recorder(path), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
    done = threading.Event()
    t0 = time.time()
    history = [0.0] * 24

    def meter():
        while not done.wait(0.08):
            history.append(_level(path))
            del history[0]
            secs = time.time() - t0
            wave_ = "".join(BARS[min(len(BARS) - 1, int(v * (len(BARS) - 1) + 0.5))] for v in history)
            ui.write(f"\r\033[K{ui.ERR}●{ui.RESET} {secs // 60:.0f}:{secs % 60:04.1f} "
                     f"{ui.LOGO_CHEVRON}{wave_}{ui.RESET}  {ui.MUTED}Enter to stop · Ctrl-C to cancel{ui.RESET}")
            if secs > MAX_SECONDS:
                return

    threading.Thread(target=meter, daemon=True).start()
    cancelled = False
    try:
        tty = sys.stdin if sys.stdin.isatty() else open("/dev/tty")
        tty.readline()
    except KeyboardInterrupt:
        cancelled = True
    finally:
        done.set()
        proc.send_signal(signal.SIGINT)  # lets the recorder finish the WAV header
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            proc.kill()
        ui.write("\r\033[K")
        if sys.stdin.isatty():  # the Enter we just read moved the cursor down a line
            ui.write("\033[F\033[K")
    if cancelled:
        return None
    return time.time() - t0


class Transcriber:
    """A worker process that keeps the Whisper model loaded for the whole q session."""

    def __init__(self, model="small", language=None):
        if not installed():
            raise VoiceError("voice isn't set up yet. Run: q --voice-setup")
        self.model, self.language = model, language
        self.proc = None

    def _start(self):
        env = {**os.environ, "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1"}
        self.proc = subprocess.Popen([str(VENV_PY), "-I", str(WORKER), self.model, str(MODELS)],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     text=True, env=env, start_new_session=True)
        line = self.proc.stdout.readline()
        if not line:
            err = self.proc.stderr.read().strip().splitlines()
            msg = err[-1] if err else "the speech model failed to load"
            if "local_files_only" in msg or "offline" in msg.lower() or "find" in msg.lower():
                msg = f"the Whisper '{self.model}' model isn't downloaded. Run: q --voice-setup {self.model}"
            raise VoiceError(msg)

    def transcribe(self, wav):
        if not self.proc or self.proc.poll() is not None:
            self._start()
        self.proc.stdin.write(json.dumps({"wav": str(wav), "language": self.language}) + "\n")
        self.proc.stdin.flush()
        reply = json.loads(self.proc.stdout.readline() or '{"error": "the speech worker stopped"}')
        if "error" in reply:
            raise VoiceError(reply["error"])
        return reply["text"]

    def close(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()


def dictate(transcriber, rundir):
    """Record, transcribe, delete the recording. Returns the text, or None if cancelled/empty."""
    path = os.path.join(rundir, f"dictation-{time.time_ns()}.wav")
    try:
        secs = record(path)
        if secs is None:
            ui.note("(dictation cancelled)")
            return None
        if secs < 0.4:
            return None
        spin = ui.Spinner()
        spin.start("transcribing…", ui.LOGO_CHEVRON)
        try:
            text = transcriber.transcribe(path)
        finally:
            spin.stop()
        return text or None
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def to_wav(src, dst):
    """Convert any audio (e.g. a browser's webm/opus) to 16 kHz mono WAV with ffmpeg."""
    if not shutil.which("ffmpeg"):
        raise VoiceError("ffmpeg is needed to convert this audio")
    r = subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", str(src), "-ac", "1", "-ar", "16000",
                        "-sample_fmt", "s16", str(dst)], capture_output=True, text=True)
    if r.returncode != 0:
        raise VoiceError(f"couldn't read the audio: {r.stderr.strip()[:200]}")
