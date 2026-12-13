#!/usr/bin/env bash
set -euo pipefail
output=$1
mkdir -p "$output"
export VECTOR_DB_PATH="${RUNNER_TEMP:?}/guia-vetor"
export CHROMA_LOCAL_PATH="$RUNNER_TEMP/guia-vetor-fallback"
export OLLAMA_URL=http://127.0.0.1:11434
docker run -d --name guia-qa-ollama -p 127.0.0.1:11434:11434 ollama/ollama:0.32.0 >/dev/null
for attempt in {1..40}; do
  if curl -fsS "$OLLAMA_URL/api/tags" >/dev/null 2>&1; then break; fi
  sleep 1
done
curl -fsS "$OLLAMA_URL/api/tags" >/dev/null
docker exec guia-qa-ollama ollama pull bge-m3
curl -fsS "$OLLAMA_URL/api/tags" | jq -er \
  '.models[] | select(.name == "bge-m3:latest") | .digest | select(. == "daec91ffb5dd0c27411bd71f29932917c49cf529a641d0168496c3a501e3062c")' \
  > "$output/embedding-version.txt"
python deploy/vercel/prepare_index.py
{
  printf 'VECTOR_DB_PATH=%s\n' "$VECTOR_DB_PATH"
  printf 'CHROMA_LOCAL_PATH=%s\n' "$CHROMA_LOCAL_PATH"
  printf 'OLLAMA_URL=%s\n' "$OLLAMA_URL"
} >> "${GITHUB_ENV:?}"
