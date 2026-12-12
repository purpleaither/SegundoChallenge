"""Compare genuine Whisper inference with the same synthetic audio on both deployments."""
import json
import os
import pathlib
import re
import statistics
import subprocess
import sys
import tempfile
import time

baseline, candidate, audio_path, short_path = sys.argv[1:]
report = {}
out = pathlib.Path("evidencias-stt-live")
out.mkdir(exist_ok=True)
def save():
    (out / "comparacao.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))

def call(base, route, audio=None):
    with tempfile.TemporaryDirectory() as tmp:
        body = pathlib.Path(tmp) / "body"
        headers = pathlib.Path(tmp) / "headers"
        cmd = ["vercel", "curl", route, "--deployment", base, "--scope",
               os.environ["VERCEL_SCOPE"], "--token", os.environ["VERCEL_TOKEN"],
               "--silent", "--show-error", "--max-time", "45", "-o", str(body),
               "-D", str(headers), "-w", "%{http_code}"]
        if audio:
            cmd += ["-X", "POST", "-H", "Content-Type: audio/wav", "--data-binary", "@"+audio]
        started = time.monotonic()
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=70)
        elapsed = time.monotonic()-started
        statuses = re.findall(r"^HTTP/\S+\s+([1-5]\d{2})(?:\s|$)", headers.read_text(errors="replace") if headers.exists() else "", re.MULTILINE)
        status = int(statuses[-1]) if statuses else int(result.stdout.strip()) if result.stdout.strip().isdigit() else 0
        print(base, route, "HTTP",status, round(elapsed,3), "s",flush=True)
        if result.returncode or status!=200:
            raise RuntimeError(f"Falha HTTP {status} em {route}")
        return json.loads(body.read_bytes()),round(elapsed,3)

for name,base in (("atual",baseline),("candidato",candidate)):
    rows=[]
    report[name]=rows
    health, elapsed=call(base,"/api/stt/health")
    assert health["model"]==health["preview_model"]=="small"
    for kind,route,audio in (
            ("preview_curto","/api/stt?preview=true",short_path),
            ("preview_completo","/api/stt?preview=true",audio_path),
            ("final","/api/stt",audio_path),
            ("preview_curto","/api/stt?preview=true",short_path),
            ("preview_completo","/api/stt?preview=true",audio_path)):
        body,elapsed=call(base,route,audio)
        text=body["text"].strip()
        rows.append({"tipo":kind,"segundos":elapsed,"texto":text})
        save()
        print(name,kind,text,flush=True)
        if kind!="preview_curto":
            normalized=text.lower()
            assert "tarifa" in normalized and "energia" in normalized, "Termos essenciais não reconhecidos."
        if name=="candidato":
            assert elapsed<=6, "Latência por requisição superior a seis segundos."
            if kind=="preview_curto":
                assert text, "Prévia curta vazia em áudio falado."
    report[name+"_mediana_previa_s"]=statistics.median(x["segundos"] for x in rows if x["tipo"].startswith("preview"))
    save()

print("Mediana anterior:",report["atual_mediana_previa_s"],"s; candidata:",report["candidato_mediana_previa_s"],"s",flush=True)
# Ensure improvement without selecting a slower candidate based on noisy single requests.
assert report["candidato_mediana_previa_s"] <= report["atual_mediana_previa_s"]+0.3, "Candidato ficou mais lento."
print("Candidato aprovado.",flush=True)
