"""Local Portuguese transcription. Request audio remains in memory."""
import io
import os
import gc
import threading
from contextlib import asynccontextmanager

import av
import numpy as np
from fastapi import FastAPI, HTTPException, Request
from starlette.concurrency import run_in_threadpool

MAX_BYTES = 8 * 1024 * 1024
MAX_SECONDS = 60
MODEL_NAME = os.environ.get('STT_MODEL', 'large-v3-turbo')
PREVIEW_MODEL_NAME = os.environ.get('STT_PREVIEW_MODEL', 'small')
SINGLE_MODEL = os.environ.get('STT_SINGLE_MODEL', '0') == '1'
# Defaults preserve the published Small configuration. Alternatives are opt-in.
PREVIEW_BEAM = int(os.environ.get('STT_PREVIEW_BEAM_SIZE', '1'))
if PREVIEW_BEAM not in (1, 3, 5):
    raise ValueError('STT_PREVIEW_BEAM_SIZE must be 1, 3 or 5')
HOTWORDS = os.environ.get('STT_HOTWORDS', '').strip() or None
model = None
preview_model = None
lock = threading.Lock()


def create_model(name):
    from faster_whisper import WhisperModel
    return WhisperModel(name, device='cpu', compute_type='int8',
        cpu_threads=int(os.environ.get('STT_CPU_THREADS', '2' if SINGLE_MODEL else '4')),
        download_root=os.environ.get('STT_MODEL_DIR'), local_files_only=True)


def select_model(preview):
    """Called under lock: release the other model before allocating its replacement."""
    global model, preview_model
    if SINGLE_MODEL:
        if MODEL_NAME == PREVIEW_MODEL_NAME:
            if model is None:
                model = create_model(MODEL_NAME)
            preview_model = model
        elif preview:
            if model is not None:
                model = None
                gc.collect()
            if preview_model is None:
                preview_model = create_model(PREVIEW_MODEL_NAME)
        else:
            if preview_model is not None:
                preview_model = None
                gc.collect()
            if model is None:
                model = create_model(MODEL_NAME)
    selected = preview_model if preview else model
    if selected is None:
        raise HTTPException(503, 'Transcrição indisponível. Tente novamente.')
    return selected


def decode_audio(data):
    chunks, count = [], 0
    try:
        with av.open(io.BytesIO(data)) as container:
            if not container.streams.audio:
                raise ValueError('No audio')
            resampler = av.AudioResampler(format='s16', layout='mono', rate=16000)
            for frame in container.decode(audio=0):
                for output in resampler.resample(frame):
                    count += output.samples
                    if count > MAX_SECONDS * 16000:
                        raise HTTPException(413, 'Grave no máximo 60 segundos.')
                    chunks.append(output.to_ndarray().flatten())
            for output in resampler.resample(None):
                count += output.samples
                if count > MAX_SECONDS * 16000:
                    raise HTTPException(413, 'Grave no máximo 60 segundos.')
                chunks.append(output.to_ndarray().flatten())
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(422, 'Áudio inválido. Grave novamente.')
    if not count:
        raise HTTPException(422, 'Não há áudio na gravação.')
    return np.concatenate(chunks).astype(np.float32) / 32768.0


def transcribe(data, preview=False):
    if not lock.acquire(blocking=False):
        raise HTTPException(429, 'Transcrição ocupada. Tente novamente.', headers={'Retry-After':'1'})
    try:
        audio = decode_audio(data)
        selected = select_model(preview)
        # Preview decodes a short rolling window. Avoid repeated beam searches
        # and timestamp generation; the final endpoint retains the original settings.
        segments, _ = selected.transcribe(audio, language='pt', beam_size=PREVIEW_BEAM if preview else 5,
            best_of=PREVIEW_BEAM if preview else 5, without_timestamps=preview,
            hotwords=HOTWORDS,
            vad_filter=True, vad_parameters={'min_silence_duration_ms': 500, 'speech_pad_ms': 300},
            condition_on_previous_text=not preview, temperature=0.0)
        text = ' '.join(s.text.strip() for s in segments if s.no_speech_prob < 0.6).strip()
        return {'text': text, 'language': 'pt-BR'}
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(503, 'Não foi possível transcrever. Tente novamente.')
    finally:
        lock.release()


@asynccontextmanager
async def lifespan(app):
    global model, preview_model
    model = await run_in_threadpool(create_model, MODEL_NAME)
    preview_model = model if PREVIEW_MODEL_NAME == MODEL_NAME else None
    if preview_model is None and not SINGLE_MODEL:
        preview_model = await run_in_threadpool(create_model, PREVIEW_MODEL_NAME)
    yield
    model = None
    preview_model = None


app = FastAPI(title='GuIA Social — STT', lifespan=lifespan)


@app.get('/api/stt/health')
def health():
    if (model is None and preview_model is None) or (not SINGLE_MODEL and (model is None or preview_model is None)):
        raise HTTPException(503, 'Modelo ainda não está pronto.')
    return {'status':'ok', 'engine':'faster-whisper', 'model':MODEL_NAME, 'preview_model':PREVIEW_MODEL_NAME, 'language':'pt-BR'}


@app.post('/api/stt')
async def speech(request: Request, preview: bool = False):
    if request.headers.get('content-type', '').split(';')[0] not in {
        'audio/webm', 'audio/mp4', 'audio/ogg', 'audio/wav', 'audio/x-wav'}:
        raise HTTPException(415, 'Formato de áudio não suportado.')
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > MAX_BYTES:
            raise HTTPException(413, 'Áudio muito grande. Grave no máximo 60 segundos.')
        data.extend(chunk)
    if not data:
        raise HTTPException(422, 'Gravação vazia.')
    result = await run_in_threadpool(transcribe, bytes(data), preview)
    from fastapi.responses import JSONResponse
    return JSONResponse(result, headers={'Cache-Control':'no-store, private'})
