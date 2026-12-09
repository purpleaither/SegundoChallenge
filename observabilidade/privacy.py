"""Política de privacidade (LGPD / RNF05), redação de segredos/PII e allowlist de logs."""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import traceback
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit

_PADROES_REDACAO: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)(authorization\s*[:=]\s*bearer\s+)[^\s,;\"']+"), r"\1[REDACTED]"),
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-]{12,}"), r"\1[REDACTED]"),
    (
        re.compile(r"(?i)([?&](?:key|api_key|token|access_token|secret|password)=)[^&\s\"']+"),
        r"\1[REDACTED]",
    ),
    (
        re.compile(
            r"(?i)((?:x-goog-api-key|x-api-key|api-key|cookie|set-cookie)\s*[:=]\s*)[^\s,;\"']+"
        ),
        r"\1[REDACTED]",
    ),
    (re.compile(r"(https?://)([^/\s:@]+):([^/\s@]+)@"), r"\1[REDACTED]@"),
    (re.compile(r"\bAIza[0-9A-Za-z\-_]{20,}\b"), "[REDACTED_KEY]"),
    (re.compile(r"\bsk-[0-9A-Za-z\-_]{16,}\b"), "[REDACTED_KEY]"),
    (re.compile(r"\b\d{3}\.\d{3}\.\d{3}-\d{2}\b"), "[REDACTED_CPF]"),
    (re.compile(r"\b\d{9}-\d{2}\b"), "[REDACTED_CPF]"),
    (re.compile(r"\b\d{11}\b"), "[REDACTED_CPF]"),
    (
        re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
        "[REDACTED_EMAIL]",
    ),
)

_SAFE_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._\-]{8,64}$")
_SAFE_QUERY_KEY_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,40}$")

# Salt efêmero mantido apenas em RAM por processo/dia para anonimização irreversível de IP (opt-in).
_EPHEMERAL_IP_SALT = secrets.token_bytes(32)

COMMON_ENVELOPE_FIELDS: frozenset[str] = frozenset(
    {
        "timestamp",
        "level",
        "channel",
        "event",
        "service",
        "source",
        "request_id",
        "component",
    }
)

ALLOWED_FIELDS_BY_CHANNEL: dict[str, frozenset[str]] = {
    "access": frozenset(
        {
            "direction",
            # Inbound HTTP
            "method",
            "route_template",
            "query_keys",
            "status_code",
            "latency_ms",
            "request_bytes",
            "response_bytes",
            "client_hash",
            "outcome",
            "status_api",
            "execution_pattern",
            # Outbound LLM / Embedding
            "api_kind",
            "provider",
            "endpoint_logical",
            "target_host",
            "model",
            "tier",
            "agent",
            "node",
            "call_mode",
            "schema_name",
            "attempt",
            "max_attempts",
            "http_status",
            "success",
            "error_category",
            "error_message",
            "input_tokens",
            "output_tokens",
            "total_tokens",
            "token_source",
            "batch_size",
            "response_format_fallback",
        }
    ),
    "application": frozenset(
        {
            # Lifecycle / config / bootstrap
            "multiagent_configured",
            "multiagent_warmed_up",
            "gemini_configured",
            "fallback_providers",
            "vector_db_exists",
            "log_dir_active",
            "log_rotation_mode",
            "client_ip_mode",
            "corpus_fingerprint_prefix",
            "already_ready",
            "reindexed",
            "programs_count",
            "chunks_count",
            "duration_ms",
            # Resilience / Circuit breaker / Retry / Degradation / Lock
            "provider",
            "model",
            "agent",
            "node",
            "target_key",
            "from_state",
            "to_state",
            "error_category",
            "cooldown_seconds",
            "consecutive_failures",
            "attempt",
            "max_attempts",
            "wait_seconds",
            "degradation_kind",
            "lock_hold_ms",
            "post_timeout",
            "engine",
            "fallback_reason",
            "status",
        }
    ),
    "error": frozenset(
        {
            "route_template",
            "node",
            "agent",
            "provider",
            "model",
            "http_status",
            "error_type",
            "error_category",
            "message_sanitized",
            "validation_fields",
            "traceback_sanitized",
            "status_api",
        }
    ),
    "performance": frozenset(
        {
            # Pipeline multiagente
            "total_ms",
            "lock_wait_ms",
            "lock_hold_ms",
            "initial_pattern",
            "execution_pattern",
            "status_api",
            "degraded_mode",
            "fallback_events_count",
            "reflexion_iterations",
            "rewoo_steps_count",
            "nodes",
            "rag_summary",
            "llm_summary",
            "post_timeout",
            # RAG retrieval
            "node",
            "engine",
            "fallback_triggered",
            "fallback_reason",
            "query_expanded",
            "top_k",
            "similarity_threshold",
            "primary_attempt_ms",
            "fallback_init_ms",
            "embedding_ms",
            "chromadb_query_ms",
            "raw_chunks_count",
            "filtered_chunks_count",
            "programs_returned_count",
            "similarity_min",
            "similarity_avg",
            "similarity_max",
            "zero_hit",
            "facets_count",
            "query_truncated_local",
            "filtered_false_positives_count",
            "dataset_version",
        }
    ),
    "audit": frozenset(
        {
            "in_scope",
            "decision_source",
            "block_type",
            "support_category",
            "dual_response",
            "p02_cpf_detected",
            "selected_pattern",
            "simplified_from_pattern",
            "safety_retry_used",
            "degradation_kind",
            "node",
            "status_api",
            "model",
        }
    ),
}

