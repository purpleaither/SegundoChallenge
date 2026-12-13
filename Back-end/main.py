from __future__ import annotations

import os
import asyncio
import sqlite3
import sys
from contextlib import asynccontextmanager, closing
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

from fastapi import FastAPI, HTTPException, Query, Request, status
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool
from multiagent_service import (
    PipelineBusy,
    PipelineUnavailable,
    configured,
    execute_pipeline,
    response_from_state,
    shutdown_pipeline,
    warmup_pipeline,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "Dados-RAG"))

from observabilidade import (
    configure_logging,
    log_event,
    sanitizar_mensagem_erro,
    set_request_meta,
)
from observabilidade.middleware import install_observability

from RAG.dataset import CSV_PATH, program_as_api_record, read_programs
from RAG.rag import (
    KnowledgeBase,
    ModelUnavailableError,
    VECTOR_DB_PATH,
    compose_answer,
)


AUDIO_LIMIT_DB = Path(
    os.environ.get("AUDIO_LIMIT_DB", PROJECT_ROOT / "Back-end" / "data" / "audio_limits.sqlite3")
)
API_DOCS_ENABLED = os.getenv("GUIA_API_DOCS", "").strip().lower() in {"1", "true"}
AUDIO_LIMIT = 10
AUDIO_RESET_PERIOD = timedelta(hours=24)

class Benefit(BaseModel):
    id: str
    agency_id: str
    name: str
    current_name: str
    summary: str
    category: str
    benefit_type: str
    audience: str
    criteria: list[str]
    criteria_status: str
    source_title: str
    source_page: str
    source_url: str
    legislation_base: str
    regulation: str
    recent_update: str
    legislation_reference_type: str
    validation_notes: str
    legislation_notes: str
    legislation_url: str
    research_date: str
    source_date: str
    scope: str


class AssistantRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)


class AssistantResponse(BaseModel):
    answer: str
    benefits: list[Benefit]
    notice: str


class SourceReference(BaseModel):
    id: str
    title: str
    url: str


class MultiagentResponse(AssistantResponse):
    sources: list[SourceReference] = Field(default_factory=list)
    support_message: str | None = None
    speech_text: str
    status: Literal[
        "sucesso",
        "sucesso_com_encaminhamento_ajuda",
        "sucesso_degradado",
        "sucesso_degradado_com_encaminhamento_ajuda",
        "encaminhamento_ajuda",
        "bloqueado_guardrail",
        "erro_api",
    ]
    execution_pattern: Literal["padrao", "rewoo", "reflexion"] | None = None


class ConversationMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=2000)


class ChatRequest(BaseModel):
    conversation_id: UUID
    question: str = Field(min_length=1, max_length=2000)
    input_mode: Literal["text", "voice"] = "text"
    history: list[ConversationMessage] = Field(default_factory=list, max_length=12)
    audio_reservation_id: UUID | None = None


class ChatResponse(BaseModel):
    answer: str
    citations: list[dict[str, str]]
    notice: str
    audio_remaining: int
    audio_resets_at: str


class AudioReservationRequest(BaseModel):
    conversation_id: UUID


class AudioQuotaResponse(BaseModel):
    limit: int
    used: int
    remaining: int
    resets_at: str | None
    reservation_id: UUID | None = None


def open_audio_limit_db() -> sqlite3.Connection:
    AUDIO_LIMIT_DB.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(AUDIO_LIMIT_DB, timeout=10)
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS conversation_audio_limits (
            conversation_id TEXT PRIMARY KEY,
            window_started_at TEXT NOT NULL,
            used INTEGER NOT NULL CHECK (used >= 0)
        )
        """
    )
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS audio_reservations (
            reservation_id TEXT PRIMARY KEY,
            conversation_id TEXT NOT NULL,
            window_started_at TEXT NOT NULL,
            consumed INTEGER NOT NULL DEFAULT 0 CHECK (consumed IN (0, 1))
        )
        """
    )
    return connection


