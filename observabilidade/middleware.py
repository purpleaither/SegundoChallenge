"""Middleware ASGI de Access Log (LGPD-safe) e handlers globais de erro para FastAPI."""

from __future__ import annotations

import time
from typing import Any
from urllib.parse import parse_qsl

from fastapi import FastAPI, HTTPException, Request
from fastapi.exception_handlers import (
    http_exception_handler,
    request_validation_exception_handler,
)
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from .context import correlation_scope, generate_request_id, get_request_meta
from .logger import log_event, should_include_stacktrace, should_skip_healthcheck
from .privacy import (
    anonimizar_ip,
    extrair_campos_validacao_seguros,
    sanitizar_mensagem_erro,
    sanitizar_query_keys,
    sanitizar_texto,
    sanitizar_traceback,
    validar_request_id,
)

_HEALTH_PATHS = frozenset({"/api/health", "/api/tts/health", "/api/stt/health"})


def _classificar_outcome_http(status_code: int) -> str:
    if status_code < 400:
        return "ok"
    if status_code == 429:
        return "busy"
    if status_code == 503:
        return "unavailable"
    if status_code == 504:
        return "timeout"
    if status_code < 500:
        return "client_error"
    return "server_error"


def _classificar_categoria_http(status_code: int) -> str:
    if status_code == 429:
        return "lock_busy"
    if status_code == 503:
        return "unavailable"
    if status_code == 504:
        return "timeout"
    if status_code == 422:
        return "validation"
    if status_code >= 500:
        return "server_error"
    return "client_error"


def _extrair_route_template(scope: dict[str, Any]) -> str:
    route = scope.get("route")
    path_template = getattr(route, "path", None)
    if isinstance(path_template, str) and path_template:
        return path_template
    raw_path = scope.get("path") or ""
    if raw_path in _HEALTH_PATHS:
        return raw_path
    return "<unmatched>"


def _extrair_client_ip(scope: dict[str, Any]) -> str | None:
    client = scope.get("client")
    if isinstance(client, (tuple, list)) and client:
        return str(client[0])
    return None


class AccessLogMiddleware:
    """Middleware ASGI leve que gera X-Request-ID e emite Access Log sem PII/body."""

    def __init__(self, app: Any, component: str = "Back-end.http") -> None:
        self.app = app
        self.component = component

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        headers_raw = scope.get("headers") or ()
        incoming_rid: str | None = None
        for nome, valor in headers_raw:
            if nome.lower() == b"x-request-id":
                incoming_rid = validar_request_id(valor.decode("latin-1", errors="ignore"))
                break
        request_id = incoming_rid or generate_request_id()

        method = str(scope.get("method") or "GET").upper()
        query_bytes = scope.get("query_string") or b""
        query_keys = sanitizar_query_keys(
            [k for k, _ in parse_qsl(query_bytes.decode("latin-1", errors="ignore"), keep_blank_values=True)]
        )
        client_hash = anonimizar_ip(_extrair_client_ip(scope))

        request_bytes = 0
        response_bytes = 0
        status_code = 500
        start = time.perf_counter()

        async def receive_wrapper() -> dict[str, Any]:
            nonlocal request_bytes
            message = await receive()
            if message.get("type") == "http.request":
                body = message.get("body") or b""
                request_bytes += len(body)
            return message

        async def send_wrapper(message: dict[str, Any]) -> None:
            nonlocal status_code, response_bytes
            msg_type = message.get("type")
            if msg_type == "http.response.start":
                status_code = int(message.get("status", 500))
                headers = list(message.get("headers") or ())
                if not any(k.lower() == b"x-request-id" for k, _ in headers):
                    headers.append((b"x-request-id", request_id.encode("ascii")))
                message = {**message, "headers": headers}
            elif msg_type == "http.response.body":
                body = message.get("body") or b""
                response_bytes += len(body)
            await send(message)

        with correlation_scope(request_id=request_id, source="http"):
            try:
                await self.app(scope, receive_wrapper, send_wrapper)
            finally:
                latency_ms = round((time.perf_counter() - start) * 1000.0, 2)
                route_template = _extrair_route_template(scope)
                is_health = route_template in _HEALTH_PATHS
                skip = is_health and status_code == 200 and should_skip_healthcheck()

                if not skip:
                    meta = get_request_meta()
                    level = "ERROR" if status_code >= 500 else ("WARNING" if status_code >= 400 else "INFO")
                    extra_fields: dict[str, Any] = {}
                    if meta.get("status_api"):
                        extra_fields["status_api"] = meta["status_api"]
                    if meta.get("execution_pattern"):
                        extra_fields["execution_pattern"] = meta["execution_pattern"]

                    log_event(
                        "access",
                        "http_request",
                        component=self.component,
                        level=level,
                        direction="inbound",
                        method=method,
                        route_template=route_template,
                        query_keys=query_keys,
                        status_code=status_code,
                        latency_ms=latency_ms,
                        request_bytes=request_bytes,
                        response_bytes=response_bytes,
                        client_hash=client_hash,
                        outcome=_classificar_outcome_http(status_code),
                        **extra_fields,
                    )


