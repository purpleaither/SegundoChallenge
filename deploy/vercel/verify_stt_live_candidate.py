"""Validate the actual Whisper model locally and on its isolated public domain."""
import json
import pathlib
import statistics
import sys
import time
import urllib.request

mode, audio_path, short_path = sys.argv[1:]
full = pathlib.Path(audio_path).read_bytes()
short = pathlib.Path(short_path).read_bytes()
out = pathlib.Path("evidencias-stt-live")
out.mkdir(exist_ok=True)
rows = []

def save():
    samples = [r["segundos"] for r in rows if r["tipo"] != "final"]
    (out / (mode + ".json")).write_text(json.dumps(
        {"rows":rows,"median":statistics.median(samples) if samples else None},
        ensure_ascii=False,indent=2))

def exercise(call):
    health, _ = call("/api/stt/health")
    assert health["model"] == health["preview_model"] == "small"
    for kind, path, audio in [
        ("curto", "/api/stt?preview=true", short),
        ("completo", "/api/stt?preview=true", full),
        ("final", "/api/stt", full),
        ("curto", "/api/stt?preview=true", short),
        ("completo", "/api/stt?preview=true", full),
    ]:
        body, elapsed = call(path, audio)
        text = body["text"].strip()
        rows.append({"tipo":kind,"segundos":elapsed,"texto":text})
        save()
        print(mode,kind,round(elapsed,3),"s:",text,flush=True)
        if kind == "curto":
            assert text,"Previa vazia"
        else:
            assert "tarifa" in text.lower() and "energia" in text.lower(),"Termos essenciais ausentes"
        if mode != "anterior":
            assert elapsed <= 6,"Latencia acima de 6 segundos"
    median = statistics.median(r["segundos"] for r in rows if r["tipo"] != "final")
    print(mode,"mediana",median,flush=True)
    if mode == "publicado":
        baseline = json.loads((out/"anterior.json").read_text())
        assert median <= baseline["median"]+0.3,"Mediana pior que a anterior"

if mode == "local":
    sys.path.insert(0,str(pathlib.Path("rag").resolve()))
    from fastapi.testclient import TestClient
    from stt_service import app
    with TestClient(app) as client:
        def call(path,audio=None):
            start=time.monotonic()
            response=client.get(path) if audio is None else client.post(path,content=audio,headers={"Content-Type":"audio/wav"})
            assert response.status_code==200
            return response.json(),time.monotonic()-start
        exercise(call)
elif mode in ("anterior","publicado"):
    def call(path,audio=None):
        request=urllib.request.Request("https://segundochallenge-stt-live.vercel.app"+path,data=audio,headers={"Content-Type":"audio/wav"} if audio is not None else {})
        start=time.monotonic()
        with urllib.request.urlopen(request,timeout=45) as response:
            assert response.status==200
            result=json.load(response)
        return result,time.monotonic()-start
    exercise(call)
else:
    raise SystemExit("Modo invalido")