@lru_cache(maxsize=1)
def get_knowledge_base() -> KnowledgeBase:
    return KnowledgeBase()


def audio_quota(conversation_id: UUID) -> AudioQuotaResponse:
    now = datetime.now(timezone.utc)
    with closing(open_audio_limit_db()) as connection:
        row = connection.execute(
            """
            SELECT window_started_at, used
            FROM conversation_audio_limits
            WHERE conversation_id = ?
            """,
            (str(conversation_id),),
        ).fetchone()

    if row is None:
        return AudioQuotaResponse(limit=AUDIO_LIMIT, used=0, remaining=AUDIO_LIMIT, resets_at=None)

    window_started_at = datetime.fromisoformat(row[0])
    if now >= window_started_at + AUDIO_RESET_PERIOD:
        return AudioQuotaResponse(limit=AUDIO_LIMIT, used=0, remaining=AUDIO_LIMIT, resets_at=None)
    used = row[1]
    return AudioQuotaResponse(
        limit=AUDIO_LIMIT,
        used=used,
        remaining=AUDIO_LIMIT - used,
        resets_at=(window_started_at + AUDIO_RESET_PERIOD).isoformat(),
    )


def reserve_audio_turn(conversation_id: UUID) -> AudioQuotaResponse:
    now = datetime.now(timezone.utc)
    reservation_id = uuid4()
    with closing(open_audio_limit_db()) as connection:
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """
                SELECT window_started_at, used
                FROM conversation_audio_limits
                WHERE conversation_id = ?
                """,
                (str(conversation_id),),
            ).fetchone()

            if row is None or now >= datetime.fromisoformat(row[0]) + AUDIO_RESET_PERIOD:
                window_started_at = now
                used = 0
            else:
                window_started_at = datetime.fromisoformat(row[0])
                used = row[1]

            if used >= AUDIO_LIMIT:
                resets_at = window_started_at + AUDIO_RESET_PERIOD
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail={
                        "message": "O limite de áudio desta conversa foi atingido.",
                        "remaining": 0,
                        "resets_at": resets_at.isoformat(),
                    },
                    headers={"Retry-After": str(max(1, int((resets_at - now).total_seconds())))},
                )

            expiration_before = (now - AUDIO_RESET_PERIOD).isoformat()
            connection.execute(
                "DELETE FROM audio_reservations WHERE window_started_at < ?",
                (expiration_before,),
            )
            connection.execute(
                "DELETE FROM conversation_audio_limits WHERE window_started_at < ?",
                (expiration_before,),
            )
            used += 1
            connection.execute(
                """
                INSERT INTO conversation_audio_limits (conversation_id, window_started_at, used)
                VALUES (?, ?, ?)
                ON CONFLICT(conversation_id) DO UPDATE SET
                    window_started_at = excluded.window_started_at,
                    used = excluded.used
                """,
                (str(conversation_id), window_started_at.isoformat(), used),
            )
            connection.execute(
                """
                INSERT INTO audio_reservations (
                    reservation_id, conversation_id, window_started_at, consumed
                ) VALUES (?, ?, ?, 0)
                """,
                (str(reservation_id), str(conversation_id), window_started_at.isoformat()),
            )
            resets_at = window_started_at + AUDIO_RESET_PERIOD

    return AudioQuotaResponse(
        limit=AUDIO_LIMIT,
        used=used,
        remaining=AUDIO_LIMIT - used,
        resets_at=resets_at.isoformat(),
        reservation_id=reservation_id,
    )


def consume_audio_reservation(conversation_id: UUID, reservation_id: UUID) -> None:
    now = datetime.now(timezone.utc)
    with closing(open_audio_limit_db()) as connection:
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """
                SELECT window_started_at, consumed
                FROM audio_reservations
                WHERE reservation_id = ? AND conversation_id = ?
                """,
                (str(reservation_id), str(conversation_id)),
            ).fetchone()
            if (
                row is None
                or row[1] != 0
                or now >= datetime.fromisoformat(row[0]) + AUDIO_RESET_PERIOD
            ):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="A tentativa de áudio não é válida ou já foi utilizada.",
                )
            connection.execute(
                "UPDATE audio_reservations SET consumed = 1 WHERE reservation_id = ?",
                (str(reservation_id),),
            )


