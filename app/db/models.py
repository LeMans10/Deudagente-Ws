"""Modelos de dominio financieros con precisión Decimal y fechas ISO 8601 UTC."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


class TipoTransaccion(StrEnum):
    """Tipos de movimiento financiero soportados."""

    DEUDA_POR_COBRAR = "deuda_por_cobrar"
    DEUDA_POR_PAGAR = "deuda_por_pagar"
    ABONO_RECIBIDO = "abono_recibido"
    ABONO_REALIZADO = "abono_realizado"
    ENTRADA = "entrada"
    SALIDA = "salida"
    COMPRA_DIVISA = "compra_divisa"
    VENTA_DIVISA = "venta_divisa"


class EstadoRecordatorio(StrEnum):
    """Estados de un recordatorio de cobro."""

    PENDING = "pending"
    SENT = "sent"
    COMPLETED = "completed"
    CANCELLED = "cancelled"


class RecurrenciaRecordatorio(StrEnum):
    """Frecuencia de repetición de un recordatorio de cobro."""

    ONCE = "once"
    DAILY = "daily"
    WEEKLY = "weekly"
    MONTHLY = "monthly"


class MonedaTipo(StrEnum):
    """Códigos de moneda permitidos (ISO 4217 + USDT)."""

    USD = "USD"
    VES = "VES"
    USDT = "USDT"


class EstadoTransaccion(StrEnum):
    """Ciclo de vida inmutable de una transacción."""

    PENDING = "pending"
    CONFIRMED = "confirmed"
    VOIDED = "voided"
    CANCELLED = "cancelled"


def _to_decimal(value: Any) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, Decimal):
        return value
    if isinstance(value, (int, str)):
        return Decimal(str(value))
    if isinstance(value, float):
        return Decimal(str(value))
    raise ValueError(f"No se puede convertir a Decimal: {value!r}")


class Debtor(BaseModel):
    """Entidad de deudor/contacto frecuente en `deudores`."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    alias_principal: str
    apodos: list[str] = Field(default_factory=list)
    frecuencia_uso: int = 0
    ultima_actividad: datetime | None = None
    created_at: datetime


class DebtorMatch(BaseModel):
    """Resultado de resolución de alias con origen y puntaje de similitud."""

    debtor: Debtor
    match_type: str = Field(..., description="exact | nickname | trigram")
    similarity: float = Field(..., ge=0.0, le=1.0)


class TransactionCreate(BaseModel):
    """Datos para crear un borrador (`pending`) en `transacciones`."""

    wamid: str = Field(..., min_length=1)
    deudor_id: UUID | None = None
    deuda_padre_id: UUID | None = None
    tipo: TipoTransaccion
    monto: Decimal = Field(..., gt=Decimal("0"))
    moneda: MonedaTipo
    fecha_movimiento: datetime = Field(default_factory=lambda: datetime.now(UTC))
    referencia: str | None = None
    descripcion: str | None = None
    tasa_bcv: Decimal | None = Field(default=None, gt=Decimal("0"))
    tasa_usdt_p2p: Decimal | None = Field(default=None, gt=Decimal("0"))
    tasa_personalizada: Decimal | None = Field(default=None, gt=Decimal("0"))

    @field_validator("monto", "tasa_bcv", "tasa_usdt_p2p", "tasa_personalizada", mode="before")
    @classmethod
    def _coerce_decimal(cls, value: Any) -> Decimal | None:
        return _to_decimal(value)

    def to_db_payload(self) -> dict[str, Any]:
        """Serializa el borrador a un diccionario listo para PostgREST/Supabase."""
        return {
            "wamid": self.wamid,
            "deudor_id": str(self.deudor_id) if self.deudor_id else None,
            "deuda_padre_id": str(self.deuda_padre_id) if self.deuda_padre_id else None,
            "tipo": self.tipo.value,
            "monto": str(self.monto.quantize(Decimal("0.01"))),
            "moneda": self.moneda.value,
            "fecha_movimiento": self.fecha_movimiento.astimezone(UTC).isoformat(),
            "referencia": self.referencia,
            "descripcion": self.descripcion,
            "tasa_bcv": (
                str(self.tasa_bcv.quantize(Decimal("0.0001")))
                if self.tasa_bcv is not None
                else None
            ),
            "tasa_usdt_p2p": (
                str(self.tasa_usdt_p2p.quantize(Decimal("0.0001")))
                if self.tasa_usdt_p2p is not None
                else None
            ),
            "tasa_personalizada": (
                str(self.tasa_personalizada.quantize(Decimal("0.0001")))
                if self.tasa_personalizada is not None
                else None
            ),
            "estado": EstadoTransaccion.PENDING.value,
        }


