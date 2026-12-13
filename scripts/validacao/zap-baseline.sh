#!/usr/bin/env bash
set -euo pipefail
output=$(realpath -m "$1")
mkdir -p "$output"
image=ghcr.io/zaproxy/zaproxy:stable
status=0
for target in frontend backend; do
  port=3100
  if [[ "$target" == backend ]]; then port=3101; fi
  code=0
  docker run --rm --network host --volume "$output:/zap/wrk:rw" "$image" \
    zap-baseline.py -t "http://127.0.0.1:$port" -m 1 -T 5 \
    -r "zap-$target.html" -J "zap-$target.json" > "$output/zap-$target.log" 2>&1 || code=$?
  printf '%s\n' "$code" > "$output/zap-$target.exit"
  case "$code" in
    0|1|2) ;;
    *) status=2 ;;
  esac
done
exit "$status"
