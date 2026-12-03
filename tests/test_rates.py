"""Pruebas unitarias del motor de tasas (BCV, Binance P2P, caché y tasa personalizada)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import httpx
import pytest
from pydantic import ValidationError

from app.db.models import MonedaTipo
from app.db.transactions import TransactionRepository
from app.rates.bcv import BCV_API_URL
from app.rates.binance_p2p import BINANCE_P2P_URL, calculate_p2p_average
from app.rates.service import ExchangeRatesSnapshot, RatesService
from tests.test_db import FakeSupabaseClient


def test_binance_p2p_average_in_decimal_skips_invalid_entries() -> None:
    ads = [
        {"adv": {"price": "60.10"}},
        {"adv": {"price": "60.20"}},
        {"adv": {"price": "invalid"}},
        {"adv": {"price": "60.30"}},
        {"adv": {"price": "60.40"}},
        {"adv": {"price": "60.50"}},
    ]
    avg = calculate_p2p_average(ads, max_items=10)
    assert isinstance(avg, Decimal)
    assert avg == Decimal("60.3000")


@pytest.mark.asyncio
async def test_rates_service_fetches_live_and_preserves_custom_rate() -> None:
    fake_db = FakeSupabaseClient()
    tx_repo = TransactionRepository(fake_db)

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == BCV_API_URL:
            return httpx.Response(200, json={"promedio": 52.3456})
        if str(request.url) == BINANCE_P2P_URL:
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"adv": {"price": "61.00"}},
                        {"adv": {"price": "61.20"}},
                        {"adv": {"price": "61.40"}},
                        {"adv": {"price": "61.60"}},
                        {"adv": {"price": "61.80"}},
                    ]
                },
            )
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
        service = RatesService(tx_repo=tx_repo, http_client=http_client)
        snapshot = await service.get_rates(
            tasa_personalizada=Decimal("65"),
            target_date=date(2026, 12, 2),
        )

    assert snapshot.tasa_bcv == Decimal("52.3456")
    assert snapshot.tasa_usdt_p2p == Decimal("61.4000")
    assert snapshot.tasa_personalizada == Decimal("65.0000")
    assert snapshot.bcv_from_cache is False
    assert snapshot.p2p_from_cache is False

    # Verifica que el snapshot es inmutable (frozen)
    with pytest.raises(ValidationError):
        snapshot.tasa_bcv = Decimal("1.0000")  # type: ignore[misc]

    # Verifica que se persistió en tasas_cache
    cached = tx_repo.get_cached_rates(date(2026, 12, 2))
    assert cached is not None
    assert cached.tasa_bcv == Decimal("52.3456")
    assert cached.tasa_usdt_p2p == Decimal("61.4000")


@pytest.mark.asyncio
async def test_rates_service_falls_back_to_cache_on_timeout_and_5xx() -> None:
    fake_db = FakeSupabaseClient()
    tx_repo = TransactionRepository(fake_db)
    tx_repo.upsert_cached_rates(
        target_date=date(2026, 12, 1),
        tasa_bcv=Decimal("51.8000"),
        tasa_usdt_p2p=Decimal("60.5000"),
    )

    def failing_handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == BCV_API_URL:
            raise httpx.ReadTimeout("Timeout BCV")
        if str(request.url) == BINANCE_P2P_URL:
            return httpx.Response(503, json={"error": "service unavailable"})
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(failing_handler)) as http_client:
        service = RatesService(tx_repo=tx_repo, http_client=http_client)
        snapshot = await service.get_rates(
            tasa_personalizada=Decimal("72.5"),
            target_date=date(2026, 12, 2),
        )

    assert snapshot.tasa_bcv == Decimal("51.8000")
    assert snapshot.tasa_usdt_p2p == Decimal("60.5000")
    assert snapshot.tasa_personalizada == Decimal("72.5000")
    assert snapshot.bcv_from_cache is True
    assert snapshot.p2p_from_cache is True


def test_snapshot_usd_equivalent_conversion_in_decimal() -> None:
    snapshot = ExchangeRatesSnapshot(
        fecha=date(2026, 12, 2),
        tasa_bcv=Decimal("50.0000"),
        tasa_usdt_p2p=Decimal("60.0000"),
        tasa_personalizada=Decimal("65.0000"),
    )
    assert snapshot.to_usd_equivalent(Decimal("120.50"), MonedaTipo.USD) == Decimal("120.50")
    assert snapshot.to_usd_equivalent(Decimal("6500.00"), MonedaTipo.VES) == Decimal("100.00")

    no_custom = ExchangeRatesSnapshot(
        fecha=date(2026, 12, 2),
        tasa_bcv=Decimal("50.0000"),
        tasa_usdt_p2p=Decimal("60.0000"),
    )
    assert no_custom.to_usd_equivalent(Decimal("5000.00"), MonedaTipo.VES) == Decimal("100.00")