class TransactionDraftUpdate(BaseModel):
    """Campos editables sobre un borrador en estado `pending`."""

    deudor_id: UUID | None = None
    deuda_padre_id: UUID | None = None
    tipo: TipoTransaccion | None = None
    monto: Decimal | None = Field(default=None, gt=Decimal("0"))
    moneda: MonedaTipo | None = None
    fecha_movimiento: datetime | None = None
    referencia: str | None = None
    descripcion: str | None = None
    tasa_personalizada: Decimal | None = Field(default=None, gt=Decimal("0"))

    @field_validator("monto", "tasa_personalizada", mode="before")
    @classmethod
    def _coerce_decimal(cls, value: Any) -> Decimal | None:
        return _to_decimal(value)

    def to_db_payload(self) -> dict[str, Any]:
        """Serializa únicamente los campos proporcionados explícitamente."""
        payload: dict[str, Any] = {}
        provided = self.model_fields_set
        if "deudor_id" in provided:
            payload["deudor_id"] = str(self.deudor_id) if self.deudor_id else None
        if "deuda_padre_id" in provided:
            payload["deuda_padre_id"] = str(self.deuda_padre_id) if self.deuda_padre_id else None
        if "tipo" in provided and self.tipo is not None:
            payload["tipo"] = self.tipo.value
        if "monto" in provided and self.monto is not None:
            payload["monto"] = str(self.monto.quantize(Decimal("0.01")))
        if "moneda" in provided and self.moneda is not None:
            payload["moneda"] = self.moneda.value
        if "fecha_movimiento" in provided and self.fecha_movimiento is not None:
            payload["fecha_movimiento"] = self.fecha_movimiento.astimezone(UTC).isoformat()
        if "referencia" in provided:
            payload["referencia"] = self.referencia
        if "descripcion" in provided:
            payload["descripcion"] = self.descripcion
        if "tasa_personalizada" in provided:
            payload["tasa_personalizada"] = (
                str(self.tasa_personalizada.quantize(Decimal("0.0001")))
                if self.tasa_personalizada is not None
                else None
            )
        return payload


class Transaction(BaseModel):
    """Registro persistido de `transacciones`."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    wamid: str
    deudor_id: UUID | None = None
    deuda_padre_id: UUID | None = None
    tipo: TipoTransaccion
    monto: Decimal
    moneda: MonedaTipo
    fecha_movimiento: datetime
    referencia: str | None = None
    descripcion: str | None = None
    tasa_bcv: Decimal | None = None
    tasa_usdt_p2p: Decimal | None = None
    tasa_personalizada: Decimal | None = None
    estado: EstadoTransaccion
    created_at: datetime

    @field_validator("monto", "tasa_bcv", "tasa_usdt_p2p", "tasa_personalizada", mode="before")
    @classmethod
    def _coerce_decimal(cls, value: Any) -> Decimal | None:
        return _to_decimal(value)


class EvidenceCreate(BaseModel):
    """Datos para vincular un capture en Google Drive con una transacción."""

    transaccion_id: UUID
    drive_file_id: str = Field(..., min_length=1)
    drive_web_view_link: str = Field(..., min_length=1)
    file_name: str = Field(..., min_length=1)
    mime_type: str = Field(..., min_length=1)
    sha256_hash: str = Field(..., min_length=64, max_length=64)
    ocr_raw_json: dict[str, Any] | None = None

    def to_db_payload(self) -> dict[str, Any]:
        return {
            "transaccion_id": str(self.transaccion_id),
            "drive_file_id": self.drive_file_id,
            "drive_web_view_link": self.drive_web_view_link,
            "file_name": self.file_name,
            "mime_type": self.mime_type,
            "sha256_hash": self.sha256_hash,
            "ocr_raw_json": self.ocr_raw_json,
        }


class Evidence(BaseModel):
    """Fila persistida de `evidencias`."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    transaccion_id: UUID
    drive_file_id: str
    drive_web_view_link: str
    file_name: str
    mime_type: str
    sha256_hash: str
    ocr_raw_json: dict[str, Any] | None = None
    created_at: datetime


class DebtorBalance(BaseModel):
    """Saldo consolidado desde la vista `v_saldos_deudores`."""

    model_config = ConfigDict(from_attributes=True)

    deudor_id: UUID
    alias_principal: str
    moneda: MonedaTipo
    total_por_cobrar: Decimal
    total_abonos_recibidos: Decimal
    saldo_por_cobrar: Decimal
    total_por_pagar: Decimal
    total_abonos_realizados: Decimal
    saldo_por_pagar: Decimal
    saldo_neto: Decimal

    @field_validator(
        "total_por_cobrar",
        "total_abonos_recibidos",
        "saldo_por_cobrar",
        "total_por_pagar",
        "total_abonos_realizados",
        "saldo_por_pagar",
        "saldo_neto",
        mode="before",
    )
    @classmethod
    def _coerce_decimal(cls, value: Any) -> Decimal:
        converted = _to_decimal(value)
        return converted if converted is not None else Decimal("0.00")


