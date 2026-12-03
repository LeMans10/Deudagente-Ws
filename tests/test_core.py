"""Pruebas de configuración, logging JSON con redacción y respuestas JSON:API."""

from __future__ import annotations

import json
import logging
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import BaseModel, ValidationError

from app.config import Settings
from app.core.logging import (
    REDACTED,
    JsonFormatter,
    get_correlation_id,
    redact_payload,
    set_correlation_id,
)
from app.core.responses import jsonapi_error, jsonapi_success


def _sample_env() -> dict[str, str]:
    return {
        "APP_ENV": "test",
        "APP_VERSION": "0.1.0",
        "LOG_LEVEL": "INFO",
        "WHATSAPP_TOKEN": "EAAG-super-secret-token",
        "WHATSAPP_PHONE_NUMBER_ID": "1234567890",
        "WHATSAPP_VERIFY_TOKEN": "verify-secret",
        "WHATSAPP_APP_SECRET": "app-secret-value",
        "ALLOWED_WA_ID": "584121234567",
        "GEMINI_API_KEY": "AIza-fake-key",
        "SUPABASE_URL": "https://example.supabase.co",
        "SUPABASE_SERVICE_ROLE_KEY": "sb-service-role-secret",
        "GDRIVE_CLIENT_ID": "client-id.apps.googleusercontent.com",
        "GDRIVE_CLIENT_SECRET": "gdrive-client-secret",
        "GDRIVE_REFRESH_TOKEN": "1//refresh-token-secret",
        "GDRIVE_ROOT_FOLDER_ID": "root-folder-id",
        "SECURITY_PIN_HASH": "$argon2id$v=19$m=65536,t=3,p=4$fakehash",
        "HIGH_AMOUNT_THRESHOLD_USD": "200.50",
        "BACKUP_ENCRYPTION_KEY": "ZmFrZS1mZXJuZXQta2V5LTMwLWJ5dGVzLTEyMzQ1Njc4OTA=",
    }


def test_settings_validates_decimal_and_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    for key, value in _sample_env().items():
        monkeypatch.setenv(key, value)

    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    assert isinstance(settings.HIGH_AMOUNT_THRESHOLD_USD, Decimal)
    assert settings.HIGH_AMOUNT_THRESHOLD_USD == Decimal("200.50")
    assert settings.ALLOWED_WA_ID == "584121234567"
    assert "EAAG-super-secret-token" not in repr(settings)
    assert settings.is_production is False


def test_settings_rejects_non_numeric_wa_id(monkeypatch: pytest.MonkeyPatch) -> None:
    env = _sample_env()
    env["ALLOWED_WA_ID"] = "+58-412-abc"
    for key, value in env.items():
        monkeypatch.setenv(key, value)

    with pytest.raises(ValidationError):
        Settings(_env_file=None)  # type: ignore[call-arg]


def test_json_logging_redacts_secrets_and_includes_correlation_id() -> None:
    set_correlation_id("wamid.HBgMNTg0MTIxMjM0NTY3")
    try:
        formatter = JsonFormatter()
        record = logging.LogRecord(
            name="app.test",
            level=logging.INFO,
            pathname=__file__,
            lineno=10,
            msg="Header Authorization Bearer secret_token_123 pin=4829",
            args=(),
            exc_info=None,
        )
        record.whatsapp_token = "EAAG-secret"
        record.nested = {"refresh_token": "1//abc", "amount": Decimal("12.50")}

        rendered = json.loads(formatter.format(record))
        assert rendered["correlation_id"] == "wamid.HBgMNTg0MTIxMjM0NTY3"
        assert "secret_token_123" not in rendered["message"]
        assert "4829" not in rendered["message"]
        assert rendered["context"]["whatsapp_token"] == REDACTED
        assert rendered["context"]["nested"]["refresh_token"] == REDACTED
        assert rendered["context"]["nested"]["amount"] == "12.50"
    finally:
        set_correlation_id(None)
        assert get_correlation_id() is None


def test_redact_payload_handles_lists_and_keys() -> None:
    sanitized = redact_payload(
        {"api_key": "secret", "items": [{"signature": "sha256=abcdef1234567890", "ok": "yes"}]}
    )
    assert sanitized == {"api_key": REDACTED, "items": [{"signature": REDACTED, "ok": "yes"}]}


def test_jsonapi_wrappers() -> None:
    class HealthAttrs(BaseModel):
        status: str
        version: str

    doc = jsonapi_success("health", "service", HealthAttrs(status="ok", version="0.1.0"))
    assert doc.data.type == "health"
    assert doc.data.id == "service"
    assert doc.data.attributes.status == "ok"

    err = jsonapi_error(401, "INVALID_SIGNATURE", "Firma inválida", "HMAC no coincide")
    assert err.errors[0].status == "401"
    assert err.errors[0].code == "INVALID_SIGNATURE"


def test_initial_migration_contains_required_objects() -> None:
    sql = Path("migrations/001_initial_schema.sql").read_text(encoding="utf-8")
    for required in (
        "CREATE EXTENSION IF NOT EXISTS pgcrypto",
        "CREATE EXTENSION IF NOT EXISTS pg_trgm",
        "CREATE TABLE IF NOT EXISTS deudores",
        "CREATE TABLE IF NOT EXISTS transacciones",
        "CREATE TABLE IF NOT EXISTS evidencias",
        "CREATE TABLE IF NOT EXISTS tasas_cache",
        "CREATE TABLE IF NOT EXISTS auditoria",
        "gin_trgm_ops",
        "v_saldos_deudores",
        "ENABLE ROW LEVEL SECURITY",
        "fn_confirmar_transaccion",
        "fn_anular_transaccion",
        "fn_buscar_deudores_similares",
    ):
        assert required in sql
