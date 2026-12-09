FROM python:3.12-slim AS api
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 ANONYMIZED_TELEMETRY=False VECTOR_DB_PATH=/app/index AUDIO_LIMIT_DB=/app/data/audio_limits.sqlite3 LOG_DIR=/app/logs
WORKDIR /app
COPY Back-end/requirements.txt /app/Back-end/requirements.txt
COPY sistema_multiagente/requirements.txt /app/sistema_multiagente/requirements.txt
RUN pip install -r /app/Back-end/requirements.txt
COPY observabilidade /app/observabilidade
COPY sistema_multiagente /app/sistema_multiagente
COPY Back-end /app/Back-end
COPY Dados-RAG /app/Dados-RAG

# Restaura embeddings oficiais validados; não depende de bindings de runtime.
FROM api AS indexed
COPY deploy/vercel/prepare_index.py /app/deploy/vercel/prepare_index.py
COPY deploy/vercel/cache /app/deploy/vercel/cache
RUN python deploy/vercel/prepare_index.py

FROM api
COPY --from=indexed /app/index /app/index
COPY deploy/vercel/start_backend.py /app/start_backend.py
RUN useradd --create-home --uid 1000 app \
    && mkdir -p /app/data /app/logs && ln -s /tmp/guia-social /app/rag \
    && chown -R app:app /app
USER app
EXPOSE 80
CMD ["python", "start_backend.py"]
