"""Compare actual benchmark evidence without silently approving incomplete runs."""
import json
import os
import pathlib

root=pathlib.Path("comparacao")
lines=["## Whisper Small atual x Medium experimental",
       "", "| Métrica | Small | Medium |","|---|---:|---:|"]
reports={}
problems=[]
for name in ("small","medium"):
    folder=root/("whisper-"+name)
    try:
        r=json.loads((folder/"benchmark.json").read_text())
        r["memory_mib"]=int((folder/"memory-peak.txt").read_text().strip())/1048576
        r["browser"]=json.loads((folder/"ditado"/"resultado.json").read_text())
        reports[name]=r
        if not r["passed"]: problems.append(f"{name}: inferência incompleta ou silêncio com texto.")
        if r["browser"].get("failure"): problems.append(f"{name}: "+r["browser"]["failure"])
        if (folder/"oom.txt").read_text().strip()!="false": problems.append(f"{name}: OOM.")
    except (OSError,ValueError,KeyError) as e:
        problems.append(f"{name}: evidência incompleta ({type(e).__name__}).")
if len(reports)==2:
    a,b=reports["small"],reports["medium"]
    for label,key,metric,fmt in [
        ("WER prévia","preview","wer",".1%"),
        ("WER final","final","wer",".1%"),
        ("Mediana prévia (s)","preview","median_s",".2f"),
        ("P95 prévia (s)","preview","p95_s",".2f"),
        ("Mediana final (s)","final","median_s",".2f"),
        ("P95 final (s)","final","p95_s",".2f"),
        ("Primeiro texto (ms)","browser","firstTextMs",".0f"),
    ]:
        x,y=a.get(key,{}).get(metric),b.get(key,{}).get(metric)
        lines.append(f"| {label} | {format(x,fmt) if x is not None else 'N/D'} | {format(y,fmt) if y is not None else 'N/D'} |")
    lines.append(f"| Pico de memória (MiB) | {a['memory_mib']:.0f} | {b['memory_mib']:.0f} |")
    if not a.get("preview") or not b.get("preview"):
        problems.append("Métricas de inferência ausentes.")
    else:
        if b["preview"]["wer"] >= a["preview"]["wer"] and b["final"]["wer"] >= a["final"]["wer"]:
            problems.append("Medium não reduziu WER em nenhum modo.")
        if b["preview"]["wer"] > a["preview"]["wer"] or b["final"]["wer"] > a["final"]["wer"]:
            problems.append("Medium regrediu WER em um dos modos.")
        if b["preview"]["p95_s"] > 6: problems.append("P95 de prévia acima de seis segundos.")
        if b["final"]["p95_s"] > 12: problems.append("P95 final acima de doze segundos.")
    if b["memory_mib"] >= 2048: problems.append("Medium atingiu o teto de 2 GiB.")
    first=b["browser"].get("firstTextMs")
    if first is None or first>6000: problems.append("Primeiro texto no navegador acima de seis segundos ou ausente.")
lines.extend(["","Corpus sintético; CPU limitada a 2 núcleos e RAM a 2 GiB por container. Não equivale a homologação na Vercel nem avaliação com falantes reais.",
              "", "Resultado: "+("NÃO APROVADO para substituir produção" if problems else "APROVADO no ambiente experimental, sem publicação.")])
lines.extend("- "+p for p in problems)
summary="\n".join(lines)+"\n"
print(summary)
if os.environ.get("GITHUB_STEP_SUMMARY"):
    with open(os.environ["GITHUB_STEP_SUMMARY"],"a") as f: f.write(summary)
pathlib.Path("comparacao/relatorio.md").write_text(summary)
raise SystemExit(1 if problems else 0)
