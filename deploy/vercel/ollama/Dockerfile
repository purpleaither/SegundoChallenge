FROM ollama/ollama:0.32.0 AS cpu
# A publicação é CPU; não transportar bibliotecas CUDA/ROCm para a imagem final.
RUN rm -rf /usr/lib/ollama/cuda* /usr/lib/ollama/rocm* /usr/lib/ollama/vulkan* /usr/lib/ollama/mlx*

FROM cpu AS models
ENV OLLAMA_HOST=127.0.0.1:11434
RUN set -eu; ollama serve > /tmp/ollama.log 2>&1 & \
    server_pid=$!; trap 'kill "$server_pid"' EXIT; \
    for attempt in $(seq 1 60); do ollama list >/dev/null 2>&1 && break; sleep 1; done; \
    ollama pull bge-m3; \
    grep -q 'sha256:daec91ffb5dd0c27411bd71f29932917c49cf529a641d0168496c3a501e3062c' \
      /root/.ollama/models/manifests/registry.ollama.ai/library/bge-m3/latest

# Reutiliza o runtime oficial já limpo em uma camada nova, sem reinstalar pacotes
# e sem carregar as camadas antigas de CUDA para a imagem final.
FROM scratch
COPY --from=cpu / /
COPY --from=models /root/.ollama /root/.ollama
ENV OLLAMA_HOST=0.0.0.0:80 OLLAMA_KEEP_ALIVE=5m OLLAMA_NUM_PARALLEL=1
EXPOSE 80
ENTRYPOINT ["/usr/bin/ollama"]
CMD ["serve"]
