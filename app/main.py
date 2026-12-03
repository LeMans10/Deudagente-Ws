"""Punto de entrada FastAPI (OpenAPI 3.1), lifespan y endpoint de salud JSON:API."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
from fastapi import FastAPI, Request, status
from pydantic import BaseModel, Field

from app.config import Settings, get_settings
from app.core.logging import configure_logging, get_logger
from app.core.responses import JsonApiDocument, JsonApiErrorDocument, jsonapi_success
from app.whatsapp.router import MessageProcessor
from app.whatsapp.router import router as whatsapp_router

logger = get_logger(__name__)

OPENAPI_TAGS = [
    {
        "name": "System",
        "description": "Endpoints internos de salud y observabilidad bajo formato JSON:API.",
    },
    {
        "name": "WhatsApp Webhook",
        "description": "Verificación y recepción segura de eventos de Meta WhatsApp Cloud API.",
    },
]


class HealthAttributes(BaseModel):
    """Atributos del recurso `health` en JSON:API."""

    status: str = Field(..., examples=["ok"])
    version: str = Field(..., examples=["0.1.0"])
    environment: str = Field(..., examples=["development"])


def create_app(
    settings: Settings | None = None,
    message_processor: MessageProcessor | None = None,
) -> FastAPI:
    """Construye y configura la instancia principal de FastAPI (OpenAPI 3.1)."""
    resolved_settings = settings or get_settings()
    configure_logging(resolved_settings.LOG_LEVEL)

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        http_client = httpx.AsyncClient(timeout=15.0)
        application.state.http_client = http_client
        logger.info(
            "Iniciando DeudAgente",
            extra={
                "app_env": resolved_settings.APP_ENV,
                "app_version": resolved_settings.APP_VERSION,
            },
        )
        try:
            yield
        finally:
            await http_client.aclose()
            logger.info("Deteniendo DeudAgente")

    docs_url = None if resolved_settings.is_production else "/docs"
    redoc_url = None if resolved_settings.is_production else "/redoc"
    openapi_url = None if resolved_settings.is_production else "/openapi.json"

    application = FastAPI(
        title="DeudAgente API",
        description=(
            "Backend privado en Python/FastAPI para el agente financiero personal por WhatsApp "
            "con Supabase (PostgreSQL), Google Drive y Gemini."
        ),
        version=resolved_settings.APP_VERSION,
        openapi_tags=OPENAPI_TAGS,
        docs_url=docs_url,
        redoc_url=redoc_url,
        openapi_url=openapi_url,
        lifespan=lifespan,
    )

    application.state.settings = resolved_settings
    application.state.message_processor = message_processor

    @application.get(
        "/api/v1/health",
        summary="Estado de salud del servicio",
        description="Retorna el estado operativo del servicio bajo el contrato estándar JSON:API.",
        tags=["System"],
        response_model=JsonApiDocument[HealthAttributes],
        responses={
            status.HTTP_200_OK: {"description": "Servicio saludable."},
            status.HTTP_500_INTERNAL_SERVER_ERROR: {
                "description": "Error interno inesperado.",
                "model": JsonApiErrorDocument,
            },
        },
    )
    async def health_check(request: Request) -> JsonApiDocument[HealthAttributes]:
        cfg: Settings = request.app.state.settings
        return jsonapi_success(
            resource_type="health",
            resource_id="service",
            attributes=HealthAttributes(
                status="ok",
                version=cfg.APP_VERSION,
                environment=cfg.APP_ENV,
            ),
        )

    application.include_router(whatsapp_router)
    return application


_cached_app: FastAPI | None = None


def __getattr__(name: str) -> Any:
    """Permite ejecutar `uvicorn app.main:app` sin requerir `.env` al importar `create_app`."""
    global _cached_app
    if name == "app":
        if _cached_app is None:
            _cached_app = create_app()
        return _cached_app
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
