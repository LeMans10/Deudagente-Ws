"""Respaldo automático en Google Sheets del balance de compra y venta de divisas (USD/USDT)."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from zoneinfo import ZoneInfo

from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from pydantic import BaseModel, Field

from app.config import Settings
from app.core.logging import get_logger
from app.db.models import FxBalanceSummary, TipoTransaccion, Transaction
from app.drive.storage import DRIVE_SCOPE, GOOGLE_TOKEN_URI, DriveStorage

logger = get_logger(__name__)

SPREADSHEET_MIME_TYPE = "application/vnd.google-apps.spreadsheet"
DEFAULT_FX_SPREADSHEET_NAME = "Balance_Divisas_USD_USDT"
MOVIMIENTOS_SHEET = "Movimientos"
RESUMEN_SHEET = "Resumen"
CARACAS_TZ = ZoneInfo("America/Caracas")
MONEY_QUANTUM = Decimal("0.01")

MOVIMIENTOS_HEADERS: list[str] = [
    "Fecha (VET)",
    "ID Tx",
    "Tipo",
    "Moneda",
    "Monto Divisa",
    "Tasa Aplicada (VES)",
    "Total VES",
    "Tasa BCV",
    "Tasa Binance P2P",
    "Contraparte",
    "Referencia",
    "Descripción",
    "Estado",
]

RESUMEN_HEADERS: list[str] = [
    "Divisa",
    "Total Comprado",
    "Total Vendido",
    "Saldo Neto",
    "VES Gastado Compras",
    "VES Recibido Ventas",
    "Tasa Prom. Compra",
    "Tasa Prom. Venta",
    "Spread Prom. (VES)",
    "Ganancia Realizada (VES)",
    "Actualizado (VET)",
]


class SheetSyncResult(BaseModel):
    """Resultado de sincronización de una operación FX con Google Sheets."""

    spreadsheet_id: str = Field(..., min_length=1)
    spreadsheet_url: str = Field(..., min_length=1)
    appended_range: str | None = None
    updated_summary: bool = True


def build_sheets_service(settings: Settings) -> Any:
    """Construye el cliente Google Sheets API v4 reutilizando el Refresh Token `drive.file`."""
    credentials = Credentials(  # type: ignore[no-untyped-call]
        token=None,
        refresh_token=settings.GDRIVE_REFRESH_TOKEN.get_secret_value(),
        token_uri=GOOGLE_TOKEN_URI,
        client_id=settings.GDRIVE_CLIENT_ID,
        client_secret=settings.GDRIVE_CLIENT_SECRET.get_secret_value(),
        scopes=[DRIVE_SCOPE],
    )
    return build("sheets", "v4", credentials=credentials, cache_discovery=False)


def _fmt_dec(value: Decimal | None, places: str = "0.01") -> str:
    if value is None:
        return ""
    return str(value.quantize(Decimal(places), rounding=ROUND_HALF_UP))


class FxSheetsLedger:
    """Gestiona una hoja de Google Sheets en `FinanzasBot/` para compra/venta de USD y USDT."""

    def __init__(
        self,
        drive_storage: DriveStorage,
        sheets_service: Any,
        spreadsheet_id: str | None = None,
        spreadsheet_name: str = DEFAULT_FX_SPREADSHEET_NAME,
    ) -> None:
        self._drive_storage = drive_storage
        self._sheets = sheets_service
        self._spreadsheet_id = spreadsheet_id
        self._spreadsheet_name = spreadsheet_name
        self._initialized = False

    def ensure_spreadsheet(self) -> tuple[str, str]:
        """Localiza o crea de forma idempotente la hoja Google Sheets en `FinanzasBot/`."""
        if not self._spreadsheet_id:
            app_folder_id = self._drive_storage.ensure_folder_path(
                [self._drive_storage.app_folder_name]
            )
            self._spreadsheet_id = self._find_or_create_spreadsheet(app_folder_id)

        if not self._initialized:
            self._ensure_worksheets_and_headers(self._spreadsheet_id)
            self._initialized = True

        url = f"https://docs.google.com/spreadsheets/d/{self._spreadsheet_id}/edit"
        return self._spreadsheet_id, url

    def get_spreadsheet_url(self) -> str:
        """Retorna el enlace privado de la hoja de balance de divisas."""
        _, url = self.ensure_spreadsheet()
        return url

    def record_fx_transaction(
        self,
        tx: Transaction,
        summary: FxBalanceSummary,
        alias: str | None = None,
    ) -> SheetSyncResult:
        """Agrega una fila de compra/venta confirmada y actualiza la pestaña `Resumen`."""
        spreadsheet_id, spreadsheet_url = self.ensure_spreadsheet()

        local_dt = tx.fecha_movimiento.astimezone(CARACAS_TZ).strftime("%Y-%m-%d %H:%M")
        tasa_efectiva = tx.tasa_personalizada or tx.tasa_usdt_p2p or tx.tasa_bcv
        total_ves = (
            (tx.monto * tasa_efectiva).quantize(MONEY_QUANTUM, rounding=ROUND_HALF_UP)
            if tasa_efectiva is not None
            else None
        )
        tipo_label = "Compra" if tx.tipo == TipoTransaccion.COMPRA_DIVISA else "Venta"

        row = [
            local_dt,
            str(tx.id)[:8],
            tipo_label,
            tx.moneda.value,
            _fmt_dec(tx.monto, "0.01"),
            _fmt_dec(tasa_efectiva, "0.0001"),
            _fmt_dec(total_ves, "0.01"),
            _fmt_dec(tx.tasa_bcv, "0.0001"),
            _fmt_dec(tx.tasa_usdt_p2p, "0.0001"),
            alias or "",
            tx.referencia or "",
            tx.descripcion or "",
            tx.estado.value,
        ]

        append_resp = (
            self._sheets.spreadsheets()
            .values()
            .append(
                spreadsheetId=spreadsheet_id,
                range=f"{MOVIMIENTOS_SHEET}!A:M",
                valueInputOption="USER_ENTERED",
                insertDataOption="INSERT_ROWS",
                body={"values": [row]},
            )
            .execute()
        )
        appended_range = str(
            append_resp.get("updates", {}).get("updatedRange", f"{MOVIMIENTOS_SHEET}!A:M")
        )

        self.sync_summary(summary)
        logger.info(
            "Operación FX sincronizada en Google Sheets",
            extra={"tx_id": str(tx.id), "range": appended_range},
        )
        return SheetSyncResult(
            spreadsheet_id=spreadsheet_id,
            spreadsheet_url=spreadsheet_url,
            appended_range=appended_range,
            updated_summary=True,
        )

    def sync_summary(self, summary: FxBalanceSummary) -> None:
        """Sobrescribe la tabla consolidada de la pestaña `Resumen` con valores exactos."""
        spreadsheet_id, _ = self.ensure_spreadsheet()
        now_local = datetime.now(UTC).astimezone(CARACAS_TZ).strftime("%Y-%m-%d %H:%M")

        rows: list[list[str]] = [RESUMEN_HEADERS]
        for item in summary.by_currency:
            rows.append(
                [
                    item.moneda.value,
                    _fmt_dec(item.total_comprado, "0.01"),
                    _fmt_dec(item.total_vendido, "0.01"),
                    _fmt_dec(item.saldo_neto_divisa, "0.01"),
                    _fmt_dec(item.ves_gastado_compras, "0.01"),
                    _fmt_dec(item.ves_recibido_ventas, "0.01"),
                    _fmt_dec(item.tasa_promedio_compra, "0.0001"),
                    _fmt_dec(item.tasa_promedio_venta, "0.0001"),
                    _fmt_dec(item.spread_promedio_ves, "0.0001"),
                    _fmt_dec(item.ganancia_realizada_ves, "0.01"),
                    now_local,
                ]
            )

        rows.append(
            [
                "TOTAL (USD+USDT)",
                _fmt_dec(summary.total_comprado_usd_equiv, "0.01"),
                _fmt_dec(summary.total_vendido_usd_equiv, "0.01"),
                _fmt_dec(summary.saldo_neto_usd_equiv, "0.01"),
                _fmt_dec(summary.ves_gastado_compras, "0.01"),
                _fmt_dec(summary.ves_recibido_ventas, "0.01"),
                _fmt_dec(summary.tasa_promedio_compra, "0.0001"),
                _fmt_dec(summary.tasa_promedio_venta, "0.0001"),
                _fmt_dec(summary.spread_promedio_ves, "0.0001"),
                _fmt_dec(summary.ganancia_realizada_ves, "0.01"),
                now_local,
            ]
        )

        self._sheets.spreadsheets().values().update(
            spreadsheetId=spreadsheet_id,
            range=f"{RESUMEN_SHEET}!A1:K{len(rows)}",
            valueInputOption="USER_ENTERED",
            body={"values": rows},
        ).execute()

    def _find_or_create_spreadsheet(self, parent_folder_id: str) -> str:
        drive_service = self._drive_storage.drive_service
        escaped_name = self._spreadsheet_name.replace("\\", "\\\\").replace("'", "\\'")
        query = (
            f"name = '{escaped_name}' "
            f"and mimeType = '{SPREADSHEET_MIME_TYPE}' "
            f"and '{parent_folder_id}' in parents "
            "and trashed = false"
        )
        list_resp = (
            drive_service.files()
            .list(
                q=query,
                spaces="drive",
                fields="files(id, name)",
                pageSize=1,
            )
            .execute()
        )
        files = list_resp.get("files", [])
        if files:
            return str(files[0]["id"])

        created = (
            drive_service.files()
            .create(
                body={
                    "name": self._spreadsheet_name,
                    "mimeType": SPREADSHEET_MIME_TYPE,
                    "parents": [parent_folder_id],
                },
                fields="id",
            )
            .execute()
        )
        spreadsheet_id = str(created["id"])
        logger.info(
            "Hoja Google Sheets de balance FX creada",
            extra={"spreadsheet_name": self._spreadsheet_name},
        )
        return spreadsheet_id

    def _ensure_worksheets_and_headers(self, spreadsheet_id: str) -> None:
        meta = (
            self._sheets.spreadsheets()
            .get(
                spreadsheetId=spreadsheet_id,
                fields="sheets(properties(sheetId,title))",
            )
            .execute()
        )
        sheets = meta.get("sheets", [])
        existing_titles = {s["properties"]["title"] for s in sheets}

        requests: list[dict[str, Any]] = []
        if MOVIMIENTOS_SHEET not in existing_titles:
            if sheets and sheets[0]["properties"]["title"] in ("Sheet1", "Hoja 1"):
                requests.append(
                    {
                        "updateSheetProperties": {
                            "properties": {
                                "sheetId": sheets[0]["properties"]["sheetId"],
                                "title": MOVIMIENTOS_SHEET,
                            },
                            "fields": "title",
                        }
                    }
                )
            else:
                requests.append({"addSheet": {"properties": {"title": MOVIMIENTOS_SHEET}}})

        if RESUMEN_SHEET not in existing_titles:
            requests.append({"addSheet": {"properties": {"title": RESUMEN_SHEET}}})

        if requests:
            self._sheets.spreadsheets().batchUpdate(
                spreadsheetId=spreadsheet_id,
                body={"requests": requests},
            ).execute()

        # Verificar/escribir encabezados de Movimientos si A1 está vacío
        header_resp = (
            self._sheets.spreadsheets()
            .values()
            .get(spreadsheetId=spreadsheet_id, range=f"{MOVIMIENTOS_SHEET}!A1:M1")
            .execute()
        )
        if not header_resp.get("values"):
            self._sheets.spreadsheets().values().update(
                spreadsheetId=spreadsheet_id,
                range=f"{MOVIMIENTOS_SHEET}!A1:M1",
                valueInputOption="USER_ENTERED",
                body={"values": [MOVIMIENTOS_HEADERS]},
            ).execute()
