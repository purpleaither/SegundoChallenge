"""Generate reproducible synthetic Brazilian Portuguese test material only."""
import json
import pathlib
import subprocess
import urllib.request

out = pathlib.Path("whisper-corpus")
out.mkdir(exist_ok=True)
phrases = [
    ("Como solicitar a tarifa social de energia?", "piper", 145),
    ("Quero saber como atualizar meu cadastro único.", "piper", 145),
    ("Minha família precisa de ajuda para comprar alimentos.", "piper", 145),
    ("Onde encontro o centro de referência de assistência social?", "piper", 145),
    ("Preciso solicitar o benefício de prestação continuada.", "espeak", 140),
    ("Como conseguir atendimento gratuito no posto de saúde?", "espeak", 155),
    ("Meu cadastro está desatualizado e não consigo acessar o aplicativo.", "espeak", 165),
    ("Tenho uma dúvida sobre os documentos para receber o auxílio.", "espeak", 125),
]
manifest = []
for i, (text, engine, speed) in enumerate(phrases):
    raw = out / f"raw-{i}.wav"
    if engine == "piper":
        request = urllib.request.Request(
            "https://segundochallenge.vercel.app/api/tts",
            data=json.dumps({"text":text}).encode(),
            headers={"Content-Type":"application/json"})
        with urllib.request.urlopen(request, timeout=45) as response:
            raw.write_bytes(response.read())
    else:
        subprocess.run(["espeak-ng","-v","pt-br","-s",str(speed),"-w",str(raw),text], check=True)
    dest = out / f"audio-{i}.wav"
    subprocess.run(["ffmpeg","-loglevel","error","-y","-i",str(raw),
                    "-ac","1","-ar","16000","-c:a","pcm_s16le",str(dest)],check=True)
    raw.unlink()
    manifest.append({"file":dest.name,"text":text,"engine":engine,"speed":speed if engine=="espeak" else None})
# A controlled noisy copy, identical for both models.
noisy = out / "audio-noisy.wav"
subprocess.run(["ffmpeg","-loglevel","error","-y","-i",str(out/"audio-1.wav"),
                "-f","lavfi","-i","anoisesrc=color=pink:amplitude=0.025:seed=42",
                "-filter_complex","[0:a][1:a]amix=inputs=2:duration=first:normalize=0",
                "-ac","1","-ar","16000","-c:a","pcm_s16le",str(noisy)],check=True)
manifest.append({"file":noisy.name,"text":phrases[1][0],"engine":"piper+ruido"})
(out/"manifest.json").write_text(json.dumps(manifest,ensure_ascii=False,indent=2))
subprocess.run(["ffmpeg","-loglevel","error","-y","-i",str(out/"audio-0.wav"),
                "-af","apad","-t","30","-ac","1","-ar","48000","-c:a","pcm_s16le",
                str(out/"microfone.wav")],check=True)
print("Corpus:",len(manifest),"amostras, todas sinteticas.")
