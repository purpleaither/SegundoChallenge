FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 STT_MODEL_DIR=/app/models HF_HUB_DISABLE_TELEMETRY=1
WORKDIR /app
COPY requirements-stt.txt .
RUN for attempt in 1 2 3; do \
      pip install --retries 5 --timeout 120 -r requirements-stt.txt && exit 0; \
    done; exit 1
ARG WHISPER_MODEL=medium
RUN python -c "import os; from faster_whisper import WhisperModel; WhisperModel(os.environ['WHISPER_MODEL'], device='cpu', compute_type='int8', download_root='/app/models')"
COPY stt_service.py .
ENV STT_SINGLE_MODEL=1 STT_MODEL=${WHISPER_MODEL} STT_PREVIEW_MODEL=${WHISPER_MODEL} STT_CPU_THREADS=2 STT_FAST_PREVIEW=0
RUN useradd --create-home --uid 1000 app && chown -R app:app /app
USER app
EXPOSE 8002
HEALTHCHECK --interval=15s --timeout=3s --start-period=90s --retries=5 \
 CMD python -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:' + os.getenv('PORT', '8002') + '/api/stt/health', timeout=2)"
CMD ["sh", "-c", "exec uvicorn stt_service:app --host 0.0.0.0 --port ${PORT:-8002} --no-access-log"]