_ALLOWED_NODE_ENTRY_FIELDS: frozenset[str] = frozenset(
    {"node", "duration_ms", "model", "status", "iteration"}
)
_ALLOWED_RAG_SUMMARY_FIELDS: frozenset[str] = frozenset(
    {
        "searches_count",
        "engine_primary_count",
        "engine_fallback_count",
        "total_rag_ms",
        "total_embedding_ms",
        "total_chromadb_ms",
        "programs_final_count",
        "similarity_min",
        "similarity_avg",
        "similarity_max",
        "zero_hit",
    }
)
_ALLOWED_LLM_SUMMARY_FIELDS: frozenset[str] = frozenset(
    {
        "calls_count",
        "retries_count",
        "total_llm_ms",
        "providers_used",
        "models_used",
        "input_tokens",
        "output_tokens",
        "total_tokens",
    }
)

_SANITIZED_STRING_FIELDS: frozenset[str] = frozenset(
    {"error_message", "message_sanitized", "traceback_sanitized"}
)


def sanitizar_texto(texto: str, limite: int = 300) -> str:
    """Remove segredos, credenciais em URL, CPF e e-mails de textos operacionais."""
    resultado = str(texto)
    for padrao, substituto in _PADROES_REDACAO:
        resultado = padrao.sub(substituto, resultado)
    resultado = re.sub(r"\s+", " ", resultado).strip()
    if limite > 0 and len(resultado) > limite:
        return resultado[:limite]
    return resultado


def sanitizar_mensagem_erro(erro: BaseException, limite: int = 200) -> str:
    """Formata exceção de forma segura, removendo segredos/PII e limitando o tamanho."""
    bruto = f"{type(erro).__name__}: {erro}"
    return sanitizar_texto(bruto, limite=limite)


def sanitizar_traceback(erro: BaseException, limite: int = 2000) -> str:
    """Extrai stack trace sem variáveis locais, sanitizando a linha da exceção."""
    linhas = traceback.format_exception(type(erro), erro, erro.__traceback__)
    if not linhas:
        return sanitizar_mensagem_erro(erro, limite=min(limite, 300))
    sanitizadas: list[str] = []
    for idx, bloco in enumerate(linhas):
        if idx == len(linhas) - 1:
            sanitizadas.append(sanitizar_texto(bloco, limite=400))
        else:
            texto_bloco = bloco
            for padrao, substituto in _PADROES_REDACAO:
                texto_bloco = padrao.sub(substituto, texto_bloco)
            sanitizadas.append(texto_bloco.rstrip("\n"))
    texto_final = "\n".join(sanitizadas)
    if limite > 0 and len(texto_final) > limite:
        return texto_final[: limite - 3] + "..."
    return texto_final


