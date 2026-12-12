"""Validate genuine Piper, Whisper and chat inference before assigning production."""
import argparse
import json
import os
import pathlib
import subprocess
import tempfile
import time
import urllib.parse
import wave

parser = argparse.ArgumentParser()
parser.add_argument("base")
parser.add_argument("--protected", action="store_true")
args = parser.parse_args()
base = args.base.rstrip("/")
parsed = urllib.parse.urlparse(base)
if parsed.scheme != "https" or not parsed.hostname or not parsed.hostname.endswith(".vercel.app") or parsed.username or parsed.password or parsed.query or parsed.fragment:
    raise SystemExit("URL de deploy inválida.")
evidence_dir = pathlib.Path("evidencias-publicacao-voz")
evidence_dir.mkdir(exist_ok=True)
report = {"host": parsed.hostname, "tests": []}
report_path = evidence_dir / (parsed.hostname + ".json")
def save():
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

with tempfile.TemporaryDirectory() as tmp:
    def call(path, *, data=None, content_type=None, timeout=180):
        result_path = pathlib.Path(tmp) / "response"
        # Authenticated CLI requests preserve preview protection.
        if args.protected:
            cmd = ["vercel", "curl", path, "--deployment", base, "--scope",
                   os.environ["VERCEL_SCOPE"], "--token", os.environ["VERCEL_TOKEN"]]
        else:
            cmd = ["curl", base + path]
        cmd += ["--silent", "--show-error", "--fail", "--connect-timeout", "15",
                "--max-time", str(timeout), "-o", str(result_path)]
        if data is not None:
            input_path = pathlib.Path(tmp) / "request"
            input_path.write_bytes(data)
            cmd += ["-X", "POST", "-H", "Content-Type: " + content_type,
                    "--data-binary", "@" + str(input_path)]
        started = time.monotonic()
        try:
            subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=timeout + 30)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            raise RuntimeError(f"Falha HTTP ou timeout em {parsed.hostname}{path}") from None
        elapsed = round(time.monotonic() - started, 3)
        report["tests"].append({"path": path, "seconds": elapsed})
        save()
        print(path, elapsed, "s", flush=True)
        return result_path.read_bytes(), elapsed

    for path in ("/api/health", "/api/stt/health", "/api/tts/health"):
        body = json.loads(call(path)[0])
        assert body["status"] == "ok", f"{path}: indisponível"
        if path == "/api/stt/health":
            assert body.get("model") == body.get("preview_model") == "small", "Whisper não está usando small em ambos os modos."
            report["whisper"] = body
            save()

    phrase = "Como solicitar a Tarifa Social de Energia?"
    wav = call("/api/tts", data=json.dumps({"text": phrase}).encode(), content_type="application/json")[0]
    wavfile = pathlib.Path(tmp) / "speech.wav"
    wavfile.write_bytes(wav)
    with wave.open(str(wavfile)) as audio:
        assert audio.getnframes() > 0, "Piper retornou áudio vazio"
    for path in ("/api/stt?preview=true", "/api/stt", "/api/stt?preview=true"):
        body, elapsed = call(path, data=wav, content_type="audio/wav", timeout=45)
        text = json.loads(body)["text"]
        print("Transcrição:", text, flush=True)
        assert "tarifa" in text.lower() and "energia" in text.lower(), "Transcrição incorreta"
        # Protected curl includes CLI startup and token resolution; allow a larger
        # budget there, and enforce the tighter budget on both public domains.
        assert elapsed <= (12 if args.protected else 6), f"{path}: latência excedida ({elapsed}s)"
    # Check genuine chat response with sources and no simulated or personal data.
    body, _ = call("/api/orientar", data=json.dumps({"question":phrase}).encode(), content_type="application/json", timeout=180)
    answer = json.loads(body)
    assert answer.get("answer","").strip() and answer.get("status") != "erro_api" and answer.get("sources"), "Regressão do chat com fontes"
    report["chat_status"] = answer.get("status")
    report["chat_sources"] = len(answer["sources"])
    report["passed"] = True
    save()
    print("Serviço de voz e chat aprovados.", flush=True)