@asynccontextmanager
async def lifespan(_app: FastAPI):
    cfg = configure_logging(service="guia-backend")
    fallback_order = [
        item.strip().lower()
        for item in os.getenv("LLM_FALLBACK_ORDER", "").split(",")
        if item.strip()
    ]
    multiagent_ready = configured()
    multiagent_warmed_up = warmup_pipeline() if multiagent_ready else False
    log_event(
        "application",
        "app_startup",
        component="Back-end.main",
        multiagent_configured=multiagent_ready,
        multiagent_warmed_up=multiagent_warmed_up,
        gemini_configured=bool(os.getenv("GOOGLE_API_KEY") or os.getenv("GEMINI_API_KEY")),
        fallback_providers=fallback_order,
        vector_db_exists=VECTOR_DB_PATH.exists(),
        log_dir_active=cfg.get("log_dir"),
        log_rotation_mode=cfg.get("rotation_mode"),
        client_ip_mode=os.getenv("LOG_CLIENT_IP_MODE", "omit").strip().lower() or "omit",
    )
    try:
        yield
    finally:
        shutdown_pipeline()
        if get_knowledge_base.cache_info().currsize > 0:
            try:
                get_knowledge_base().close()
            except Exception:
                pass
            get_knowledge_base.cache_clear()
        log_event(
            "application",
            "app_shutdown",
            component="Back-end.main",
            status="ok",
        )


