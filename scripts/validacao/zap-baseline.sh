#!/usr/bin/env bash
set -euo pipefail
output=$(realpath -m "$1")
mkdir -p "$output"
image=ghcr.io/zaproxy/zaproxy:stable
scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT
# The container's ZAP user differs from the runner user.
chmod 0777 "$scratch"
status=0
for target in frontend backend; do
  url=http://127.0.0.1:3100/
  if [[ "$target" == backend ]]; then url=http://127.0.0.1:3101/api/health; fi
  code=0
  docker run --rm --network host --volume "$scratch:/zap/wrk:rw" "$image" \
    zap-baseline.py -t "$url" -m 1 -T 5 \
    -r "zap-$target.html" -J "zap-$target.json" > "$output/zap-$target.log" 2>&1 || code=$?
  printf '%s\n' "$code" > "$output/zap-$target.exit"
  case "$code" in
    0|1|2) ;;
    *) status=2 ;;
  esac
  for extension in json html; do
    report="zap-$target.$extension"
    if [[ -s "$scratch/$report" ]]; then
      cp "$scratch/$report" "$output/$report"
    else
      status=2
    fi
  done
done
exit "$status"
