"""Motor de logging estruturado JSONL (stdlib-only) com rotação por canal e isolamento de falhas."""

from __future__ import annotations

import json
import logging
import logging.handlers
import os
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .context import get_request_id, get_source
from .privacy import filtrar_registro_por_allowlist

CHANNELS: tuple[str, ...] = ("access", "application", "error", "performance", "audit")
PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_LOG_DIR = PROJECT_ROOT / "logs"

_CONFIG_LOCK = threading.Lock()
_CONFIGURED = False
_ACTIVE_LOG_DIR: Path | None = None
_ACTIVE_FILE_ENABLED = False
_ACTIVE_SERVICE = "guia-backend"

_LEVEL_MAP: dict[str, int] = {
    "DEBUG": logging.DEBUG,
    "INFO": logging.INFO,
    "WARNING": logging.WARNING,
    "WARN": logging.WARNING,
    "ERROR": logging.ERROR,
    "CRITICAL": logging.CRITICAL,
}


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on", "sim"}


def _env_int(name: str, default: int, minimum: int = 0) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return max(minimum, int(raw))
    except ValueError:
        return default


def is_logging_enabled() -> bool:
    return _env_bool("LOG_ENABLED", True)


def should_skip_healthcheck() -> bool:
    return _env_bool("LOG_SKIP_HEALTHCHECK", True)


def should_include_stacktrace() -> bool:
    return _env_bool("LOG_INCLUDE_STACKTRACE", True)


def get_active_log_dir() -> Path | None:
    return _ACTIVE_LOG_DIR if _ACTIVE_FILE_ENABLED else None


class _JsonLineFormatter(logging.Formatter):
    """Serializa payload estruturado em JSONL UTF-8 compacto (1 evento por linha)."""

    def format(self, record: logging.LogRecord) -> str:
        payload = getattr(record, "structured_payload", None)
        if not isinstance(payload, dict):
            payload = {
                "timestamp": datetime.now(timezone.utc)
                .isoformat(timespec="milliseconds")
                .replace("+00:00", "Z"),
                "level": record.levelname,
                "channel": "application",
                "event": "raw_log",
                "service": _ACTIVE_SERVICE,
                "source": get_source(),
                "request_id": get_request_id(),
                "component": record.name,
            }
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str)


class _FailSafeHandlerMixin:
    """Impede que falhas de I/O (disco cheio, permissão) interrompam o fluxo da API."""

    _last_error_ts: float = 0.0

    def _warn_once(self, exc: Exception) -> None:
        now = time.monotonic()
        if now - self._last_error_ts >= 60.0:
            self._last_error_ts = now
            try:
                sys.stderr.write(
                    f"[observabilidade] Falha ao gravar log ({type(exc).__name__}); "
                    "pipeline preservado.\n"
                )
            except Exception:
                pass

    def emit(self, record: logging.LogRecord) -> None:  # type: ignore[override]
        try:
            super().emit(record)  # type: ignore[misc]
        except Exception as exc:
            self._warn_once(exc)

    def handleError(self, record: logging.LogRecord) -> None:  # type: ignore[override]
        return


class _SafeRotatingFileHandler(_FailSafeHandlerMixin, logging.handlers.RotatingFileHandler):
    pass


class _SafeTimedRotatingFileHandler(_FailSafeHandlerMixin, logging.handlers.TimedRotatingFileHandler):
    pass


class _SafeStreamHandler(_FailSafeHandlerMixin, logging.StreamHandler):
    pass


def _logger_name(channel: str) -> str:
    return f"guia_social.{channel}"


def _clear_logger_handlers(logger: logging.Logger) -> None:
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        try:
            handler.close()
        except Exception:
            pass


def _build_file_handler(
    path: Path,
    rotation_mode: str,
    max_bytes: int,
    backup_count: int,
    retention_days: int,
    formatter: logging.Formatter,
) -> logging.Handler | None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if rotation_mode == "daily":
            handler: logging.Handler = _SafeTimedRotatingFileHandler(
                filename=str(path),
                when="midnight",
                interval=1,
                backupCount=max(1, retention_days),
                encoding="utf-8",
                utc=True,
                delay=True,
            )
        else:
            handler = _SafeRotatingFileHandler(
                filename=str(path),
                maxBytes=max(1024, max_bytes),
                backupCount=max(1, backup_count),
                encoding="utf-8",
                delay=True,
            )
        handler.setFormatter(formatter)
        return handler
    except OSError:
        return None