app = FastAPI(
    title="Assistente Institucional de Benefícios",
    description="Consulta informações institucionais revisadas sobre benefícios.",
    version="0.1.0",
    lifespan=lifespan,
    openapi_url="/openapi.json" if API_DOCS_ENABLED else None,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5500", "http://127.0.0.1:5500"],
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type"],
)
@app.middleware("http")
async def set_security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Permissions-Policy"] = "camera=(), geolocation=(), microphone=()"
    if not (API_DOCS_ENABLED and request.url.path in {"/docs", "/docs/oauth2-redirect", "/redoc"}):
        response.headers["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'; base-uri 'none'"
    return response


install_observability(app, component="Back-end.http")


def load_programs(path: Path | None = None) -> list[Benefit]:
    try:
        rows = read_programs(path or CSV_PATH)
    except (OSError, ValueError) as exc:
        log_event(
            "error",
            "dataset_load_error",
            component="Back-end.main",
            level="ERROR",
            http_status=500,
            error_type=type(exc).__name__,
            error_category="dataset_error",
            message_sanitized=sanitizar_mensagem_erro(exc),
        )
        raise HTTPException(
            status_code=500,
            detail=f"Não foi possível carregar a base local de programas sociais: {exc}",
        ) from exc

    try:
        return [Benefit.model_validate(program_as_api_record(row)) for row in rows]
    except (TypeError, ValueError) as exc:
        log_event(
            "error",
            "dataset_validation_error",
            component="Back-end.main",
            level="ERROR",
            http_status=500,
            error_type=type(exc).__name__,
            error_category="dataset_error",
            message_sanitized=sanitizar_mensagem_erro(exc),
        )
        raise HTTPException(
            status_code=500,
            detail="Há um programa com estrutura inválida na base CSV.",
        ) from exc


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/agencies")
def list_agencies() -> list[dict[str, str]]:
    agencies = sorted({benefit.agency_id for benefit in load_programs()})
    return [{"id": agency, "name": agency, "scope": "Federal"} for agency in agencies]


@app.get("/api/benefits", response_model=list[Benefit])
def list_benefits(
    agency_id: str | None = Query(default=None, min_length=2, max_length=100),
) -> list[Benefit]:
    benefits = load_programs()
    if agency_id is None:
        return benefits
    return [benefit for benefit in benefits if benefit.agency_id.casefold() == agency_id.casefold()]


@app.post("/api/assistant", response_model=AssistantResponse)
def ask_assistant(request: AssistantRequest) -> AssistantResponse:
    question = request.question.strip()
    if not question:
        raise HTTPException(status_code=422, detail="Escreva uma pergunta para continuar.")

    try:
        context = get_knowledge_base().search(question)
    except ModelUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc

    benefits_by_id = {benefit.id: benefit for benefit in load_programs()}
    matches = [
        benefits_by_id[program_id]
        for item in context
        if (program_id := item.get("program_id")) in benefits_by_id
    ]

    return AssistantResponse(
        answer=compose_answer(context),
        benefits=matches,
        notice=(
            "A correspondência é apenas informativa e não confirma elegibilidade. "
            "Consulte as fontes oficiais indicadas em cada resultado."
        ) if context else "Não foi encontrado contexto suficiente na base para responder.",
    )


@app.get("/api/audio/quota", response_model=AudioQuotaResponse)
def get_audio_quota(
    conversation_id: UUID = Query(...),
) -> AudioQuotaResponse:
    return audio_quota(conversation_id)


@app.post("/api/audio/reserve", response_model=AudioQuotaResponse)
def reserve_audio(request: AudioReservationRequest) -> AudioQuotaResponse:
    return reserve_audio_turn(request.conversation_id)


@app.post("/api/chat", response_model=ChatResponse)
def chat(request: ChatRequest) -> ChatResponse:
    question = request.question.strip()
    if not question:
        raise HTTPException(status_code=422, detail="Diga ou escreva sua pergunta para continuar.")

    if request.input_mode == "voice" and request.audio_reservation_id is None:
        raise HTTPException(
            status_code=409,
            detail="Reserve uma tentativa de áudio antes de enviar a pergunta falada.",
        )
    if request.input_mode == "voice":
        consume_audio_reservation(request.conversation_id, request.audio_reservation_id)

    quota = audio_quota(request.conversation_id)

    try:
        context = get_knowledge_base().search(question)
        answer = compose_answer(context)
    except ModelUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc

    citations = [
        {
            "agency_id": item["agency_id"],
            "title": item["title"],
            "url": item["url"],
            "legislation_url": item["legislation_url"],
            "source_page": item["source_page"],
            "source_date": item["source_date"],
            "researched_at": item["researched_at"],
            "excerpt": item["text"],
        }
        for item in context
    ]
    notice = (
        "Resposta informativa baseada nas fontes citadas. O órgão responsável decide "
        "sobre elegibilidade e atendimento."
        if citations
        else "Não foram usadas fontes recuperadas da base para esta resposta."
    )
    return ChatResponse(
        answer=answer,
        citations=citations,
        notice=notice,
        audio_remaining=quota.remaining,
        audio_resets_at=quota.resets_at or "",
    )


@app.get("/api/assistant/status")
def assistant_status():
    return {"mode": "multiagent", "configured": configured(), "provider": "gemini"}


@app.post("/api/orientar", response_model=MultiagentResponse)
async def orient(request: AssistantRequest):
    question = request.question.strip()
    if not question:
        raise HTTPException(422, "Escreva uma pergunta para continuar.")
    try:
        state = await asyncio.wait_for(run_in_threadpool(execute_pipeline, question), timeout=110)
        result = response_from_state(state, load_programs())
        set_request_meta(
            status_api=result.get("status"),
            execution_pattern=result.get("execution_pattern"),
        )
    except PipelineBusy:
        raise HTTPException(429, "O assistente está atendendo outra solicitação. Tente novamente em instantes.", headers={"Retry-After":"2"})
    except PipelineUnavailable as error:
        raise HTTPException(503, str(error))
    except TimeoutError:
        set_request_meta(timed_out=True)
        raise HTTPException(504, "A orientação demorou mais que o esperado. Tente novamente em instantes.")
    # Provider failures retain a separate support message if the guardrail identified one.
    # No fallback to a different pipeline or fabricated successful answer is performed.
    return MultiagentResponse(**result)
