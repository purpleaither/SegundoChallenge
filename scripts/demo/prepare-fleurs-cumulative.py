"""Prepare a deterministic read-speech evaluation subset, without synthetic speech."""
import json
import pathlib
import subprocess
import hashlib
import pyarrow.parquet as pq

source = "https://huggingface.co/datasets/google/fleurs/resolve/c176a772dc5e1ced954fdd22af1a3bf5be2cbe6e/pt_br/test-00000-of-00001.parquet"
root = pathlib.Path("corpus-cumulativo")
root.mkdir(exist_ok=True)
parquet = root / "test.parquet"
subprocess.run(["curl","-fL","--retry","3","--max-time","300",source,"-o",str(parquet)],check=True)
manifest=[]
seen=set()
buckets={"short":0,"long":0}
for batch in pq.ParquetFile(parquet).iter_batches(batch_size=16,columns=["id","num_samples","audio","raw_transcription"]):
    for row in batch.to_pylist():
        seconds = row["num_samples"]/16000
        bucket = "short" if 3 <= seconds <= 6 else "long" if 8 <= seconds <= 14 else None
        reference=row["raw_transcription"].strip()
        if not bucket or buckets[bucket]>=4 or row["id"] in seen or not reference:
            continue
        i=len(manifest)
        raw=root/f"source-{i}.wav"
        raw.write_bytes(row["audio"]["bytes"])
        direct=root/f"direct-{i}.wav"
        microphone=root/f"mic-{i}.wav"
        subprocess.run(["ffmpeg","-loglevel","error","-y","-i",str(raw),"-ac","1","-ar","16000","-c:a","pcm_s16le",str(direct)],check=True)
        subprocess.run(["ffmpeg","-loglevel","error","-y","-i",str(raw),"-af","apad","-t","50","-ac","1","-ar","48000","-c:a","pcm_s16le",str(microphone)],check=True)
        raw.unlink()
        manifest.append({"id":row["id"],"reference":reference,"seconds":seconds,"bucket":bucket,"direct":direct.name,"microphone":microphone.name,"sha256":hashlib.sha256(direct.read_bytes()).hexdigest()})
        buckets[bucket]+=1
        seen.add(row["id"])
        if len(manifest)==8: break
    if len(manifest)==8: break
parquet.unlink()
assert buckets=={"short":4,"long":4},buckets
(root/"manifest.json").write_text(json.dumps({"source":source,"license":"CC BY 4.0","citation":"Conneau et al., FLEURS (2022), arXiv:2205.12446","samples":manifest},ensure_ascii=False,indent=2))
print("Eight human read-speech samples selected:",buckets)