def configure_logging(
    *,
    service: str = "guia-backend",
    log_dir: str | Path | None = None,
    file_enabled: bool | None = None,
    stdout_enabled: bool | None = None,
    level: str | None = None,
    rotation_mode: str | None = None,
    max_bytes: int | None = None,
    backup_count: int | None = None,
    retention_days: int | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Configura os canais estruturados (stdout + arquivos JSONL rotacionados)."""
    global _CONFIGURED, _ACTIVE_LOG_DIR, _ACTIVE_FILE_ENABLED, _ACTIVE_SERVICE

    with _CONFIG_LOCK:
        if _CONFIGURED and not force:
            return {
                "configured": True,
                "service": _ACTIVE_SERVICE,
                "log_dir": str(_ACTIVE_LOG_DIR) if _ACTIVE_FILE_ENABLED and _ACTIVE_LOG_DIR else None,
                "file_enabled": _ACTIVE_FILE_ENABLED,
            }

        _ACTIVE_SERVICE = service
        resolved_level_name = (level or os.getenv("LOG_LEVEL", "INFO")).strip().upper()
        resolved_level = _LEVEL_MAP.get(resolved_level_name, logging.INFO)
        resolved_file = _env_bool("LOG_FILE_ENABLED", True) if file_enabled is None else file_enabled
        resolved_stdout = (
            _env_bool("LOG_STDOUT_ENABLED", True) if stdout_enabled is None else stdout_enabled
        )
        resolved_rotation = (
            (rotation_mode or os.getenv("LOG_ROTATION_MODE", "size")).strip().lower()
        )
        if resolved_rotation not in {"size", "daily"}:
            resolved_rotation = "size"
        resolved_max_bytes = (
            max_bytes if max_bytes is not None else _env_int("LOG_MAX_BYTES", 10 * 1024 * 1024, 1024)
        )
        resolved_backups = (
            backup_count if backup_count is not None else _env_int("LOG_BACKUP_COUNT", 5, 1)
        )
        resolved_retention = (
            retention_days if retention_days is not None else _env_int("LOG_RETENTION_DAYS", 14, 1)
        )

        env_log_dir = os.getenv("LOG_DIR", "").strip()
        target_dir = Path(log_dir) if log_dir is not None else (
            Path(env_log_dir) if env_log_dir else DEFAULT_LOG_DIR
        )

        formatter = _JsonLineFormatter()
        file_ok_any = False

        for channel in CHANNELS:
            logger = logging.getLogger(_logger_name(channel))
            _clear_logger_handlers(logger)
            logger.setLevel(resolved_level)
            logger.propagate = False

            if not is_logging_enabled():
                logger.addHandler(logging.NullHandler())
                continue

            if resolved_stdout:
                stream_handler = _SafeStreamHandler(stream=sys.stdout)
                stream_handler.setFormatter(formatter)
                logger.addHandler(stream_handler)

            if resolved_file:
                fh = _build_file_handler(
                    path=target_dir / f"{channel}.jsonl",
                    rotation_mode=resolved_rotation,
                    max_bytes=resolved_max_bytes,
                    backup_count=resolved_backups,
                    retention_days=resolved_retention,
                    formatter=formatter,
                )
                if fh is not None:
                    logger.addHandler(fh)
                    file_ok_any = True

            if not logger.handlers:
                logger.addHandler(logging.NullHandler())

        _ACTIVE_LOG_DIR = target_dir if file_ok_any else None
        _ACTIVE_FILE_ENABLED = file_ok_any
        _CONFIGURED = True

        return {
            "configured": True,
            "service": _ACTIVE_SERVICE,
            "level": resolved_level_name,
            "log_dir": str(_ACTIVE_LOG_DIR) if _ACTIVE_LOG_DIR else None,
            "file_enabled": _ACTIVE_FILE_ENABLED,
            "stdout_enabled": resolved_stdout,
            "rotation_mode": resolved_rotation,
        }


def reset_logging() -> None:
    """Remove handlers configurados (útil em testes unitários para isolamento completo)."""
    global _CONFIGURED, _ACTIVE_LOG_DIR, _ACTIVE_FILE_ENABLED
    with _CONFIG_LOCK:
        for channel in CHANNELS:
            logger = logging.getLogger(_logger_name(channel))
            _clear_logger_handlers(logger)
            logger.addHandler(logging.NullHandler())
            logger.propagate = False
        _CONFIGURED = False
        _ACTIVE_LOG_DIR = None
        _ACTIVE_FILE_ENABLED = False


def log_event(
    channel: str,
    event: str,
    *,
    component: str,
    level: str = "INFO",
    request_id: str | None = None,
    source: str | None = None,
    **fields: Any,
) -> dict[str, Any] | None:
    """Emite um evento estruturado validado pela allowlist LGPD/RNF05 do canal."""
    if not is_logging_enabled():
        return None
    if channel not in CHANNELS:
        channel = "application"

    logger = logging.getLogger(_logger_name(channel))
    # Sem configuração explícita (ex.: import direto em testes unitários), não grava em disco.
    if not logger.handlers:
        return None

    level_upper = level.strip().upper()
    numeric_level = _LEVEL_MAP.get(level_upper, logging.INFO)
    if not logger.isEnabledFor(numeric_level):
        return None

    envelope: dict[str, Any] = {
        "timestamp": datetime.now(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z"),
        "level": level_upper,
        "channel": channel,
        "event": event,
        "service": _ACTIVE_SERVICE,
        "source": source or get_source(),
        "request_id": request_id if request_id is not None else get_request_id(),
        "component": component,
        **fields,
    }
    sanitized = filtrar_registro_por_allowlist(channel, envelope)

    try:
        logger.log(numeric_level, event, extra={"structured_payload": sanitized})
    except Exception:
        pass
    return sanitized
