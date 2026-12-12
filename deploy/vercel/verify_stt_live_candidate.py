"""Compare the currently published STT with the already-built protected candidate.

Use the authenticated Vercel API to issue a short-lived test credential for the
isolated STT project only. Revoke that exact credential before any promotion.
No personal data, no provider credentials in logs or artifacts.
"""
import json
import os
import pathlib
import secrets
import statistics
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

baseline, candidate, audio_path, short_path = sys.argv[1:]
assert baseline == "https://segundochallenge-stt-live.vercel.app"
assert candidate == "https://segundochallenge-stt-live-5yzg0e235-tcc-3.vercel.app"
assert os.environ["VERCEL_SCOPE"] == "tcc-3"
linked = json.loads(pathlib.Path(os.environ["STT_LINK_FILE"]).read_text())
project = linked["projectId"]
team = linked["orgId"]
assert project not in ("prj_cfkP2MDpyKW7MpEyZ19dM1311cK7", "prj_zHSlKFUqdhm16rbIcoTGRLF2mDJn")
query = "?" + urllib.parse.urlencode({"teamId": team})
report = {}
out = pathlib.Path("evidencias-stt-live")
out.mkdir(exist_ok=True)

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

opener = urllib.request.build_opener(NoRedirect())

def save():
    (out / "comparacao.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))

def api(path, payload=None):
    req = urllib.request.Request(
        "https://api.vercel.com" + path + query,
        headers={"Authorization": "Bearer " + os.environ["VERCEL_TOKEN"],
                 "Content-Type": "application/json"},
        data=json.dumps(payload).encode() if payload is not None else None,
        method="PATCH" if payload is not None else "GET")
    try:
        with opener.open(req, timeout=30) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        raise RuntimeError(f"API Vercel: HTTP {error.code} em {path}") from None

project_info = api("/v9/projects/" + project)
assert project_info["name"] == "segundochallenge-stt-live", "Projeto incorreto"
deployment = api("/v13/deployments/" + urllib.parse.urlparse(candidate).hostname)
assert deployment["projectId"] == project and deployment["readyState"] == "READY", "Candidato incorreto ou indisponível"
report["deployment"] = deployment["id"]
report["previous"] = project_info["targets"]["production"]["id"]
save()
endpoint = "/v1/projects/" + project + "/protection-bypass"

def call(base, route, audio=None, secret=None):
    headers = {"Content-Type": "audio/wav"} if audio else {}
    if secret:
        assert base == candidate
        headers["x-vercel-protection-bypass"] = secret
    data = pathlib.Path(audio).read_bytes() if audio else None
    req = urllib.request.Request(base + route, data=data, headers=headers)
    started = time.monotonic()
    try:
        with opener.open(req, timeout=45) as response:
            body = json.load(response)
            assert response.status == 200
    except urllib.error.HTTPError as error:
        location = urllib.parse.urlparse(error.headers.get("Location", ""))
        print(base, route, "HTTP", error.code, "redirect host", location.hostname or "(nenhum)", flush=True)
        raise RuntimeError(f"Falha HTTP {error.code} em {route}") from None
    elapsed = round(time.monotonic() - started, 3)
    print(base, route, "HTTP 200", elapsed, "s", flush=True)
    return body, elapsed

def exercise(name, base, secret=None):
    rows = []
    report[name] = rows
    health, elapsed = call(base, "/api/stt/health", secret=secret)
    assert health["model"] == health["preview_model"] == "small"
    for kind, route, audio in (
        ("preview_curto", "/api/stt?preview=true", short_path),
        ("preview_completo", "/api/stt?preview=true", audio_path),
        ("final", "/api/stt", audio_path),
        ("preview_curto", "/api/stt?preview=true", short_path),
        ("preview_completo", "/api/stt?preview=true", audio_path),
    ):
        body, elapsed = call(base, route, audio, secret)
        text = body["text"].strip()
        rows.append({"tipo": kind, "segundos": elapsed, "texto": text})
        save()
        print(name, kind, text, flush=True)
        if kind != "preview_curto":
            assert "tarifa" in text.lower() and "energia" in text.lower(), "Termos essenciais não reconhecidos."
        if name == "candidato":
            assert elapsed <= 6, "Latência por requisição superior a seis segundos."
            if kind == "preview_curto":
                assert text, "Prévia curta vazia em áudio falado."
    report[name + "_mediana_previa_s"] = statistics.median(x["segundos"] for x in rows if x["tipo"].startswith("preview"))
    save()

exercise("atual", baseline)
# Create an independent, cryptographically random automation secret. Never
# replace an existing secret or expose project metadata containing credentials.
temporary = secrets.token_hex(16)
print("::add-mask::" + temporary, flush=True)
created = False
try:
    api(endpoint, {"generate": {"secret": temporary, "note": "CI temporario validacao Whisper"}})
    created = True
    print("Credencial temporária criada para o projeto isolado.", flush=True)
    exercise("candidato", candidate, temporary)
finally:
    if created:
        api(endpoint, {"revoke": {"secret": temporary, "regenerate": False}})
        print("Credencial temporária revogada.", flush=True)

print("Mediana anterior:", report["atual_mediana_previa_s"], "s; candidata:", report["candidato_mediana_previa_s"], "s", flush=True)
assert report["candidato_mediana_previa_s"] <= report["atual_mediana_previa_s"] + 0.3, "Candidato ficou mais lento."
report["passed"] = True
save()
print("Candidato aprovado.", flush=True)
