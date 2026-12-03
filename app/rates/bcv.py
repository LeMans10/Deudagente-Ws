"""Consulta de la tasa oficial BCV (dolarapi.com) con precisión Decimal y timeout corto."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

import httpx

BCV_API_URL = "https://ve.dolarapi.com/v1/dolares/oficial"
RATE_QUANTUM = Decimal("0.0001")


async def fetch_bcv_rate(
    http_client: httpx.AsyncClient | None = None,
    timeout: float = 5.0,
    url: str = BCV_API_URL,
) -> Decimal:
    """Consulta la tasa oficial BCV en bolívares por dólar y la retorna como `Decimal`."""
    if http_client is not None:
        response = await http_client.get(url, timeout=timeout)
    else:
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.get(url)

    response.raise_for_status()
    payload = response.json()

    raw_value = payload.get("promedio") or payload.get("venta") or payload.get("compra")
    if raw_value is None:
        raise ValueError("La respuesta de la API BCV no contiene un campo de tasa válido.")

    try:
        rate = Decimal(str(raw_value))
    except InvalidOperation as exc:
        raise ValueError(f"Tasa BCV no numérica: {raw_value!r}") from exc

    if rate <= Decimal("0"):
        raise ValueError(f"Tasa BCV inválida (<= 0): {rate}")

    return rate.quantize(RATE_QUANTUM, rounding=ROUND_HALF_UP)
