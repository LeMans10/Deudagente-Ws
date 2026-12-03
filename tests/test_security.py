"""Pruebas de seguridad, webhook de WhatsApp, PIN y contrato OpenAPI 3.1 / JSON:API."""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.security.pin_guard import hash_pin, requires_pin, validate_pin_format, verify_pin
from app.security.webhook_auth import (
    compute_meta_signature,
    is_allowed_sender,
    verify_meta_signature,
)
from app.whatsapp.client import IncomingWhatsAppMessage, WhatsAppClient


def _build_test_settings(app_env: str = "test") -> Settings:
    return Settings(
        _env_file=None,  # type: ignore[call-arg]
        APP_ENV=app_env,  # type: ignore[arg-type]
        APP_VERSION="0.1.0",
        LOG_LEVEL="INFO",
        WHATSAPP_TOKEN="wa-secret-token",  # type: ignore[arg-type]
        WHATSAPP_PHONE_NUMBER_ID="999888777",
        WHATSAPP_VERIFY_TOKEN="verify-me-123",  # type: ignore[arg-type]
        WHATSAPP_APP_SECRET="super-app-secret",  # type: ignore[arg-type]
        ALLOWED_WA_ID="584121234567",
        GEMINI_API_KEY="fake-gemini-key",  # type: ignore[arg-type]
        SUPABASE_URL="https://test.supabase.co",
        SUPABASE_SERVICE_ROLE_KEY="fake-service-role",  # type: ignore[arg-type]
        GDRIVE_CLIENT_ID="fake-client-id",
        GDRIVE_CLIENT_SECRET="fake-client-secret",  # type: ignore[arg-type]
        GDRIVE_REFRESH_TOKEN="fake-refresh-token",  # type: ignore[arg-type]
        GDRIVE_ROOT_FOLDER_ID="fake-root-folder",
        SECURITY_PIN_HASH=hash_pin("4829", algorithm="argon2"),  # type: ignore[arg-type]
        HIGH_AMOUNT_THRESHOLD_USD=Decimal("200"),
        BACKUP_ENCRYPTION_KEY="ZmFrZS1rZXktMTIzNDU2Nzg5MDEyMzQ1Njc4OTAxMjM=",  # type: ignore[arg-type]
    )


def _webhook_text_payload(wa_id: str, wamid: str, text: str) -> bytes:
    body = {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "entry-1",
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "messages": [
                                {
                                    "from": wa_id,
                                    "id": wamid,
                                    "timestamp": "1764720000",
                                    "type": "text",
                                    "text": {"body": text},
                                }
                            ]
                        },
                    }
                ],
            }
        ],
    }
    return json.dumps(body).encode("utf-8")


def test_hmac_signature_and_whitelist_helpers() -> None:
    raw = b'{"hello":"world"}'
    sig = compute_meta_signature(raw, "my-secret")
    assert verify_meta_signature(raw, sig, "my-secret") is True
    assert verify_meta_signature(raw, "sha256=deadbeef", "my-secret") is False
    assert verify_meta_signature(raw, None, "my-secret") is False
    assert is_allowed_sender("584121234567", "584121234567") is True
    assert is_allowed_sender("584140000000", "584121234567") is False


def test_pin_guard_argon2_pbkdf2_and_threshold() -> None:
    assert validate_pin_format("4829") is True
    assert validate_pin_format("123456") is True
    assert validate_pin_format("123") is False
    assert validate_pin_format("abcd") is False

    argon_hash = hash_pin("4829", algorithm="argon2")
    assert verify_pin("4829", argon_hash) is True
    assert verify_pin("0000", argon_hash) is False

    pbkdf2_hash = hash_pin("918273", algorithm="pbkdf2", iterations=10_000)
    assert verify_pin("918273", pbkdf2_hash) is True
    assert verify_pin("111111", pbkdf2_hash) is False

    assert requires_pin("anular_movimiento", Decimal("10"), Decimal("200")) is True
    assert requires_pin("registrar_movimiento", Decimal("250.00"), Decimal("200")) is True
    assert requires_pin("registrar_movimiento", Decimal("200.00"), Decimal("200")) is False
    assert requires_pin("registrar_movimiento", Decimal("50.00"), Decimal("200")) is False


def test_health_endpoint_jsonapi_and_docs_disabled_in_production() -> None:
    dev_app = create_app(settings=_build_test_settings(app_env="development"))
    with TestClient(dev_app) as client:
        resp = client.get("/api/v1/health")
        assert resp.status_code == 200
        body = resp.json()
        assert body["data"]["type"] == "health"
        assert body["data"]["id"] == "service"
        assert body["data"]["attributes"]["status"] == "ok"
        assert body["data"]["attributes"]["version"] == "0.1.0"
        assert "timestamp" in body["meta"]
        assert client.get("/docs").status_code == 200
        assert client.get("/openapi.json").json()["openapi"] == "3.1.0"

    prod_app = create_app(settings=_build_test_settings(app_env="production"))
    with TestClient(prod_app) as prod_client:
        assert prod_client.get("/api/v1/health").status_code == 200
        assert prod_client.get("/docs").status_code == 404
        assert prod_client.get("/redoc").status_code == 404
        assert prod_client.get("/openapi.json").status_code == 404


