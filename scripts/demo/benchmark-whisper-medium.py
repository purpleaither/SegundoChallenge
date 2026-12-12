"""Real HTTP inference, normalized WER, cold startup, warm latency and silence."""
import json
import math
import os
import pathlib
import re
import statistics
import sys
import time
import unicodedata
import urllib.request
import wave
import io

model_name, out_file = sys.argv[1:]
out = pathlib.Path(out_file)
out.parent.mkdir(parents=True,exist_ok=True)
corpus = pathlib.Path("whisper-corpus")
manifest = json.loads((corpus/"manifest.json").read_text())
base = os.environ.get("WHISPER_BENCHMARK_URL", "http://127.0.0.1:8002").rstrip("/")
assert base in ("http://127.0.0.1:8002", "https://segundochallenge-stt-live.vercel.app", "https://segundochallenge.vercel.app")
report = {"model":model_name,"rows":[],"passed":False}

def save():
    out.write_text(json.dumps(report,ensure_ascii=False,indent=2))

def words(text):
    return re.findall(r"\w+", unicodedata.normalize("NFC", text).casefold())

def edits(reference, hypothesis):
    a,b=words(reference),words(hypothesis)
    prev=list(range(len(b)+1))
    for i,x in enumerate(a,1):
        cur=[i]
        for j,y in enumerate(b,1):
            cur.append(min(cur[-1]+1,prev[j]+1,prev[j-1]+(x!=y)))
        prev=cur
    return prev[-1],len(a)

def call(path,audio=None):
    req=urllib.request.Request(base+path,data=audio,headers={"Content-Type":"audio/wav"} if audio is not None else {})
    start=time.monotonic()
    with urllib.request.urlopen(req,timeout=55) as response:
        assert response.status==200
        result=json.load(response)
    return result,time.monotonic()-start

started=time.monotonic()
save()
for attempt in range(90):
    try:
        health,_=call("/api/stt/health")
        break
    except (OSError,ValueError):
        time.sleep(1)
else:
    raise RuntimeError("Modelo nao ficou pronto")
report["startup_s"]=time.monotonic()-started
assert health["model"]==health["preview_model"]==model_name
save()
# Record the first request separately, then compare identical warmed workloads.
_,report["first_request_s"]=call("/api/stt?preview=true",(corpus/manifest[0]["file"]).read_bytes())
save()
for item in manifest:
    audio=(corpus/item["file"]).read_bytes()
    for mode,path in (("preview","/api/stt?preview=true"),("final","/api/stt")):
        response,seconds=call(path,audio)
        text=response["text"]
        distance,count=edits(item["text"],text)
        row={**item,"mode":mode,"hypothesis":text,"errors":distance,"words":count,"seconds":seconds}
        report["rows"].append(row)
        save()
        print(model_name,mode,item["file"],round(seconds,3),"s",text,flush=True)
# Verify that silence is not interpreted as speech.
buffer=io.BytesIO()
with wave.open(buffer,"wb") as w:
    w.setparams((1,2,16000,0,"NONE","not compressed"))
    w.writeframes(b"\0\0"*32000)
silence,_=call("/api/stt?preview=true",buffer.getvalue())
report["silence"]=silence["text"]
for mode in ("preview","final"):
    rows=[x for x in report["rows"] if x["mode"]==mode]
    latencies=sorted(x["seconds"] for x in rows)
    report[mode]={"wer":sum(x["errors"] for x in rows)/sum(x["words"] for x in rows),
                  "median_s":statistics.median(latencies),
                  "p95_s":latencies[math.ceil(0.95*len(latencies))-1],
                  "max_s":max(latencies)}
report["passed"]=not report["silence"].strip()
save()
assert report["passed"],"Silencio gerou texto"