class CachedRates(BaseModel):
    """Registro diario de `tasas_cache`."""

    model_config = ConfigDict(from_attributes=True)

    fecha: date
    tasa_bcv: Decimal | None = None
    tasa_usdt_p2p: Decimal | None = None
    updated_at: datetime

    @field_validator("tasa_bcv", "tasa_usdt_p2p", mode="before")
    @classmethod
    def _coerce_decimal(cls, value: Any) -> Decimal | None:
        return _to_decimal(value)


class MonthlySummary(BaseModel):
    """Resumen financiero mensual por moneda en `Decimal`."""

    year: int
    month: int
    totals_by_currency: dict[MonedaTipo, dict[TipoTransaccion, Decimal]] = Field(
        default_factory=dict
    )
    transaction_count: int = 0


class FxCurrencyBalance(BaseModel):
    """Balance de compra/venta de una divisa (`USD` o `USDT`) contra `VES` en `Decimal`."""

    moneda: MonedaTipo
    total_comprado: Decimal = Decimal("0.00")
    total_vendido: Decimal = Decimal("0.00")
    saldo_neto_divisa: Decimal = Decimal("0.00")
    ves_gastado_compras: Decimal = Decimal("0.00")
    ves_recibido_ventas: Decimal = Decimal("0.00")
    tasa_promedio_compra: Decimal | None = None
    tasa_promedio_venta: Decimal | None = None
    spread_promedio_ves: Decimal | None = None
    ganancia_realizada_ves: Decimal | None = None
    operaciones_compra: int = 0
    operaciones_venta: int = 0


class FxBalanceSummary(BaseModel):
    """Resumen consolidado de compras y ventas de USD y USDT contra VES."""

    by_currency: list[FxCurrencyBalance] = Field(default_factory=list)
    total_comprado_usd_equiv: Decimal = Decimal("0.00")
    total_vendido_usd_equiv: Decimal = Decimal("0.00")
    saldo_neto_usd_equiv: Decimal = Decimal("0.00")
    ves_gastado_compras: Decimal = Decimal("0.00")
    ves_recibido_ventas: Decimal = Decimal("0.00")
    tasa_promedio_compra: Decimal | None = None
    tasa_promedio_venta: Decimal | None = None
    spread_promedio_ves: Decimal | None = None
    ganancia_realizada_ves: Decimal | None = None


class ReminderCreate(BaseModel):
    """Datos para crear un recordatorio de cobro en `recordatorios_cobro`."""

    deudor_id: UUID
    transaccion_id: UUID | None = None
    monto_esperado: Decimal | None = Field(default=None, gt=Decimal("0"))
    moneda: MonedaTipo = MonedaTipo.USD
    mensaje: str | None = None
    programado_para: datetime
    recurrencia: RecurrenciaRecordatorio = RecurrenciaRecordatorio.ONCE

    @field_validator("monto_esperado", mode="before")
    @classmethod
    def _coerce_monto(cls, value: Any) -> Decimal | None:
        return _to_decimal(value)

    def to_db_payload(self) -> dict[str, Any]:
        return {
            "deudor_id": str(self.deudor_id),
            "transaccion_id": str(self.transaccion_id) if self.transaccion_id else None,
            "monto_esperado": (
                str(self.monto_esperado.quantize(Decimal("0.01")))
                if self.monto_esperado is not None
                else None
            ),
            "moneda": self.moneda.value,
            "mensaje": self.mensaje,
            "programado_para": self.programado_para.astimezone(UTC).isoformat(),
            "recurrencia": self.recurrencia.value,
            "estado": EstadoRecordatorio.PENDING.value,
        }


class CollectionReminder(BaseModel):
    """Registro persistido de `recordatorios_cobro`."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    deudor_id: UUID
    transaccion_id: UUID | None = None
    monto_esperado: Decimal | None = None
    moneda: MonedaTipo = MonedaTipo.USD
    mensaje: str | None = None
    programado_para: datetime
    recurrencia: RecurrenciaRecordatorio = RecurrenciaRecordatorio.ONCE
    estado: EstadoRecordatorio = EstadoRecordatorio.PENDING
    ultimo_envio: datetime | None = None
    created_at: datetime

    @field_validator("monto_esperado", mode="before")
    @classmethod
    def _coerce_monto(cls, value: Any) -> Decimal | None:
        return _to_decimal(value)
