#!/usr/bin/env bash
set -euo pipefail
output=$1
mkdir -p "$output"
export VECTOR_DB_PATH="${RUNNER_TEMP:?}/guia-vetor"
export CHROMA_LOCAL_PATH="$RUNNER_TEMP/guia-vetor-fallback"
export OLLAMA_URL=http://127.0.0.1:11434
export OLLAMA_EMBEDDING_MODEL=bge-m3
docker run -d --name guia-qa-ollama -p 127.0.0.1:11434:11434 \
  -e OLLAMA_NUM_PARALLEL=1 -e OLLAMA_MAX_LOADED_MODELS=1 -e OLLAMA_NO_CLOUD=1 \
  ollama/ollama:0.32.0 >/dev/null
for attempt in {1..40}; do
  if curl -fsS "$OLLAMA_URL/api/tags" >/dev/null 2>&1; then break; fi
  sleep 1
done
curl -fsS "$OLLAMA_URL/api/tags" >/dev/null
docker exec guia-qa-ollama ollama pull bge-m3
docker exec guia-qa-ollama cat /root/.ollama/models/manifests/registry.ollama.ai/library/bge-m3/latest | jq -er \
  '.layers[] | select(.mediaType == "application/vnd.ollama.image.model") | .digest | select(. == "sha256:daec91ffb5dd0c27411bd71f29932917c49cf529a641d0168496c3a501e3062c")' \
  > "$output/embedding-version.txt"
# Reindexa o corpus versionado no runner, com o mesmo processo usado pelo backend.
python Back-end/bootstrap.py
cp "$VECTOR_DB_PATH/.guia-corpus-sha256" "$output/corpus-version.txt"
{
  printf 'VECTOR_DB_PATH=%s\n' "$VECTOR_DB_PATH"
  printf 'CHROMA_LOCAL_PATH=%s\n' "$CHROMA_LOCAL_PATH"
  printf 'OLLAMA_URL=%s\n' "$OLLAMA_URL"
  printf 'OLLAMA_EMBEDDING_MODEL=%s\n' "$OLLAMA_EMBEDDING_MODEL"
} >> "${GITHUB_ENV:?}"
