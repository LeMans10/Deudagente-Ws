"""Pruebas para balance de divisas (USD/USDT), Google Sheets FX y recordatorios de cobro."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from app.ai.schemas import (
    ExtractedMovement,
    ExtractedReminder,
    ExtractionResult,
    IntentType,
)
from app.db.debtors import DebtorRepository
from app.db.models import (
    EstadoRecordatorio,
    MonedaTipo,
    RecurrenciaRecordatorio,
    ReminderCreate,
    TipoTransaccion,
    TransactionCreate,
)
from app.db.reminders import ReminderRepository
from app.db.transactions import TransactionRepository
from app.drive.sheets import (
    MOVIMIENTOS_HEADERS,
    MOVIMIENTOS_SHEET,
    RESUMEN_SHEET,
    SPREADSHEET_MIME_TYPE,
    FxSheetsLedger,
)
from app.drive.storage import DriveStorage
from app.handlers.message_flow import MessageFlowHandler
from app.whatsapp.client import IncomingWhatsAppMessage
from scripts.send_reminders import dispatch_due_reminders
from tests.test_db import FakeSupabaseClient
from tests.test_drive import _FakeDriveService
from tests.test_message_flow import (
    _FakeRatesService,
    _FakeWhatsAppClient,
    _ScriptedExtractor,
    _test_settings,
)


class _Exec:
    def __init__(self, result: Any) -> None:
        self._result = result

    def execute(self) -> Any:
        return self._result


class _FakeSheetsValues:
    def __init__(self) -> None:
        self.appended_rows: list[tuple[str, list[list[Any]]]] = []
        self.updated_ranges: dict[str, list[list[Any]]] = {}

    def get(self, spreadsheetId: str, range: str) -> _Exec:  # noqa: A002, N803
        values = self.updated_ranges.get(range, [])
        return _Exec({"values": values})

    def append(
        self,
        spreadsheetId: str,  # noqa: N803
        range: str,  # noqa: A002
        valueInputOption: str,  # noqa: N803
        insertDataOption: str,  # noqa: N803
        body: dict[str, Any],
    ) -> _Exec:
        rows = body.get("values", [])
        self.appended_rows.append((range, rows))
        row_idx = len(self.appended_rows) + 1
        return _Exec({"updates": {"updatedRange": f"{MOVIMIENTOS_SHEET}!A{row_idx}:M{row_idx}"}})

    def update(
        self,
        spreadsheetId: str,  # noqa: N803
        range: str,  # noqa: A002
        valueInputOption: str,  # noqa: N803
        body: dict[str, Any],
    ) -> _Exec:
        self.updated_ranges[range] = body.get("values", [])
        return _Exec({"updatedRange": range})


class _FakeSpreadsheetsResource:
    def __init__(self) -> None:
        self.values_api = _FakeSheetsValues()
        self.sheet_titles: list[str] = ["Sheet1"]
        self.batch_updates: list[dict[str, Any]] = []

    def get(self, spreadsheetId: str, fields: str = "") -> _Exec:  # noqa: N803
        return _Exec(
            {
                "sheets": [
                    {"properties": {"sheetId": idx, "title": title}}
                    for idx, title in enumerate(self.sheet_titles)
                ]
            }
        )

    def batchUpdate(self, spreadsheetId: str, body: dict[str, Any]) -> _Exec:  # noqa: N802, N803
        self.batch_updates.append(body)
        for req in body.get("requests", []):
            if "updateSheetProperties" in req:
                self.sheet_titles[0] = req["updateSheetProperties"]["properties"]["title"]
            elif "addSheet" in req:
                self.sheet_titles.append(req["addSheet"]["properties"]["title"])
        return _Exec({})

    def values(self) -> _FakeSheetsValues:
        return self.values_api


class _FakeSheetsService:
    def __init__(self) -> None:
        self.spreadsheets_api = _FakeSpreadsheetsResource()

    def spreadsheets(self) -> _FakeSpreadsheetsResource:
        return self.spreadsheets_api


class _TemplateTrackingWhatsApp(_FakeWhatsAppClient):
    def __init__(self) -> None:
        super().__init__()
        self.sent_templates: list[tuple[str, str, str, list[str] | None]] = []

    async def send_template(
        self,
        to_wa_id: str,
        template_name: str,
        language_code: str = "es",
        body_parameters: list[str] | None = None,
    ) -> dict[str, Any]:
        self.sent_templates.append((to_wa_id, template_name, language_code, body_parameters))
        return {"ok": True}


def test_migration_002_contains_fx_and_reminders_objects() -> None:
    sql = Path("migrations/002_fx_and_reminders.sql").read_text(encoding="utf-8")
    for required in (
        "ALTER TYPE tipo_transaccion ADD VALUE IF NOT EXISTS 'compra_divisa'",
        "ALTER TYPE tipo_transaccion ADD VALUE IF NOT EXISTS 'venta_divisa'",
        "CREATE TABLE IF NOT EXISTS recordatorios_cobro",
        "CREATE OR REPLACE VIEW v_balance_divisas",
        "ALTER TABLE recordatorios_cobro ENABLE ROW LEVEL SECURITY",
    ):
        assert required in sql


def test_fx_balance_calculations_and_google_sheets_sync() -> None:
    fake_db = FakeSupabaseClient()
    tx_repo = TransactionRepository(fake_db)
    drive_service = _FakeDriveService()
    drive_storage = DriveStorage(service=drive_service, root_folder_id="root-fx")
    sheets_service = _FakeSheetsService()
    ledger = FxSheetsLedger(drive_storage=drive_storage, sheets_service=sheets_service)

    # Compra 100 USD a 60.00 VES -> 6000 VES
    d1 = tx_repo.create_draft(
        TransactionCreate(
            wamid="wamid.fx.1",
            tipo=TipoTransaccion.COMPRA_DIVISA,
            monto=Decimal("100.00"),
            moneda=MonedaTipo.USD,
            tasa_bcv=Decimal("52.0000"),
            tasa_usdt_p2p=Decimal("60.5000"),
            tasa_personalizada=Decimal("60.0000"),
            referencia="FX-BUY-1",
        )
    )
    c1 = tx_repo.confirm_atomic(d1.id)

    # Compra 50 USDT a 62.00 VES -> 3100 VES
    d2 = tx_repo.create_draft(
        TransactionCreate(
            wamid="wamid.fx.2",
            tipo=TipoTransaccion.COMPRA_DIVISA,
            monto=Decimal("50.00"),
            moneda=MonedaTipo.USDT,
            tasa_bcv=Decimal("52.0000"),
            tasa_usdt_p2p=Decimal("62.0000"),
            tasa_personalizada=Decimal("62.0000"),
        )
    )
    c2 = tx_repo.confirm_atomic(d2.id)

    # Venta 80 USD a 65.00 VES -> 5200 VES (spread USD = +5.00 VES, ganancia = 400.00 VES)
    d3 = tx_repo.create_draft(
        TransactionCreate(
            wamid="wamid.fx.3",
            tipo=TipoTransaccion.VENTA_DIVISA,
            monto=Decimal("80.00"),
            moneda=MonedaTipo.USD,
            tasa_bcv=Decimal("52.0000"),
            tasa_usdt_p2p=Decimal("64.5000"),
            tasa_personalizada=Decimal("65.0000"),
            referencia="FX-SELL-1",
        )
    )
    c3 = tx_repo.confirm_atomic(d3.id)

    summary = tx_repo.get_fx_balance()
    assert summary.total_comprado_usd_equiv == Decimal("150.00")
    assert summary.total_vendido_usd_equiv == Decimal("80.00")
    assert summary.saldo_neto_usd_equiv == Decimal("70.00")
    assert summary.ves_gastado_compras == Decimal("9100.00")
    assert summary.ves_recibido_ventas == Decimal("5200.00")

    usd_bal = next(b for b in summary.by_currency if b.moneda == MonedaTipo.USD)
    assert usd_bal.saldo_neto_divisa == Decimal("20.00")
    assert usd_bal.tasa_promedio_compra == Decimal("60.0000")
    assert usd_bal.tasa_promedio_venta == Decimal("65.0000")
    assert usd_bal.spread_promedio_ves == Decimal("5.0000")
    assert usd_bal.ganancia_realizada_ves == Decimal("400.00")

    # Sincronizar con Google Sheets (crea hoja en FinanzasBot/, agrega filas y actualiza Resumen)
    sync1 = ledger.record_fx_transaction(c1, summary)
    sync2 = ledger.record_fx_transaction(c2, summary)
    sync3 = ledger.record_fx_transaction(c3, summary)

    assert sync1.spreadsheet_id == sync2.spreadsheet_id == sync3.spreadsheet_id
    assert sync1.spreadsheet_url.startswith("https://docs.google.com/spreadsheets/d/")
    assert sheets_service.spreadsheets_api.sheet_titles == [MOVIMIENTOS_SHEET, RESUMEN_SHEET]
    assert sheets_service.spreadsheets_api.values_api.updated_ranges[
        f"{MOVIMIENTOS_SHEET}!A1:M1"
    ] == [MOVIMIENTOS_HEADERS]
    assert len(sheets_service.spreadsheets_api.values_api.appended_rows) == 3

    # Verifica que el último archivo creado en Drive fue el Google Sheet dentro de FinanzasBot
    assert any(
        f["name"] == "Balance_Divisas_USD_USDT"
        and f.get("mimetype") != SPREADSHEET_MIME_TYPE
        for f in drive_service.files_resource.uploaded_files
    )


@pytest.mark.asyncio
async def test_e2e_fx_flow_and_collection_reminders_in_message_handler() -> None:
    fake_db = FakeSupabaseClient()
    debtor_repo = DebtorRepository(fake_db)
    tx_repo = TransactionRepository(fake_db)
    reminder_repo = ReminderRepository(fake_db)
    drive_service = _FakeDriveService()
    drive_storage = DriveStorage(service=drive_service, root_folder_id="root-e2e")
    sheets_service = _FakeSheetsService()
    fx_sheets = FxSheetsLedger(drive_storage=drive_storage, sheets_service=sheets_service)
    whatsapp = _FakeWhatsAppClient()

    scheduled = datetime(2026, 12, 5, 14, 0, tzinfo=UTC)  # 10:00 AM VET
    extractor = _ScriptedExtractor(
        [
            ExtractionResult(
                intent=IntentType.REGISTRAR_MOVIMIENTO,
                movimiento=ExtractedMovement(
                    tipo=TipoTransaccion.COMPRA_DIVISA,
                    monto=Decimal("120.00"),
                    moneda=MonedaTipo.USDT,
                    tasa_personalizada=Decimal("64.5000"),
                    referencia="BIN-9988",
                    descripcion="Compra Binance P2P",
                ),
            ),
            ExtractionResult(intent=IntentType.CONSULTAR_BALANCE_DIVISAS),
            ExtractionResult(
                intent=IntentType.CREAR_RECORDATORIO,
                recordatorio=ExtractedReminder(
                    alias="Juan Perez",
                    programado_para=scheduled,
                    monto_esperado=Decimal("75.00"),
                    moneda=MonedaTipo.USD,
                    mensaje="Cobrar cuota préstamo",
                    recurrencia=RecurrenciaRecordatorio.WEEKLY,
                ),
            ),
            ExtractionResult(intent=IntentType.LISTAR_RECORDATORIOS),
            ExtractionResult(
                intent=IntentType.CANCELAR_RECORDATORIO,
                recordatorio=ExtractedReminder(alias="Juan Perez"),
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
        reminder_repo=reminder_repo,
        fx_sheets=fx_sheets,
    )

    # 1. Registrar compra de USDT -> confirmar -> respaldo automático en Google Sheets
    await handler.handle_message(
        IncomingWhatsAppMessage(
            wamid="wamid.fxflow.1",
            wa_id="584121234567",
            message_type="text",
            text="Compré 120 USDT a tasa 64.5 ref BIN-9988",
        )
    )
    tx_id = whatsapp.sent_buttons[0][2]
    assert "Equivalente VES: 7740.00 VES" in whatsapp.sent_buttons[0][1]

    await handler.handle_message(
        IncomingWhatsAppMessage(
            wamid="wamid.fxflow.2",
            wa_id="584121234567",
            message_type="interactive",
            button_id=f"confirm_{tx_id}",
        )
    )
    assert "Respaldo Google Sheets: https://docs.google.com/spreadsheets/d/" in (
        whatsapp.sent_texts[-1][1]
    )
    assert len(sheets_service.spreadsheets_api.values_api.appended_rows) == 1

    # 2. Consultar balance de divisas
    await handler.handle_message(
        IncomingWhatsAppMessage(
            wamid="wamid.fxflow.3",
            wa_id="584121234567",
            message_type="text",
            text="¿Cómo va mi balance de dólares?",
        )
    )
    assert "[USDT]" in whatsapp.sent_texts[-1][1]
    assert "120.00" in whatsapp.sent_texts[-1][1]
    assert "https://docs.google.com/spreadsheets/d/" in whatsapp.sent_texts[-1][1]

    # 3. Crear recordatorio semanal -> listar -> cancelar
    await handler.handle_message(
        IncomingWhatsAppMessage(
            wamid="wamid.rem.1",
            wa_id="584121234567",
            message_type="text",
            text="Recuérdame cobrarle 75$ a Juan Perez cada semana desde el sábado a las 10am",
        )
    )
    assert "Recordatorio de cobro programado" in whatsapp.sent_texts[-1][1]
    assert len(reminder_repo.list_pending()) == 1

    await handler.handle_message(
        IncomingWhatsAppMessage(
            wamid="wamid.rem.2",
            wa_id="584121234567",
            message_type="text",
            text="¿Qué recordatorios tengo?",
        )
    )
    assert "Juan Perez" in whatsapp.sent_texts[-1][1]
    assert "Semanal" in whatsapp.sent_texts[-1][1]

    await handler.handle_message(
        IncomingWhatsAppMessage(
            wamid="wamid.rem.3",
            wa_id="584121234567",
            message_type="text",
            text="Cancela el recordatorio de Juan Perez",
        )
    )
    assert len(reminder_repo.list_pending()) == 0


@pytest.mark.asyncio
async def test_reminder_dispatcher_sends_template_and_reschedules_recurring() -> None:
    fake_db = FakeSupabaseClient()
    debtor_repo = DebtorRepository(fake_db)
    tx_repo = TransactionRepository(fake_db)
    reminder_repo = ReminderRepository(fake_db)

    maria = debtor_repo.create("Maria Gomez")
    fake_db.store["v_saldos_deudores"].append(
        {
            "deudor_id": str(maria.id),
            "alias_principal": "Maria Gomez",
            "moneda": "USD",
            "total_por_cobrar": "90.00",
            "total_abonos_recibidos": "0.00",
            "saldo_por_cobrar": "90.00",
            "total_por_pagar": "0.00",
            "total_abonos_realizados": "0.00",
            "saldo_por_pagar": "0.00",
            "saldo_neto": "90.00",
        }
    )

    now = datetime(2026, 12, 4, 14, 0, tzinfo=UTC)
    r_once = reminder_repo.create(
        ReminderCreate(
            deudor_id=maria.id,
            mensaje="Cobrar saldo pendiente",
            programado_para=now - timedelta(minutes=15),
            recurrencia=RecurrenciaRecordatorio.ONCE,
        )
    )
    r_weekly = reminder_repo.create(
        ReminderCreate(
            deudor_id=maria.id,
            monto_esperado=Decimal("30.00"),
            moneda=MonedaTipo.USD,
            mensaje="Cuota semanal",
            programado_para=now - timedelta(minutes=5),
            recurrencia=RecurrenciaRecordatorio.WEEKLY,
        )
    )
    # Recordatorio futuro (no debe dispararse aún)
    r_future = reminder_repo.create(
        ReminderCreate(
            deudor_id=maria.id,
            programado_para=now + timedelta(hours=3),
            recurrencia=RecurrenciaRecordatorio.ONCE,
        )
    )

    settings = _test_settings().model_copy(
        update={
            "WHATSAPP_REMINDER_TEMPLATE_NAME": "recordatorio_cobro",
            "WHATSAPP_REMINDER_TEMPLATE_LANG": "es",
        }
    )
    whatsapp = _TemplateTrackingWhatsApp()

    summary = await dispatch_due_reminders(
        settings=settings,
        reminder_repo=reminder_repo,
        debtor_repo=debtor_repo,
        tx_repo=tx_repo,
        whatsapp=whatsapp,
        now_utc=now,
    )

    assert summary.due_count == 2
    assert summary.sent_count == 2
    assert summary.failed_count == 0
    assert len(whatsapp.sent_templates) == 2

    # Primer envío usa el saldo confirmado de v_saldos_deudores (90.00 USD)
    assert whatsapp.sent_templates[0][1] == "recordatorio_cobro"
    assert whatsapp.sent_templates[0][3] == [
        "Maria Gomez",
        "90.00 USD",
        "Cobrar saldo pendiente",
    ]
    # Segundo envío usa monto_esperado (30.00 USD)
    assert whatsapp.sent_templates[1][3] == ["Maria Gomez", "30.00 USD", "Cuota semanal"]

    # El único pasa a SENT; el semanal permanece PENDING reprogramado +7 días; el futuro intacto
    updated_once = reminder_repo.get_by_id(UUID(str(r_once.id)))
    updated_weekly = reminder_repo.get_by_id(UUID(str(r_weekly.id)))
    updated_future = reminder_repo.get_by_id(UUID(str(r_future.id)))
    assert updated_once is not None
    assert updated_once.estado == EstadoRecordatorio.SENT
    assert updated_weekly is not None
    assert updated_weekly.estado == EstadoRecordatorio.PENDING
    assert updated_weekly.programado_para == (now - timedelta(minutes=5)) + timedelta(days=7)
    assert updated_future is not None
    assert updated_future.estado == EstadoRecordatorio.PENDING
