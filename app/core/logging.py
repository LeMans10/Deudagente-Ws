"""Logging estructurado en JSON con correlation_id y redacción de secretos."""

from __future__ import annotations

import json
import logging
import re
import sys
from contextvars import ContextVar
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

_correlation_id_ctx: ContextVar[str | None] = ContextVar("correlation_id", default=None)

REDACTED = "***REDACTED***"

_SENSITIVE_KEY_FRAGMENTS = (
    "token",
    "secret",
    "password",
    "passwd",
    "pin",
    "api_key",
    "apikey",
    "service_role",
    "authorization",
    "signature",
    "encryption_key",
    "refresh_token",
    "access_token",
    "credential",
)

_SENSITIVE_VALUE_PATTERNS = (
    re.compile(r"(Bearer\s+)[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE),
    re.compile(r"(sha256=)[0-9a-fA-F]{16,}", re.IGNORECASE),
    re.compile(r"(\bpin\s*[:=]\s*)\d{4,6}\b", re.IGNORECASE),
)

_RESERVED_LOG_ATTRS = frozenset(
    {
        "args",
        "asctime",
        "created",
        "exc_info",
        "exc_text",
        "filename",
        "funcName",
        "levelname",
        "levelno",
        "lineno",
        "module",
        "msecs",
        "message",
        "msg",
        "name",
        "pathname",
        "process",
        "processName",
        "relativeCreated",
        "stack_info",
        "thread",
        "threadName",
        "taskName",
    }
)


def set_correlation_id(correlation_id: str | None) -> None:
    """Establece el `correlation_id` (ej. `wamid`) para el contexto asíncrono actual."""
    _correlation_id_ctx.set(correlation_id)


def get_correlation_id() -> str | None:
    """Retorna el `correlation_id` activo en el contexto actual."""
    return _correlation_id_ctx.get()


def _is_sensitive_key(key: str) -> bool:
    lowered = key.lower()
    return any(fragment in lowered for fragment in _SENSITIVE_KEY_FRAGMENTS)


def redact_text(value: str) -> str:
    """Enmascara patrones sensibles (tokens Bearer, firmas HMAC, PINs) en texto libre."""
    masked = value
    for pattern in _SENSITIVE_VALUE_PATTERNS:
        masked = pattern.sub(rf"\1{REDACTED}", masked)
    return masked


def redact_payload(value: Any) -> Any:
    """Enmascara recursivamente secretos en diccionarios, listas y cadenas."""
    if isinstance(value, dict):
        sanitized: dict[str, Any] = {}
        for k, v in value.items():
            key_str = str(k)
            if _is_sensitive_key(key_str):
                sanitized[key_str] = REDACTED
            else:
                sanitized[key_str] = redact_payload(v)
        return sanitized
    if isinstance(value, (list, tuple)):
        return [redact_payload(item) for item in value]
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, UUID):
        return str(value)
    return value


class JsonFormatter(logging.Formatter):
    """Formateador JSON estructurado compatible con 12-Factor (stdout)."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": redact_text(record.getMessage()),
            "correlation_id": get_correlation_id(),
        }

        extra_fields: dict[str, Any] = {}
        for key, value in record.__dict__.items():
            if key not in _RESERVED_LOG_ATTRS and not key.startswith("_"):
                extra_fields[key] = value
        if extra_fields:
            payload["context"] = redact_payload(extra_fields)

        if record.exc_info:
            payload["exception"] = redact_text(self.formatException(record.exc_info))

        return json.dumps(payload, ensure_ascii=False, default=str)


def configure_logging(level: str = "INFO") -> None:
    """Configura el logger raíz para emitir JSON estructurado en stdout."""
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())

    root_logger = logging.getLogger()
    root_logger.handlers.clear()
    root_logger.addHandler(handler)
    root_logger.setLevel(getattr(logging, level.upper(), logging.INFO))


def get_logger(name: str) -> logging.Logger:
    """Devuelve un logger con el nombre del módulo indicado."""
    return logging.getLogger(name)
