"""Modelos Pydantic v2 para Structured Outputs de extracción NLP y OCR multimodal."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field, field_validator

from app.db.models import MonedaTipo, RecurrenciaRecordatorio, TipoTransaccion


class IntentType(StrEnum):
    """Intenciones conversacionales clasificadas por el agente."""

    REGISTRAR_MOVIMIENTO = "registrar_movimiento"
    EDITAR_BORRADOR = "editar_borrador"
    CONSULTAR_SALDO = "consultar_saldo"
    CONSULTAR_BALANCE_DIVISAS = "consultar_balance_divisas"
    LISTAR_DEUDORES = "listar_deudores"
    VER_EVIDENCIA = "ver_evidencia"
    ANULAR_MOVIMIENTO = "anular_movimiento"
    CREAR_RECORDATORIO = "crear_recordatorio"
    LISTAR_RECORDATORIOS = "listar_recordatorios"
    CANCELAR_RECORDATORIO = "cancelar_recordatorio"
    CONSULTA_GENERAL = "consulta_general"


def _parse_optional_decimal(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    if isinstance(value, Decimal):
        return value
    cleaned = str(value).strip().replace(",", ".")
    try:
        return Decimal(cleaned)
    except InvalidOperation as exc:
        raise ValueError(f"Valor numérico inválido para Decimal: {value!r}") from exc


class OcrCaptureData(BaseModel):
    """Datos crudos extraídos mediante OCR multimodal de un capture de pago."""

    monto: Decimal | None = Field(default=None, description="Monto leído en el comprobante.")
    moneda: MonedaTipo | None = Field(default=None, description="Moneda detectada (USD/VES/USDT).")
    referencia: str | None = Field(default=None, description="Número de referencia o confirmación.")
    fecha: str | None = Field(default=None, description="Fecha/hora visible en el capture.")
    banco: str | None = Field(default=None, description="Banco o plataforma (Banesco, Zelle, etc).")
    emisor: str | None = Field(default=None, description="Nombre o dato del emisor si es visible.")
    receptor: str | None = Field(default=None, description="Nombre o dato del receptor.")
    notas: str | None = Field(default=None, description="Detalles adicionales relevantes del OCR.")

    @field_validator("monto", mode="before")
    @classmethod
    def _coerce_monto(cls, value: Any) -> Decimal | None:
        return _parse_optional_decimal(value)


class ExtractedMovement(BaseModel):
    """Entidades estructuradas de un movimiento financiero para crear o editar borradores."""

    tipo: TipoTransaccion | None = Field(
        default=None,
        description="Tipo de transacción según el esquema de DeudAgente.",
    )
    alias: str | None = Field(
        default=None,
        description="Alias normalizado del deudor o contraparte.",
    )
    monto: Decimal | None = Field(
        default=None,
        gt=Decimal("0"),
        description="Monto exacto del movimiento en formato decimal.",
    )
    moneda: MonedaTipo | None = Field(
        default=None,
        description="Moneda del movimiento: USD, VES o USDT.",
    )
    fecha_movimiento: datetime | None = Field(
        default=None,
        description="Fecha ISO 8601 del movimiento si fue indicada explícitamente.",
    )
    referencia: str | None = Field(
        default=None,
        description="Referencia bancaria, Pago Móvil, Zelle o TXID.",
    )
    descripcion: str | None = Field(
        default=None,
        description="Concepto o descripción breve del movimiento.",
    )
    tasa_personalizada: Decimal | None = Field(
        default=None,
        gt=Decimal("0"),
        description="Tasa cambiaria acordada manualmente si el usuario la mencionó.",
    )
    deuda_padre_referencia: str | None = Field(
        default=None,
        description="Referencia opcional de la deuda padre a la cual abona este pago.",
    )

    @field_validator("monto", "tasa_personalizada", mode="before")
    @classmethod
    def _coerce_decimals(cls, value: Any) -> Decimal | None:
        return _parse_optional_decimal(value)


class ExtractedReminder(BaseModel):
    """Entidades estructuradas para crear o cancelar un recordatorio de cobro."""

    alias: str | None = Field(
        default=None,
        description="Alias normalizado del deudor a quien se le debe cobrar.",
    )
    programado_para: datetime | None = Field(
        default=None,
        description="Fecha y hora ISO 8601 (con zona horaria -04:00 o UTC) del recordatorio.",
    )
    monto_esperado: Decimal | None = Field(
        default=None,
        gt=Decimal("0"),
        description="Monto esperado a cobrar si el usuario lo especificó.",
    )
    moneda: MonedaTipo | None = Field(
        default=None,
        description="Moneda del monto esperado (USD, VES o USDT).",
    )
    mensaje: str | None = Field(
        default=None,
        description="Nota o concepto del recordatorio de cobro.",
    )
    recurrencia: RecurrenciaRecordatorio = Field(
        default=RecurrenciaRecordatorio.ONCE,
        description="Frecuencia del recordatorio: once, daily, weekly o monthly.",
    )
    recordatorio_id_corto: str | None = Field(
        default=None,
        description="Prefijo del ID del recordatorio cuando el usuario pide cancelarlo.",
    )

    @field_validator("monto_esperado", mode="before")
    @classmethod
    def _coerce_monto(cls, value: Any) -> Decimal | None:
        return _parse_optional_decimal(value)


class ExtractionResult(BaseModel):
    """Salida estructurada principal producida por Gemini para cada mensaje entrante."""

    intent: IntentType = Field(..., description="Intención principal del mensaje del usuario.")
    movimiento: ExtractedMovement | None = Field(
        default=None,
        description="Datos del movimiento para `registrar_movimiento` o `editar_borrador`.",
    )
    recordatorio: ExtractedReminder | None = Field(
        default=None,
        description="Datos para `crear_recordatorio` o `cancelar_recordatorio`.",
    )
    ocr_raw_json: OcrCaptureData | None = Field(
        default=None,
        description="Datos estructurados extraídos del capture adjunto por OCR.",
    )
    consulta_alias: str | None = Field(
        default=None,
        description="Alias objetivo para `consultar_saldo` o `ver_evidencia`.",
    )
    consulta_referencia: str | None = Field(
        default=None,
        description="Referencia bancaria objetivo para `ver_evidencia` o `anular_movimiento`.",
    )
    consulta_mes: int | None = Field(
        default=None,
        ge=1,
        le=12,
        description="Mes (1-12) solicitado en consultas de resumen mensual.",
    )
    consulta_anio: int | None = Field(
        default=None,
        ge=2020,
        le=2100,
        description="Año solicitado en consultas de resumen mensual.",
    )
    motivo_anulacion: str | None = Field(
        default=None,
        description="Motivo indicado por el usuario cuando solicita `anular_movimiento`.",
    )
    respuesta_sugerida: str | None = Field(
        default=None,
        description="Respuesta breve útil cuando la intención es `consulta_general`.",
    )
    confianza: float = Field(
        default=1.0,
        ge=0.0,
        le=1.0,
        description="Nivel de confianza estimado entre 0 y 1.",
    )


def extraction_json_schema() -> dict[str, Any]:
    """Genera un JSON Schema limpio y compatible con Gemini Structured Outputs.

    Representa montos y tasas como cadenas numéricas exactas para evitar pérdidas de precisión
    por punto flotante durante la serialización JSON antes de convertir a `Decimal`.
    """
    return {
        "type": "object",
        "required": ["intent", "confianza"],
        "properties": {
            "intent": {
                "type": "string",
                "enum": [item.value for item in IntentType],
            },
            "movimiento": {
                "type": "object",
                "nullable": True,
                "properties": {
                    "tipo": {
                        "type": "string",
                        "nullable": True,
                        "enum": [t.value for t in TipoTransaccion],
                    },
                    "alias": {"type": "string", "nullable": True},
                    "monto": {"type": "string", "nullable": True},
                    "moneda": {
                        "type": "string",
                        "nullable": True,
                        "enum": [m.value for m in MonedaTipo],
                    },
                    "fecha_movimiento": {"type": "string", "nullable": True},
                    "referencia": {"type": "string", "nullable": True},
                    "descripcion": {"type": "string", "nullable": True},
                    "tasa_personalizada": {"type": "string", "nullable": True},
                    "deuda_padre_referencia": {"type": "string", "nullable": True},
                },
            },
            "recordatorio": {
                "type": "object",
                "nullable": True,
                "properties": {
                    "alias": {"type": "string", "nullable": True},
                    "programado_para": {"type": "string", "nullable": True},
                    "monto_esperado": {"type": "string", "nullable": True},
                    "moneda": {
                        "type": "string",
                        "nullable": True,
                        "enum": [m.value for m in MonedaTipo],
                    },
                    "mensaje": {"type": "string", "nullable": True},
                    "recurrencia": {
                        "type": "string",
                        "enum": [r.value for r in RecurrenciaRecordatorio],
                    },
                    "recordatorio_id_corto": {"type": "string", "nullable": True},
                },
            },
            "ocr_raw_json": {
                "type": "object",
                "nullable": True,
                "properties": {
                    "monto": {"type": "string", "nullable": True},
                    "moneda": {
                        "type": "string",
                        "nullable": True,
                        "enum": [m.value for m in MonedaTipo],
                    },
                    "referencia": {"type": "string", "nullable": True},
                    "fecha": {"type": "string", "nullable": True},
                    "banco": {"type": "string", "nullable": True},
                    "emisor": {"type": "string", "nullable": True},
                    "receptor": {"type": "string", "nullable": True},
                    "notas": {"type": "string", "nullable": True},
                },
            },
            "consulta_alias": {"type": "string", "nullable": True},
            "consulta_referencia": {"type": "string", "nullable": True},
            "consulta_mes": {"type": "integer", "nullable": True},
            "consulta_anio": {"type": "integer", "nullable": True},
            "motivo_anulacion": {"type": "string", "nullable": True},
            "respuesta_sugerida": {"type": "string", "nullable": True},
            "confianza": {"type": "number"},
        },
    }
