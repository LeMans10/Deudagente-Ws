"""Punto de entrada FastAPI (OpenAPI 3.1), lifespan y endpoint de salud JSON:API."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
from fastapi import FastAPI, Request, status
from pydantic import BaseModel, Field

from app.ai.extractor import FinancialExtractor
from app.config import Settings, get_settings
from app.core.logging import configure_logging, get_logger
from app.core.responses import JsonApiDocument, JsonApiErrorDocument, jsonapi_success
from app.db.client import create_supabase_client
from app.db.debtors import DebtorRepository
from app.db.reminders import ReminderRepository
from app.db.transactions import TransactionRepository
from app.drive.sheets import FxSheetsLedger, build_sheets_service
from app.drive.storage import DriveStorage, build_drive_service
from app.handlers.message_flow import MessageFlowHandler
from app.rates.service import RatesService
from app.whatsapp.client import WhatsAppClient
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
    version: str = Field(..., examples=["1.1.0"])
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

        if (
            application.state.message_processor is None
            and resolved_settings.APP_ENV != "test"
        ):
            try:
                supabase_client = create_supabase_client(resolved_settings)
                debtor_repo = DebtorRepository(supabase_client)
                tx_repo = TransactionRepository(supabase_client)
                reminder_repo = ReminderRepository(supabase_client)
                drive_service = build_drive_service(resolved_settings)
                drive_storage = DriveStorage(
                    service=drive_service,
                    root_folder_id=resolved_settings.GDRIVE_ROOT_FOLDER_ID,
                )
                sheets_service = build_sheets_service(resolved_settings)
                fx_sheets = FxSheetsLedger(
                    drive_storage=drive_storage,
                    sheets_service=sheets_service,
                    spreadsheet_id=resolved_settings.GDRIVE_FX_SPREADSHEET_ID,
                )
                whatsapp_client = WhatsAppClient(
                    token=resolved_settings.WHATSAPP_TOKEN.get_secret_value(),
                    phone_number_id=resolved_settings.WHATSAPP_PHONE_NUMBER_ID,
                    http_client=http_client,
                )
                rates_service = RatesService(tx_repo=tx_repo, http_client=http_client)
                extractor = FinancialExtractor(
                    api_key=resolved_settings.GEMINI_API_KEY.get_secret_value(),
                    model=resolved_settings.GEMINI_MODEL,
                )
                flow_handler = MessageFlowHandler(
                    settings=resolved_settings,
                    whatsapp=whatsapp_client,
                    debtor_repo=debtor_repo,
                    tx_repo=tx_repo,
                    rates_service=rates_service,
                    extractor=extractor,
                    drive_storage=drive_storage,
                    reminder_repo=reminder_repo,
                    fx_sheets=fx_sheets,
                )
                application.state.message_processor = flow_handler.handle_message
            except Exception as exc:
                logger.warning(
                    "No se pudo inicializar el flujo automático al arranque",
                    extra={"error": str(exc)},
                )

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