def _formatar_http_exception(exc: HTTPException) -> str:
    detail = exc.detail
    if isinstance(detail, str):
        detalhe_seguro = detail
    elif isinstance(detail, dict) and isinstance(detail.get("message"), str):
        detalhe_seguro = detail["message"]
    else:
        detalhe_seguro = type(detail).__name__
    return sanitizar_texto(f"HTTPException({exc.status_code}): {detalhe_seguro}", limite=200)


def install_observability(app: FastAPI, component: str = "Back-end.http") -> None:
    """Instala middleware de Access Log e handlers globais de erro preservando contratos HTTP."""
    app.add_middleware(AccessLogMiddleware, component=component)

    @app.exception_handler(HTTPException)
    async def _observability_http_exception_handler(request: Request, exc: HTTPException):
        route_template = _extrair_route_template(request.scope)
        if exc.status_code >= 400:
            level = "ERROR" if exc.status_code >= 500 else "WARNING"
            log_event(
                "error",
                "http_error",
                component=component,
                level=level,
                route_template=route_template,
                http_status=exc.status_code,
                error_type=type(exc).__name__,
                error_category=_classificar_categoria_http(exc.status_code),
                message_sanitized=_formatar_http_exception(exc),
            )
        return await http_exception_handler(request, exc)

    @app.exception_handler(RequestValidationError)
    async def _observability_validation_exception_handler(
        request: Request, exc: RequestValidationError
    ):
        route_template = _extrair_route_template(request.scope)
        campos = extrair_campos_validacao_seguros(list(exc.errors()))
        log_event(
            "error",
            "validation_error",
            component=component,
            level="WARNING",
            route_template=route_template,
            http_status=422,
            error_type=type(exc).__name__,
            error_category="validation",
            message_sanitized=f"RequestValidationError: {len(campos)} campo(s) inválido(s)",
            validation_fields=campos,
        )
        return await request_validation_exception_handler(request, exc)

    @app.exception_handler(Exception)
    async def _observability_unhandled_exception_handler(request: Request, exc: Exception):
        route_template = _extrair_route_template(request.scope)
        tb = sanitizar_traceback(exc) if should_include_stacktrace() else None
        log_event(
            "error",
            "unhandled_exception",
            component=component,
            level="ERROR",
            route_template=route_template,
            http_status=500,
            error_type=type(exc).__name__,
            error_category="unexpected",
            message_sanitized=sanitizar_mensagem_erro(exc),
            traceback_sanitized=tb,
        )
        return JSONResponse(
            status_code=500,
            content={"detail": "Erro interno inesperado ao processar a solicitação."},
        )