def test_webhook_get_challenge_verification() -> None:
    app = create_app(settings=_build_test_settings())
    with TestClient(app) as client:
        ok = client.get(
            "/webhook",
            params={
                "hub.mode": "subscribe",
                "hub.verify_token": "verify-me-123",
                "hub.challenge": "challenge-987",
            },
        )
        assert ok.status_code == 200
        assert ok.text == "challenge-987"

        bad = client.get(
            "/webhook",
            params={
                "hub.mode": "subscribe",
                "hub.verify_token": "wrong-token",
                "hub.challenge": "challenge-987",
            },
        )
        assert bad.status_code == 403
        assert bad.json()["errors"][0]["code"] == "WEBHOOK_VERIFY_FAILED"


def test_webhook_post_rejects_invalid_signature_and_enforces_whitelist() -> None:
    processed: list[IncomingWhatsAppMessage] = []

    async def _capture(msg: IncomingWhatsAppMessage) -> None:
        processed.append(msg)

    settings = _build_test_settings()
    app = create_app(settings=settings, message_processor=_capture)

    with TestClient(app) as client:
        raw_allowed = _webhook_text_payload("584121234567", "wamid.ok.1", "Juan me debe 50$")

        # 1. Sin firma -> 401
        no_sig = client.post("/webhook", content=raw_allowed)
        assert no_sig.status_code == 401
        assert no_sig.json()["errors"][0]["code"] == "INVALID_WEBHOOK_SIGNATURE"

        # 2. Firma inválida -> 401
        bad_sig = client.post(
            "/webhook",
            content=raw_allowed,
            headers={"X-Hub-Signature-256": "sha256=00000000"},
        )
        assert bad_sig.status_code == 401

        # 3. Número ajeno con firma válida -> 200 OK vacío/ignorado, sin ejecutar procesador
        raw_stranger = _webhook_text_payload("584149999999", "wamid.stranger.1", "Hola")
        sig_stranger = compute_meta_signature(
            raw_stranger, settings.WHATSAPP_APP_SECRET.get_secret_value()
        )
        stranger_resp = client.post(
            "/webhook",
            content=raw_stranger,
            headers={"X-Hub-Signature-256": sig_stranger},
        )
        assert stranger_resp.status_code == 200
        assert processed == []

        # 4. Número autorizado con firma válida -> 200 OK y ejecuta procesador
        sig_allowed = compute_meta_signature(
            raw_allowed, settings.WHATSAPP_APP_SECRET.get_secret_value()
        )
        ok_resp = client.post(
            "/webhook",
            content=raw_allowed,
            headers={"X-Hub-Signature-256": sig_allowed},
        )
        assert ok_resp.status_code == 200
        assert len(processed) == 1
        assert processed[0].wamid == "wamid.ok.1"
        assert processed[0].text == "Juan me debe 50$"


@pytest.mark.asyncio
async def test_whatsapp_client_buttons_and_media_download() -> None:
    captured_requests: list[tuple[str, str, dict[str, Any] | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8")) if request.content else None
        captured_requests.append((request.method, str(request.url), body))
        if request.url.path.endswith("/messages"):
            return httpx.Response(200, json={"messages": [{"id": "wamid.out.1"}]})
        if request.url.path.endswith("/media-42"):
            return httpx.Response(
                200,
                json={
                    "url": "https://lookaside.fbsbx.com/temp-media/42",
                    "mime_type": "image/jpeg",
                },
            )
        if str(request.url) == "https://lookaside.fbsbx.com/temp-media/42":
            assert request.headers.get("Authorization") == "Bearer wa-token"
            return httpx.Response(200, content=b"jpeg-bytes-here")
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
        wa = WhatsAppClient(token="wa-token", phone_number_id="12345", http_client=http_client)
        await wa.send_draft_confirmation_buttons("584121234567", "Resumen borrador", "tx-abc")

        sent_payload = captured_requests[0][2]
        assert sent_payload is not None
        buttons = sent_payload["interactive"]["action"]["buttons"]
        assert [b["reply"]["id"] for b in buttons] == [
            "confirm_tx-abc",
            "edit_tx-abc",
            "cancel_tx-abc",
        ]

        content, mime = await wa.download_media("media-42")
        assert content == b"jpeg-bytes-here"
        assert mime == "image/jpeg"
