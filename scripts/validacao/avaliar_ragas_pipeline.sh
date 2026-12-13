#!/usr/bin/env bash
set -euo pipefail
output=$1
samples="$output/ragas-input.jsonl"
if [[ ! -s "$samples" ]]; then
  printf '{"status":"not_run","reason":"Sem amostras de inferência real."}\n' > "$output/ragas-status.json"
  exit 2
fi
scratch=$(mktemp -d)
trap 'rm -rf "$scratch"; rm -f "$samples"' EXIT
if [[ "${RAGAS_JUDGE_MODE:-configurado}" == local ]]; then
  unset RAGAS_API_KEY RAGAS_BASE_URL
  judge=qwen2.5:3b
elif [[ -z "${RAGAS_API_KEY:-}" && -n "${GEMINI_API_KEY:-${GOOGLE_API_KEY:-}}" ]]; then
  export RAGAS_API_KEY="${GEMINI_API_KEY:-$GOOGLE_API_KEY}"
  export RAGAS_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai/
  judge=${RAGAS_JUDGE_MODEL:-gemini-3.5-flash-lite}
else
  judge=${RAGAS_JUDGE_MODEL:-qwen2.5:3b}
fi
evaluation_timeout=48m
if [[ -z "${RAGAS_API_KEY:-}" ]]; then
  evaluation_timeout=105m
  docker exec guia-qa-ollama ollama stop "${OLLAMA_EMBEDDING_MODEL:-bge-m3}"
  docker exec guia-qa-ollama ollama pull "$judge"
  curl -fsS "${OLLAMA_URL:?}/api/tags" | jq -er --arg model "$judge" \
    '.models[] | select(.name == $model) | .digest' > "$output/judge-version.txt"
  # Reserve contexto para a pergunta, os documentos e as instruções do RAGAS.
  printf 'FROM %s\nPARAMETER num_ctx 16384\n' "$judge" > "$output/judge.Modelfile"
  docker exec -i guia-qa-ollama sh -c 'cat > /tmp/guia-ragas.Modelfile' < "$output/judge.Modelfile"
  docker exec guia-qa-ollama ollama create guia-ragas-judge -f /tmp/guia-ragas.Modelfile
  judge=guia-ragas-judge
fi
set +e
RAGAS_REDACT_ERRORS=1 timeout --kill-after=10s "$evaluation_timeout" python Dados-RAG/RAG/avaliar_ragas.py avaliar \
  --amostras "$samples" --saida "$scratch" --juiz "$judge" --progresso "$output/ragas-progress.json"
status=$?
set -e
if (( status != 0 )) && [[ -z "${RAGAS_API_KEY:-}" ]]; then
  # O servidor reside no runner de teste e recebe apenas dados sintéticos e fontes públicas.
  docker logs --tail 120 guia-qa-ollama > "$output/judge-runtime.log" 2>&1 || true
fi
if [[ ! -f "$scratch/resumo.json" ]]; then
  if (( status == 124 || status == 137 )); then
    printf '{"status":"incomplete","reason":"O juiz atingiu o limite de tempo. Consulte ragas-progress.json."}\n' > "$output/ragas-status.json"
  else
    printf '{"status":"incomplete","reason":"O avaliador RAGAS terminou sem resumo final. Consulte ragas-progress.json."}\n' > "$output/ragas-status.json"
  fi
  exit 2
fi
cp "$scratch/resumo.json" "$output/ragas-summary.json"
python - "$output" "$scratch" "$status" <<'PY'
import json
from pathlib import Path
import statistics
import sys

output, scratch, status = Path(sys.argv[1]), Path(sys.argv[2]), int(sys.argv[3])
summary = json.loads((output / "ragas-summary.json").read_text())
comparison = json.loads((output / "report.json").read_text())
rows = [json.loads(line) for line in (scratch / "resultados.jsonl").read_text().splitlines()]
by_pattern = {}
for pattern in ("padrao", "rewoo", "reflexion", "auto"):
    matched = [row for row in rows if row["id"].endswith("-" + pattern)]
    metrics = {}
    for metric in summary["metricas"]:
        values = [row[metric] for row in matched if row[metric] is not None]
        metrics[metric] = {"mean": statistics.mean(values) if values else None, "evaluated": len(values)}
    by_pattern[pattern] = metrics
complete = summary["amostras"] == comparison["planned"] and all(
    bucket["avaliadas"] == comparison["planned"] for bucket in summary["metricas"].values()
)
threshold_ok = all(
    bucket["faithfulness"]["mean"] is not None and bucket["faithfulness"]["mean"] >= .90
    for bucket in by_pattern.values()
)
result = "passed" if not status and complete and threshold_ok else "failed" if complete else "incomplete"
(output / "ragas-status.json").write_text(json.dumps({
    "status": result, "by_pattern": by_pattern,
    "samples": summary["amostras"], "expected": comparison["planned"],
    "faithfulness_threshold": .90,
}, ensure_ascii=False, indent=2))
sys.exit({"passed": 0, "failed": 1, "incomplete": 2}[result])
PY
