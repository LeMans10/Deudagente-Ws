"""Pruebas unitarias del extractor multimodal NLP + OCR con Gemini (Fase 5)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest

from app.ai.extractor import DEFAULT_GEMINI_MODEL, FinancialExtractor, build_system_instruction
from app.ai.schemas import IntentType
from app.db.models import Debtor, MonedaTipo, TipoTransaccion


@dataclass
class _FakeInteractionResponse:
    output_text: str


class _FakeAsyncInteractions:
    def __init__(self, canned_payload: dict[str, Any]) -> None:
        self._canned_payload = canned_payload
        self.calls: list[dict[str, Any]] = []

    async def create(self, **kwargs: Any) -> _FakeInteractionResponse:
        self.calls.append(kwargs)
        return _FakeInteractionResponse(output_text=json.dumps(self._canned_payload))


class _FakeAio:
    def __init__(self, canned_payload: dict[str, Any]) -> None:
        self.interactions = _FakeAsyncInteractions(canned_payload)


class _FakeGenAIClient:
    def __init__(self, canned_payload: dict[str, Any]) -> None:
        self.aio = _FakeAio(canned_payload)


def _make_debtor(alias: str, apodos: list[str], freq: int) -> Debtor:
    return Debtor(
        id=uuid4(),
        alias_principal=alias,
        apodos=apodos,
        frecuencia_uso=freq,
        ultima_actividad=datetime.now(UTC),
        created_at=datetime.now(UTC),
    )


def test_build_system_instruction_injects_top_20_debtors() -> None:
    debtors = [_make_debtor(f"Contacto {i}", [f"Apodo {i}"], 25 - i) for i in range(25)]
    prompt = build_system_instruction(frequent_debtors=debtors)
    assert "Contacto 0 (apodos: Apodo 0)" in prompt
    assert "Contacto 19 (apodos: Apodo 19)" in prompt
    assert "Contacto 20" not in prompt


@pytest.mark.asyncio
async def test_extract_debt_with_custom_rate_and_decimal_precision() -> None:
    fake_client = _FakeGenAIClient(
        {
            "intent": "registrar_movimiento",
            "movimiento": {
                "tipo": "deuda_por_cobrar",
                "alias": "Juan Perez",
                "monto": "120.50",
                "moneda": "USD",
                "descripcion": "Préstamo repuestos",
                "tasa_personalizada": "65.00",
            },
            "confianza": 0.96,
        }
    )
    extractor = FinancialExtractor(client=fake_client, model=DEFAULT_GEMINI_MODEL)
    debtors = [_make_debtor("Juan Perez", ["Juancho"], 10)]

    result = await extractor.extract(
        text="Le presté 120.50$ a Juancho para repuestos, lo calculamos a tasa 65",
        frequent_debtors=debtors,
    )

    assert result.intent == IntentType.REGISTRAR_MOVIMIENTO
    assert result.movimiento is not None
    assert result.movimiento.tipo == TipoTransaccion.DEUDA_POR_COBRAR
    assert result.movimiento.alias == "Juan Perez"
    assert result.movimiento.monto == Decimal("120.50")
    assert result.movimiento.moneda == MonedaTipo.USD
    assert result.movimiento.tasa_personalizada == Decimal("65.00")

    call = fake_client.aio.interactions.calls[0]
    assert call["model"] == DEFAULT_GEMINI_MODEL
    assert call["store"] is False
    assert call["response_format"]["mime_type"] == "application/json"
    assert "Juan Perez (apodos: Juancho)" in call["system_instruction"]


@pytest.mark.asyncio
async def test_extract_payment_with_multimodal_ocr_capture() -> None:
    fake_client = _FakeGenAIClient(
        {
            "intent": "registrar_movimiento",
            "movimiento": {
                "tipo": "abono_recibido",
                "alias": "Maria Gomez",
                "monto": "3600.00",
                "moneda": "VES",
                "referencia": "00482910",
                "tasa_personalizada": "72",
            },
            "ocr_raw_json": {
                "monto": "3600.00",
                "moneda": "VES",
                "referencia": "00482910",
                "fecha": "2026-12-02 14:15",
                "banco": "Banesco Pago Móvil",
            },
            "confianza": 0.98,
        }
    )
    extractor = FinancialExtractor(client=fake_client)

    result = await extractor.extract(
        text="Abono de María, lo calculamos a 72",
        image_bytes=b"\xff\xd8\xff\xe0fake-capture",
        image_mime_type="image/jpeg",
    )

    assert result.intent == IntentType.REGISTRAR_MOVIMIENTO
    assert result.movimiento is not None
    assert result.movimiento.tipo == TipoTransaccion.ABONO_RECIBIDO
    assert result.movimiento.monto == Decimal("3600.00")
    assert result.movimiento.moneda == MonedaTipo.VES
    assert result.movimiento.tasa_personalizada == Decimal("72")
    assert result.ocr_raw_json is not None
    assert result.ocr_raw_json.banco == "Banesco Pago Móvil"
    assert result.ocr_raw_json.referencia == "00482910"

    sent_parts = fake_client.aio.interactions.calls[0]["input"]
    assert any(p["type"] == "image" and p["mime_type"] == "image/jpeg" for p in sent_parts)


@pytest.mark.asyncio
async def test_extract_income_expense_and_balance_query() -> None:
    expense_client = _FakeGenAIClient(
        {
            "intent": "registrar_movimiento",
            "movimiento": {
                "tipo": "salida",
                "monto": "35.75",
                "moneda": "USD",
                "descripcion": "Mercado semanal",
            },
            "confianza": 0.95,
        }
    )
    res_expense = await FinancialExtractor(client=expense_client).extract(
        text="Gasté 35.75 dólares en el mercado"
    )
    assert res_expense.movimiento is not None
    assert res_expense.movimiento.tipo == TipoTransaccion.SALIDA
    assert res_expense.movimiento.monto == Decimal("35.75")

    query_client = _FakeGenAIClient(
        {
            "intent": "consultar_saldo",
            "consulta_alias": "Carlos Ruiz",
            "confianza": 0.99,
        }
    )
    res_query = await FinancialExtractor(client=query_client).extract(
        text="¿Cuánto me debe Carlos Ruiz?"
    )
    assert res_query.intent == IntentType.CONSULTAR_SALDO
    assert res_query.consulta_alias == "Carlos Ruiz"


@pytest.mark.asyncio
async def test_extract_falls_back_on_503_service_unavailable() -> None:
    attempted_models: list[str] = []

    class _FlakyInteractions:
        async def create(self, **kwargs: Any) -> _FakeInteractionResponse:
            model = kwargs["model"]
            attempted_models.append(model)
            if model == DEFAULT_GEMINI_MODEL:
                raise RuntimeError("503 service_unavailable: high demand")
            return _FakeInteractionResponse(
                output_text=json.dumps(
                    {
                        "intent": "registrar_movimiento",
                        "movimiento": {
                            "tipo": "compra_divisa",
                            "monto": "50.00",
                            "moneda": "USDT",
                            "tasa_personalizada": "65.00",
                        },
                        "confianza": 0.97,
                    }
                )
            )

    class _FlakyClient:
        def __init__(self) -> None:
            self.aio = type("_Aio", (), {"interactions": _FlakyInteractions()})()

    extractor = FinancialExtractor(client=_FlakyClient(), model=DEFAULT_GEMINI_MODEL)
    result = await extractor.extract(text="Compré 50 USDT a tasa 65")

    assert attempted_models == [DEFAULT_GEMINI_MODEL, "gemini-3.5-flash-lite"]
    assert result.movimiento is not None
    assert result.movimiento.tipo == TipoTransaccion.COMPRA_DIVISA
    assert result.movimiento.monto == Decimal("50.00")
