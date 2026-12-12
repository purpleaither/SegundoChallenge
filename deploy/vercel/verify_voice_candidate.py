"""Validate genuine Piper, Whisper and chat inference before assigning production."""
import argparse
import json
import os
import pathlib
import re
import subprocess
import tempfile
import time
import urllib.parse
import wave

parser = argparse.ArgumentParser()
parser.add_argument("base")
parser.add_argument("--protected", action="store_true")
parser.add_argument("--chat-only", action="store_true")
parser.add_argument("--voice-only", action="store_true")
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

class HTTPFailure(RuntimeError):
    def __init__(self, status):
        self.status = status
        super().__init__(f"HTTP {status}")

with tempfile.TemporaryDirectory() as tmp:
    def call(path, *, data=None, content_type=None, timeout=180):
        result_path = pathlib.Path(tmp) / "response"
        header_path = pathlib.Path(tmp) / "headers"
        # Authenticated CLI requests preserve preview protection.
        if args.protected:
            cmd = ["vercel", "curl", path, "--deployment", base, "--scope",
                   os.environ["VERCEL_SCOPE"], "--token", os.environ["VERCEL_TOKEN"]]
        else:
            cmd = ["curl", base + path]
        cmd += ["--silent", "--show-error", "--connect-timeout", "15",
                "--max-time", str(timeout), "-o", str(result_path), "-D", str(header_path), "-w", "%{http_code}"]
        if data is not None:
            input_path = pathlib.Path(tmp) / "request"
            input_path.write_bytes(data)
            cmd += ["-X", "POST", "-H", "Content-Type: " + content_type,
                    "--data-binary", "@" + str(input_path)]
        started = time.monotonic()
        result_path.unlink(missing_ok=True)
        header_path.unlink(missing_ok=True)
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout + 30)
        except subprocess.TimeoutExpired:
            report["tests"].append({"path": path, "error": "timeout"})
            save()
            raise RuntimeError(f"Timeout em {parsed.hostname}{path}") from None
        elapsed = round(time.monotonic() - started, 3)
        match = re.search(r"(\d{3})\s*$", result.stdout)
        # Read the final response status from actual headers when available.
        # The authenticated CLI can format its output differently from raw curl.
        header_statuses = re.findall(r"^HTTP/\S+\s+([1-5]\d{2})(?:\s|$)",
                                    header_path.read_text(errors="replace") if header_path.exists() else "",
                                    re.MULTILINE)
        status = int(header_statuses[-1]) if header_statuses else (int(match.group(1)) if match else 0)
        item = {"path": path, "seconds": elapsed, "http_status": status, "curl_exit": result.returncode}
        report["tests"].append(item)
        save()
        print(path, "HTTP", status, elapsed, "s", "curl_exit", result.returncode, flush=True)
        if result.returncode or not 200 <= status < 300:
            # Only report known application error categories; never dump arbitrary
            # upstream details, credentials or full provider/runtime error bodies.
            if result_path.exists():
                try:
                    detail = json.loads(result_path.read_bytes()).get("detail", "")
                    for fragment, category in [
                        ("configuração do serviço", "llm_unconfigured"),
                        ("outra solicitação", "pipeline_busy"),
                        ("demorou mais", "pipeline_timeout"),
                        ("concluir a orientação", "pipeline_unavailable"),
                        ("Escreva uma pergunta", "invalid_question"),
                    ]:
                        if isinstance(detail, str) and fragment in detail:
                            item["category"] = category
                            print("Categoria:", category, flush=True)
                            break
                except (ValueError, AttributeError):
                    pass
            save()
            raise HTTPFailure(status)
        return result_path.read_bytes(), elapsed

    phrase = "Como solicitar a Tarifa Social de Energia?"
    if not args.chat_only:
        for path in ("/api/health", "/api/stt/health", "/api/tts/health"):
            body = json.loads(call(path)[0])
            assert body["status"] == "ok", f"{path}: indisponível"
            if path == "/api/stt/health":
                assert body.get("model") == body.get("preview_model") == "small", "Whisper não está usando small em ambos os modos."
                report["whisper"] = body
                save()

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
    if not args.voice_only:
        assistant = json.loads(call("/api/assistant/status")[0])
        report["assistant"] = {k: assistant.get(k) for k in ("mode", "provider", "configured")}
        save()
        print("Assistente configurado:", assistant.get("configured"), flush=True)
        assert assistant.get("configured") is True, "Provedor do chat não configurado."
        for attempt in range(2):
            try:
                body, _ = call("/api/orientar", data=json.dumps({"question":phrase}).encode(), content_type="application/json", timeout=180)
                answer = json.loads(body)
                assert answer.get("answer","").strip() and answer.get("status") != "erro_api" and answer.get("sources"), "Chat não retornou orientação com fontes."
                report["chat_status"] = answer.get("status")
                report["chat_sources"] = len(answer["sources"])
                break
            except HTTPFailure as failure:
                if attempt or failure.status not in (429, 500, 502, 503, 504):
                    raise
                print("Falha transitória no chat; uma nova tentativa.", flush=True)
                time.sleep(5)
    report["passed"] = True
    save()
    print("Validação concluída.", flush=True)
