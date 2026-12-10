"""Speech-to-text worker. Runs inside the voice venv (it needs faster-whisper), never inside q.

Protocol: one JSON request per line on stdin, one JSON reply per line on stdout.
  {"wav": "/path/16k-mono.wav", "language": null}  ->  {"text": "...", "seconds": 1.2}
Started with HF_HUB_OFFLINE=1 by q, so after setup it cannot reach the network.
"""
import json
import sys
import time
import wave


def load_wav(path):
    import numpy as np
    with wave.open(path) as w:
        if w.getsampwidth() != 2:
            raise ValueError("expected 16-bit audio")
        data = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768
        if w.getnchannels() > 1:
            data = data.reshape(-1, w.getnchannels()).mean(axis=1)
        if w.getframerate() != 16000:
            raise ValueError("expected 16 kHz audio")
    return data


def main():
    model_name, models_dir = sys.argv[1], sys.argv[2]
    download = "--download" in sys.argv
    from faster_whisper import WhisperModel
    model = WhisperModel(model_name, device="cpu", compute_type="int8",
                         download_root=models_dir, local_files_only=not download)
    if download:
        print(json.dumps({"ready": True}), flush=True)
        return
    print(json.dumps({"ready": True}), flush=True)
    for line in sys.stdin:
        try:
            req = json.loads(line)
            t0 = time.time()
            segments, info = model.transcribe(load_wav(req["wav"]), language=req.get("language"),
                                              beam_size=1, vad_filter=True)
            text = " ".join(s.text.strip() for s in segments).strip()
            reply = {"text": text, "seconds": round(time.time() - t0, 2), "language": info.language}
        except Exception as e:  # report, keep serving
            reply = {"error": f"{type(e).__name__}: {e}"}
        print(json.dumps(reply), flush=True)


if __name__ == "__main__":
    main()
