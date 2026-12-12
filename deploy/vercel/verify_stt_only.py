"""Real STT-only smoke test. No personal audio, no simulated inference."""
import json
import pathlib
import sys
import time
import urllib.request

base = sys.argv[1].rstrip("/")
wav = pathlib.Path(sys.argv[2]).read_bytes()

def call(path, body=None):
    request = urllib.request.Request(base + path, data=body,
        headers={"Content-Type": "audio/wav"} if body else {})
    started = time.monotonic()
    with urllib.request.urlopen(request, timeout=65) as response:
        assert response.status == 200
        result = json.load(response)
    elapsed = time.monotonic() - started
    print(path, "HTTP 200", round(elapsed, 2), "s", flush=True)
    return result, elapsed

health, _ = call("/api/stt/health")
assert health["status"] == "ok" and health["engine"] == "faster-whisper"
assert health["model"] == health["preview_model"] == "small"
for path in ("/api/stt?preview=true", "/api/stt", "/api/stt?preview=true"):
    result, elapsed = call(path, wav)
    text = result["text"].lower()
    assert "tarifa" in text and "energia" in text, "Transcrição incorreta"
    print(text, flush=True)
    assert elapsed <= 6, "Latência acima de seis segundos"
print("STT isolado aprovado.", flush=True)
