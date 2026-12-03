"""Consulta del promedio USDT/VES en Binance P2P (comerciantes verificados) en Decimal."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

import httpx

BINANCE_P2P_URL = "https://p2p.binance.com/bapi/c2c/v2/friendly/c2c/adv/search"
RATE_QUANTUM = Decimal("0.0001")


def calculate_p2p_average(ads: Sequence[dict[str, Any]], max_items: int = 10) -> Decimal:
    """Calcula el promedio exacto en `Decimal` de los primeros anuncios P2P válidos."""
    prices: list[Decimal] = []
    for item in ads:
        adv = item.get("adv")
        if not isinstance(adv, dict):
            continue
        raw_price = adv.get("price")
        if raw_price is None:
            continue
        try:
            price = Decimal(str(raw_price).strip())
        except InvalidOperation:
            continue
        if price > Decimal("0"):
            prices.append(price)
        if len(prices) >= max_items:
            break

    if not prices:
        raise ValueError("No se encontraron precios válidos en los anuncios P2P de Binance.")

    total = sum(prices, start=Decimal("0"))
    average = total / Decimal(len(prices))
    return average.quantize(RATE_QUANTUM, rounding=ROUND_HALF_UP)


async def fetch_binance_p2p_rate(
    http_client: httpx.AsyncClient | None = None,
    rows: int = 10,
    timeout: float = 5.0,
    url: str = BINANCE_P2P_URL,
) -> Decimal:
    """Consulta anuncios verificados USDT/VES (BUY, merchant) y retorna su promedio `Decimal`."""
    request_body = {
        "fiat": "VES",
        "page": 1,
        "rows": rows,
        "tradeType": "BUY",
        "asset": "USDT",
        "publisherType": "merchant",
        "countries": [],
        "payTypes": [],
    }
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "DeudAgente/1.0",
    }

    if http_client is not None:
        response = await http_client.post(
            url,
            json=request_body,
            headers=headers,
            timeout=timeout,
        )
    else:
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.post(url, json=request_body, headers=headers)

    response.raise_for_status()
    payload = response.json()
    ads = payload.get("data")
    if not isinstance(ads, list):
        raise ValueError("La respuesta de Binance P2P no contiene la lista `data`.")

    return calculate_p2p_average(ads, max_items=rows)