def sanitizar_url_host(url: str | None) -> str | None:
    """Extrai somente host[:porta] de uma URL, descartando credenciais, path e query."""
    if not url:
        return None
    try:
        parsed = urlsplit(url.strip())
    except ValueError:
        return None
    if not parsed.hostname:
        return None
    return f"{parsed.hostname}:{parsed.port}" if parsed.port else parsed.hostname


def validar_request_id(candidato: str | None) -> str | None:
    """Aceita request_id externo apenas em formato alfanumérico curto e seguro."""
    if not candidato:
        return None
    limpo = candidato.strip()
    if _SAFE_REQUEST_ID_RE.fullmatch(limpo):
        return limpo
    return None


def sanitizar_query_keys(query_keys: list[str] | tuple[str, ...]) -> list[str]:
    """Retém somente nomes seguros de parâmetros de query (nunca os valores)."""
    seguras: list[str] = []
    vistas: set[str] = set()
    for chave in query_keys:
        if not isinstance(chave, str):
            continue
        limpa = chave.strip()
        if limpa and limpa not in vistas and _SAFE_QUERY_KEY_RE.fullmatch(limpa):
            vistas.add(limpa)
            seguras.append(limpa)
        if len(seguras) >= 20:
            break
    return sorted(seguras)


def extrair_campos_validacao_seguros(erros: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Extrai apenas localização e tipo de erros Pydantic/FastAPI, descartando `input`."""
    saida: list[dict[str, str]] = []
    for item in erros[:15]:
        if not isinstance(item, dict):
            continue
        loc_raw = item.get("loc") or ()
        loc = ".".join(str(parte) for parte in loc_raw if parte is not None)[:100]
        tipo = str(item.get("type") or "validation_error")[:80]
        saida.append({"loc": loc, "type": tipo})
    return saida


def anonimizar_ip(client_ip: str | None, mode: str | None = None) -> str | None:
    """Aplica política LGPD de IP do cliente: `omit` (padrão) ou `hash_daily`."""
    politica = (mode or os.getenv("LOG_CLIENT_IP_MODE", "omit")).strip().lower()
    if politica != "hash_daily" or not client_ip:
        return None
    dia_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    mensagem = f"{dia_utc}:{client_ip.strip()}".encode("utf-8")
    return hmac.new(_EPHEMERAL_IP_SALT, mensagem, hashlib.sha256).hexdigest()[:16]


def _filtrar_dict(dado: Any, allowlist: frozenset[str]) -> dict[str, Any] | None:
    if not isinstance(dado, dict):
        return None
    return {k: v for k, v in dado.items() if k in allowlist}


def filtrar_registro_por_allowlist(channel: str, registro: dict[str, Any]) -> dict[str, Any]:
    """Aplica allowlist estrita por canal e sanitização defensiva em campos de erro."""
    permitidos = COMMON_ENVELOPE_FIELDS | ALLOWED_FIELDS_BY_CHANNEL.get(channel, frozenset())
    filtrado: dict[str, Any] = {}
    for chave, valor in registro.items():
        if chave not in permitidos:
            continue
        if chave == "nodes" and isinstance(valor, list):
            filtrado[chave] = [
                item_ok
                for item in valor
                if (item_ok := _filtrar_dict(item, _ALLOWED_NODE_ENTRY_FIELDS)) is not None
            ]
        elif chave == "rag_summary":
            filtrado[chave] = _filtrar_dict(valor, _ALLOWED_RAG_SUMMARY_FIELDS)
        elif chave == "llm_summary":
            filtrado[chave] = _filtrar_dict(valor, _ALLOWED_LLM_SUMMARY_FIELDS)
        elif chave in _SANITIZED_STRING_FIELDS and isinstance(valor, str):
            limite = 2000 if chave == "traceback_sanitized" else 300
            filtrado[chave] = sanitizar_texto(valor, limite=limite)
        else:
            filtrado[chave] = valor
    return filtrado
