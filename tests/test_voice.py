import json
import math
import os
import struct
import sys
import tempfile
import unittest
import wave
from pathlib import Path

import _setup  # noqa: F401
from qcli import voice

FAKE_WORKER = '''
import json, sys
print(json.dumps({"ready": True}), flush=True)
for line in sys.stdin:
    req = json.loads(line)
    if req["wav"].endswith("bad.wav"):
        print(json.dumps({"error": "unreadable"}), flush=True)
    else:
        print(json.dumps({"text": "hello from " + req["wav"].rsplit("/", 1)[-1], "language": "en"}), flush=True)
'''


def write_wav(path, amplitude, seconds=0.5):
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        n = int(16000 * seconds)
        w.writeframes(b"".join(struct.pack("<h", int(amplitude * math.sin(i / 8))) for i in range(n)))


class VoiceTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def test_level_silence_vs_speech(self):
        quiet, loud = os.path.join(self.dir, "q.wav"), os.path.join(self.dir, "l.wav")
        write_wav(quiet, 0)
        write_wav(loud, 12000)
        self.assertEqual(voice._level(quiet), 0.0)
        self.assertGreater(voice._level(loud), 0.5)
        self.assertEqual(voice._level(os.path.join(self.dir, "missing.wav")), 0.0)

    def test_transcriber_protocol(self):
        worker = Path(self.dir) / "worker.py"
        worker.write_text(FAKE_WORKER)
        old = voice.VENV_PY, voice.WORKER
        voice.VENV_PY, voice.WORKER = Path(sys.executable), worker
        try:
            t = voice.Transcriber("small")
            self.assertEqual(t.transcribe(Path(self.dir) / "one.wav"), "hello from one.wav")
            self.assertEqual(t.transcribe(Path(self.dir) / "two.wav"), "hello from two.wav")
            with self.assertRaises(voice.VoiceError):
                t.transcribe(Path(self.dir) / "bad.wav")
            t.close()
        finally:
            voice.VENV_PY, voice.WORKER = old

    def test_not_installed_message(self):
        old = voice.VENV_PY
        voice.VENV_PY = Path(self.dir) / "nope" / "python"
        try:
            with self.assertRaisesRegex(voice.VoiceError, "voice-setup"):
                voice.Transcriber()
        finally:
            voice.VENV_PY = old

    def test_test_audio_recorder(self):
        os.environ["QCLI_TEST_AUDIO"] = "/x.wav"
        try:
            self.assertEqual(voice._recorder("/out.wav")[0], "ffmpeg")
        finally:
            del os.environ["QCLI_TEST_AUDIO"]


if __name__ == "__main__":
    unittest.main()
