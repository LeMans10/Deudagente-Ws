"""Rutas HTTP del webhook de WhatsApp Cloud API (`GET /webhook` y `POST /webhook`)."""

from __future__ import annotations

import hmac
import json
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Query, Request, Response, status
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel

from app.config import Settings
from app.core.logging import get_logger, set_correlation_id
from app.core.responses import JsonApiErrorDocument, jsonapi_error
from app.security.webhook_auth import is_allowed_sender, verify_meta_signature
from app.whatsapp.client import IncomingWhatsAppMessage, parse_webhook_messages

logger = get_logger(__name__)

MessageProcessor = Callable[[IncomingWhatsAppMessage], Awaitable[None]]

router = APIRouter(tags=["WhatsApp Webhook"])


class WebhookAckResponse(BaseModel):
    """Respuesta rápida exigida por Meta WhatsApp Cloud API."""

    status: str


async def _dispatch_with_correlation(
    processor: MessageProcessor,
    message: IncomingWhatsAppMessage,
) -> None:
    set_correlation_id(message.wamid)
    try:
        await processor(message)
    except Exception:
        logger.exception("Error procesando mensaje entrante en segundo plano")
    finally:
        set_correlation_id(None)


@router.get(
    "/webhook",
    summary="Verificación inicial del webhook de Meta",
    description=(
        "Valida `hub.mode=subscribe` y `hub.verify_token` configurado para responder el reto "
        "`hub.challenge` en texto plano."
    ),
    response_class=PlainTextResponse,
    response_model=None,
    responses={
        200: {"description": "Reto verificado correctamente.", "content": {"text/plain": {}}},
        403: {"description": "Token de verificación inválido.", "model": JsonApiErrorDocument},
    },
)
async def verify_webhook(
    request: Request,
    hub_mode: str | None = Query(default=None, alias="hub.mode"),
    hub_verify_token: str | None = Query(default=None, alias="hub.verify_token"),
    hub_challenge: str | None = Query(default=None, alias="hub.challenge"),
) -> Response:
    """Responde al handshake de verificación de Meta WhatsApp Cloud API."""
    settings: Settings = request.app.state.settings
    expected_token = settings.WHATSAPP_VERIFY_TOKEN.get_secret_value()

    if (
        hub_mode == "subscribe"
        and hub_verify_token is not None
        and hub_challenge is not None
        and hmac.compare_digest(hub_verify_token, expected_token)
    ):
        logger.info("Webhook de WhatsApp verificado correctamente")
        return PlainTextResponse(content=hub_challenge, status_code=status.HTTP_200_OK)

    logger.warning("Intento fallido de verificación de webhook")
    err = jsonapi_error(
        status=status.HTTP_403_FORBIDDEN,
        code="WEBHOOK_VERIFY_FAILED",
        title="Verificación de webhook rechazada",
        detail="hub.mode o hub.verify_token inválido.",
    )
    return JSONResponse(status_code=status.HTTP_403_FORBIDDEN, content=err.model_dump())


@router.post(
    "/webhook",
    summary="Recepción de eventos entrantes de WhatsApp Cloud API",
    description=(
        "Valida la firma criptográfica `X-Hub-Signature-256` contra el cuerpo crudo, aplica "
        "la lista blanca estricta `ALLOWED_WA_ID` y delega el procesamiento en segundo plano "
        "para responder `200 OK` sin timeouts."
    ),
    response_model=WebhookAckResponse,
    responses={
        200: {"description": "Evento recibido o ignorado silenciosamente por whitelist."},
        400: {"description": "Payload JSON malformado.", "model": JsonApiErrorDocument},
        401: {
            "description": "Firma HMAC-SHA256 ausente o inválida.",
            "model": JsonApiErrorDocument,
        },
    },
)
async def receive_webhook(
    request: Request,
    background_tasks: BackgroundTasks,
) -> WebhookAckResponse | JSONResponse:
    """Recibe notificaciones de Meta con seguridad HMAC-SHA256 y Whitelist de usuario único."""
    settings: Settings = request.app.state.settings
    raw_body = await request.body()
    signature = request.headers.get("X-Hub-Signature-256")

    if not verify_meta_signature(
        raw_body=raw_body,
        signature_header=signature,
        app_secret=settings.WHATSAPP_APP_SECRET.get_secret_value(),
    ):
        logger.warning("Firma X-Hub-Signature-256 ausente o inválida en POST /webhook")
        err = jsonapi_error(
            status=status.HTTP_401_UNAUTHORIZED,
            code="INVALID_WEBHOOK_SIGNATURE",
            title="Firma criptográfica inválida",
            detail="El encabezado X-Hub-Signature-256 no coincide con el cuerpo recibido.",
        )
        return JSONResponse(status_code=status.HTTP_401_UNAUTHORIZED, content=err.model_dump())

    try:
        payload: dict[str, Any] = json.loads(raw_body.decode("utf-8")) if raw_body else {}
    except (UnicodeDecodeError, json.JSONDecodeError):
        err = jsonapi_error(
            status=status.HTTP_400_BAD_REQUEST,
            code="INVALID_JSON_PAYLOAD",
            title="Cuerpo JSON inválido",
            detail="No se pudo parsear el payload del webhook.",
        )
        return JSONResponse(status_code=status.HTTP_400_BAD_REQUEST, content=err.model_dump())

    messages = parse_webhook_messages(payload)
    if not messages:
        return WebhookAckResponse(status="ignored")

    processor: MessageProcessor | None = getattr(request.app.state, "message_processor", None)

    for message in messages:
        # Whitelist estricta: ignorar inmediatamente sin consumir Gemini, Supabase ni Drive
        if not is_allowed_sender(message.wa_id, settings.ALLOWED_WA_ID):
            logger.info(
                "Mensaje ignorado por lista blanca",
                extra={"wamid": message.wamid},
            )
            continue

        if processor is not None:
            background_tasks.add_task(_dispatch_with_correlation, processor, message)
        else:
            logger.info(
                "Mensaje autorizado recibido sin procesador registrado aún",
                extra={"wamid": message.wamid, "message_type": message.message_type},
            )

    return WebhookAckResponse(status="received")
