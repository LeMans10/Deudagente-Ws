"""Pruebas de punta a punta de la máquina de estados conversacional (Fase 6)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest

from app.ai.schemas import ExtractedMovement, ExtractionResult, IntentType, OcrCaptureData
from app.config import Settings
from app.db.debtors import DebtorRepository
from app.db.models import EstadoTransaccion, MonedaTipo, TipoTransaccion
from app.db.transactions import TransactionRepository
from app.drive.storage import DriveStorage
from app.handlers.message_flow import MessageFlowHandler
from app.rates.service import ExchangeRatesSnapshot
from app.security.pin_guard import hash_pin
from app.whatsapp.client import IncomingWhatsAppMessage
from tests.test_db import FakeSupabaseClient
from tests.test_drive import _FakeDriveService


class _FakeWhatsAppClient:
    def __init__(self, media_map: dict[str, tuple[bytes, str]] | None = None) -> None:
        self.media_map = media_map or {}
        self.sent_texts: list[tuple[str, str]] = []
        self.sent_buttons: list[tuple[str, str, str]] = []

    async def send_text(self, to_wa_id: str, body: str) -> dict[str, Any]:
        self.sent_texts.append((to_wa_id, body))
        return {"ok": True}

    async def send_draft_confirmation_buttons(
        self,
        to_wa_id: str,
        summary_text: str,
        tx_id: UUID | str,
    ) -> dict[str, Any]:
        self.sent_buttons.append((to_wa_id, summary_text, str(tx_id)))
        return {"ok": True}

    async def download_media(self, media_id: str) -> tuple[bytes, str]:
        return self.media_map[media_id]


class _FakeRatesService:
    async def get_rates(
        self,
        tasa_personalizada: Decimal | None = None,
        target_date: date | None = None,
    ) -> ExchangeRatesSnapshot:
        return ExchangeRatesSnapshot(
            fecha=target_date or date(2026, 12, 2),
            tasa_bcv=Decimal("52.5000"),
            tasa_usdt_p2p=Decimal("61.8000"),
            tasa_personalizada=tasa_personalizada,
        )


class _ScriptedExtractor:
    def __init__(self, responses: list[ExtractionResult]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    async def extract(self, **kwargs: Any) -> ExtractionResult:
        self.calls.append(kwargs)
        return self._responses.pop(0)


def _test_settings(pin: str = "4829", threshold: str = "200") -> Settings:
    return Settings(
        _env_file=None,  # type: ignore[call-arg]
        APP_ENV="test",
        APP_VERSION="0.1.0",
        LOG_LEVEL="INFO",
        WHATSAPP_TOKEN="wa-token",  # type: ignore[arg-type]
        WHATSAPP_PHONE_NUMBER_ID="12345",
        WHATSAPP_VERIFY_TOKEN="verify",  # type: ignore[arg-type]
        WHATSAPP_APP_SECRET="secret",  # type: ignore[arg-type]
        ALLOWED_WA_ID="584121234567",
        GEMINI_API_KEY="gem-key",  # type: ignore[arg-type]
        SUPABASE_URL="https://test.supabase.co",
        SUPABASE_SERVICE_ROLE_KEY="sb-role",  # type: ignore[arg-type]
        GDRIVE_CLIENT_ID="cid",
        GDRIVE_CLIENT_SECRET="csec",  # type: ignore[arg-type]
        GDRIVE_REFRESH_TOKEN="rtok",  # type: ignore[arg-type]
        GDRIVE_ROOT_FOLDER_ID="root-1",
        SECURITY_PIN_HASH=hash_pin(pin, algorithm="argon2"),  # type: ignore[arg-type]
        HIGH_AMOUNT_THRESHOLD_USD=Decimal(threshold),
        BACKUP_ENCRYPTION_KEY="ZmFrZS1rZXktMTIzNDU2Nzg5MDEyMzQ1Njc4OTAxMjM=",  # type: ignore[arg-type]
    )


@pytest.mark.asyncio
async def test_e2e_capture_draft_edit_custom_rate_confirm_and_persist() -> None:
    """Cubre de punta a punta: capture -> borrador -> edición de tasa -> confirmar -> DB + Drive."""
    fake_db = FakeSupabaseClient()
    debtor_repo = DebtorRepository(fake_db)
    tx_repo = TransactionRepository(fake_db)
    drive_service = _FakeDriveService()
    drive_storage = DriveStorage(service=drive_service, root_folder_id="root-1")
    whatsapp = _FakeWhatsAppClient(
        media_map={"media-capture-1": (b"\xff\xd8\xff\xe0pago-movil-capture", "image/jpeg")}
    )

    extractor = _ScriptedExtractor(
        [
            # Paso 1: Mensaje con capture de abono
            ExtractionResult(
                intent=IntentType.REGISTRAR_MOVIMIENTO,
                movimiento=ExtractedMovement(
                    tipo=TipoTransaccion.ABONO_RECIBIDO,
                    alias="Maria Gomez",
                    monto=Decimal("100.00"),
                    moneda=MonedaTipo.USD,
                    referencia="PM-778899",
                    descripcion="Abono parcial",
                ),
                ocr_raw_json=OcrCaptureData(
                    monto=Decimal("100.00"),
                    moneda=MonedaTipo.USD,
                    referencia="PM-778899",
                    banco="Banesco",
                ),
            ),
            # Paso 3: Corrección de tasa personalizada
            ExtractionResult(
                intent=IntentType.EDITAR_BORRADOR,
                movimiento=ExtractedMovement(tasa_personalizada=Decimal("68.5000")),
            ),
        ]
    )

    handler = MessageFlowHandler(
        settings=_test_settings(),
        whatsapp=whatsapp,  # type: ignore[arg-type]
        debtor_repo=debtor_repo,
        tx_repo=tx_repo,
        rates_service=_FakeRatesService(),  # type: ignore[arg-type]
        extractor=extractor,  # type: ignore[arg-type]
        drive_storage=drive_storage,
    )

    # 1. Usuario envía capture + caption
    await handler.handle_message(
        IncomingWhatsAppMessage(
            wamid="wamid.flow.1",
            wa_id="584121234567",
            message_type="image",
            media_id="media-capture-1",
            mime_type="image/jpeg",
            caption="María me abonó 100$",
        )
    )
    assert len(whatsapp.sent_buttons) == 1
    draft_id = whatsapp.sent_buttons[0][2]
    assert "Tasa BCV: 52.5000" in whatsapp.sent_buttons[0][1]
    # Aún NO se sube a Drive hasta confirmar
    assert len(drive_service.files_resource.uploaded_files) == 0

    # Idempotencia: reenviar el mismo wamid no duplica borradores
    await handler.handle_message(
        IncomingWhatsAppMessage(
            wamid="wamid.flow.1",
            wa_id="584121234567",
            message_type="image",
            media_id="media-capture-1",
        )
    )
    assert len(fake_db.store["transacciones"]) == 1

    # 2. Usuario presiona botón Editar
    await handler.handle_message(
        IncomingWhatsAppMessage(
            wamid="wamid.flow.2",
            wa_id="584121234567",
            message_type="interactive",
            button_id=f"edit_{draft_id}",
            button_title="Editar",
        )
    )
    assert "Modo edición" in whatsapp.sent_texts[-1][1]

    # 3. Usuario corrige la tasa personalizada en lenguaje natural
    await handler.handle_message(
        IncomingWhatsAppMessage(
            wamid="wamid.flow.3",
            wa_id="584121234567",
            message_type="text",
            text="Ponle tasa personalizada 68.5",
        )
    )
    assert len(whatsapp.sent_buttons) == 2
    assert "Tasa personalizada: 68.5000" in whatsapp.sent_buttons[1][1]

    # 4. Usuario presiona Confirmar -> confirma en Supabase, sube capture a Drive y guarda evidencia
    await handler.handle_message(
        IncomingWhatsAppMessage(
            wamid="wamid.flow.4",
            wa_id="584121234567",
            message_type="interactive",
            button_id=f"confirm_{draft_id}",
            button_title="Confirmar",
        )
    )
    tx = tx_repo.get_by_id(UUID(draft_id))
    assert tx is not None
    assert tx.estado == EstadoTransaccion.CONFIRMED
    assert tx.tasa_personalizada == Decimal("68.5000")
    assert tx.tasa_bcv == Decimal("52.5000")
    assert tx.tasa_usdt_p2p == Decimal("61.8000")

    # Evidencia subida a Drive y registrada en Supabase con SHA-256 + OCR JSON
    assert len(drive_service.files_resource.uploaded_files) == 1
    assert len(fake_db.store["evidencias"]) == 1
    assert fake_db.store["evidencias"][0]["ocr_raw_json"]["banco"] == "Banesco"
    assert "https://drive.google.com/file/d/" in whatsapp.sent_texts[-1][1]

    # Frecuencia de uso del deudor incrementada y auditoría completa
    maria = debtor_repo.find_by_alias("Maria Gomez")
    assert maria is not None
    assert maria.debtor.frecuencia_uso == 1
    assert [a["accion"] for a in fake_db.store["auditoria"]] == [
        "create_draft",
        "edit_draft",
        "confirm",
    ]


@pytest.mark.asyncio
async def test_high_amount_requires_pin_and_cancel_skips_drive() -> None:
    fake_db = FakeSupabaseClient()
    debtor_repo = DebtorRepository(fake_db)
    tx_repo = TransactionRepository(fake_db)
    drive_service = _FakeDriveService()
    drive_storage = DriveStorage(service=drive_service, root_folder_id="root-1")
    whatsapp = _FakeWhatsAppClient(
        media_map={"media-cancel": (b"should-never-upload", "image/png")}
    )

    extractor = _ScriptedExtractor(
        [
            ExtractionResult(
                intent=IntentType.REGISTRAR_MOVIMIENTO,
                movimiento=ExtractedMovement(
                    tipo=TipoTransaccion.DEUDA_POR_COBRAR,
                    alias="Pedro",
                    monto=Decimal("500.00"),
                    moneda=MonedaTipo.USD,
                    referencia="ZELLE-500",
                ),
            ),
            ExtractionResult(
                intent=IntentType.REGISTRAR_MOVIMIENTO,
                movimiento=ExtractedMovement(
                    tipo=TipoTransaccion.SALIDA,
                    monto=Decimal("25.00"),
                    moneda=MonedaTipo.USD,
                ),
            ),
            ExtractionResult(
                intent=IntentType.ANULAR_MOVIMIENTO,
                consulta_referencia="ZELLE-500",
                motivo_anulacion="Duplicado",
            ),
        ]
    )

    handler = MessageFlowHandler(
        settings=_test_settings(pin="4829", threshold="200"),
        whatsapp=whatsapp,  # type: ignore[arg-type]
        debtor_repo=debtor_repo,
        tx_repo=tx_repo,
        rates_service=_FakeRatesService(),  # type: ignore[arg-type]
        extractor=extractor,  # type: ignore[arg-type]
        drive_storage=drive_storage,
    )

    # 1. Movimiento alto (500 USD > 200 USD) exige PIN al confirmar
    await handler.handle_message(
        IncomingWhatsAppMessage(
            wamid="wamid.hi.1",
            wa_id="584121234567",
            message_type="text",
            text="Le presté 500$ a Pedro ref ZELLE-500",
        )
    )
    high_tx_id = whatsapp.sent_buttons[0][2]

    await handler.handle_message(
        IncomingWhatsAppMessage(
            wamid="wamid.hi.2",
            wa_id="584121234567",
            message_type="interactive",
            button_id=f"confirm_{high_tx_id}",
        )
    )
    assert "PIN" in whatsapp.sent_texts[-1][1]
    assert tx_repo.get_by_id(UUID(high_tx_id)).estado == EstadoTransaccion.PENDING  # type: ignore[union-attr]

    # PIN erróneo no confirma
    await handler.handle_message(
        IncomingWhatsAppMessage(
            wamid="wamid.hi.3",
            wa_id="584121234567",
            message_type="text",
            text="0000",
        )
    )
    assert "incorrecto" in whatsapp.sent_texts[-1][1].lower()

    # PIN correcto sí confirma
    await handler.handle_message(
        IncomingWhatsAppMessage(
            wamid="wamid.hi.4",
            wa_id="584121234567",
            message_type="text",
            text="4829",
        )
    )
    assert tx_repo.get_by_id(UUID(high_tx_id)).estado == EstadoTransaccion.CONFIRMED  # type: ignore[union-attr]

    # 2. Borrador con capture cancelado NO sube nada a Drive
    await handler.handle_message(
        IncomingWhatsAppMessage(
            wamid="wamid.cancel.1",
            wa_id="584121234567",
            message_type="image",
            media_id="media-cancel",
            caption="Gasto 25$",
        )
    )
    cancel_tx_id = whatsapp.sent_buttons[1][2]
    await handler.handle_message(
        IncomingWhatsAppMessage(
            wamid="wamid.cancel.2",
            wa_id="584121234567",
            message_type="interactive",
            button_id=f"cancel_{cancel_tx_id}",
        )
    )
    assert tx_repo.get_by_id(UUID(cancel_tx_id)).estado == EstadoTransaccion.CANCELLED  # type: ignore[union-attr]
    assert len(drive_service.files_resource.uploaded_files) == 0

    # 3. Anular movimiento confirmado exige PIN y marca voided sin DELETE
    await handler.handle_message(
        IncomingWhatsAppMessage(
            wamid="wamid.void.1",
            wa_id="584121234567",
            message_type="text",
            text="Anula la transacción ZELLE-500 por duplicado",
        )
    )
    assert "PIN" in whatsapp.sent_texts[-1][1]

    await handler.handle_message(
        IncomingWhatsAppMessage(
            wamid="wamid.void.2",
            wa_id="584121234567",
            message_type="text",
            text="4829",
        )
    )
    assert tx_repo.get_by_id(UUID(high_tx_id)).estado == EstadoTransaccion.VOIDED  # type: ignore[union-attr]


@pytest.mark.asyncio
async def test_queries_balance_list_debtors_and_view_evidence() -> None:
    fake_db = FakeSupabaseClient()
    debtor_repo = DebtorRepository(fake_db)
    tx_repo = TransactionRepository(fake_db)
    drive_storage = DriveStorage(service=_FakeDriveService(), root_folder_id="root-1")
    whatsapp = _FakeWhatsAppClient()

    carlos = debtor_repo.create("Carlos")
    fake_db.store["v_saldos_deudores"].append(
        {
            "deudor_id": str(carlos.id),
            "alias_principal": "Carlos",
            "moneda": "USD",
            "total_por_cobrar": "120.00",
            "total_abonos_recibidos": "20.00",
            "saldo_por_cobrar": "100.00",
            "total_por_pagar": "0.00",
            "total_abonos_realizados": "0.00",
            "saldo_por_pagar": "0.00",
            "saldo_neto": "100.00",
        }
    )

    extractor = _ScriptedExtractor(
        [
            ExtractionResult(intent=IntentType.CONSULTAR_SALDO, consulta_alias="Carlos"),
            ExtractionResult(intent=IntentType.LISTAR_DEUDORES),
        ]
    )
    handler = MessageFlowHandler(
        settings=_test_settings(),
        whatsapp=whatsapp,  # type: ignore[arg-type]
        debtor_repo=debtor_repo,
        tx_repo=tx_repo,
        rates_service=_FakeRatesService(),  # type: ignore[arg-type]
        extractor=extractor,  # type: ignore[arg-type]
        drive_storage=drive_storage,
    )

    await handler.handle_message(
        IncomingWhatsAppMessage(
            wamid="wamid.q.1",
            wa_id="584121234567",
            message_type="text",
            text="¿Cuánto me debe Carlos?",
        )
    )
    assert "100.00" in whatsapp.sent_texts[-1][1]

    await handler.handle_message(
        IncomingWhatsAppMessage(
            wamid="wamid.q.2",
            wa_id="584121234567",
            message_type="text",
            text="Lista todos mis deudores",
        )
    )
    assert "Carlos (USD)" in whatsapp.sent_texts[-1][1]
