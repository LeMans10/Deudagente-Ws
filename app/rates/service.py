"""Servicio consolidado de tasas: BCV, Binance P2P, caché diario y tasa personalizada."""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

import httpx
from pydantic import BaseModel, ConfigDict

from app.core.logging import get_logger
from app.db.models import MonedaTipo
from app.db.transactions import TransactionRepository
from app.rates.bcv import fetch_bcv_rate
from app.rates.binance_p2p import fetch_binance_p2p_rate

logger = get_logger(__name__)

CARACAS_TZ = ZoneInfo("America/Caracas")
RATE_QUANTUM = Decimal("0.0001")
MONEY_QUANTUM = Decimal("0.01")


class ExchangeRatesSnapshot(BaseModel):
    """Instantánea inmutable de triple referencia cambiaria para congelar en `transacciones`."""

    model_config = ConfigDict(frozen=True)

    fecha: date
    tasa_bcv: Decimal | None = None
    tasa_usdt_p2p: Decimal | None = None
    tasa_personalizada: Decimal | None = None
    bcv_from_cache: bool = False
    p2p_from_cache: bool = False

    def to_usd_equivalent(self, amount: Decimal, moneda: MonedaTipo) -> Decimal | None:
        """Convierte un monto a su equivalente aproximado en USD usando precisión `Decimal`."""
        if moneda in (MonedaTipo.USD, MonedaTipo.USDT):
            return amount.quantize(MONEY_QUANTUM, rounding=ROUND_HALF_UP)

        # Para VES priorizamos tasa personalizada -> BCV -> Binance P2P
        rate = self.tasa_personalizada or self.tasa_bcv or self.tasa_usdt_p2p
        if rate is None or rate <= Decimal("0"):
            return None
        return (amount / rate).quantize(MONEY_QUANTUM, rounding=ROUND_HALF_UP)


class RatesService:
    """Orquesta consulta en vivo de BCV y Binance P2P con fallback automático a `tasas_cache`."""

    def __init__(
        self,
        tx_repo: TransactionRepository | None = None,
        http_client: httpx.AsyncClient | None = None,
        timeout: float = 5.0,
    ) -> None:
        self._tx_repo = tx_repo
        self._http_client = http_client
        self._timeout = timeout

    async def get_rates(
        self,
        tasa_personalizada: Decimal | None = None,
        target_date: date | None = None,
    ) -> ExchangeRatesSnapshot:
        """Obtiene BCV y Binance P2P (o caché) preservando independientemente la personalizada."""
        effective_date = target_date or datetime.now(UTC).astimezone(CARACAS_TZ).date()

        normalized_custom = (
            tasa_personalizada.quantize(RATE_QUANTUM, rounding=ROUND_HALF_UP)
            if tasa_personalizada is not None
            else None
        )

        bcv_result, p2p_result = await asyncio.gather(
            fetch_bcv_rate(http_client=self._http_client, timeout=self._timeout),
            fetch_binance_p2p_rate(http_client=self._http_client, timeout=self._timeout),
            return_exceptions=True,
        )

        tasa_bcv: Decimal | None = None
        tasa_p2p: Decimal | None = None
        bcv_from_cache = False
        p2p_from_cache = False

        if isinstance(bcv_result, Decimal):
            tasa_bcv = bcv_result
        else:
            logger.warning("Fallo consultando tasa BCV, intentando fallback a caché", extra={
                "error": str(bcv_result),
            })

        if isinstance(p2p_result, Decimal):
            tasa_p2p = p2p_result
        else:
            logger.warning(
                "Fallo consultando tasa Binance P2P, intentando fallback a caché",
                extra={"error": str(p2p_result)},
            )

        # Fallback a caché si alguna fuente falló
        if (tasa_bcv is None or tasa_p2p is None) and self._tx_repo is not None:
            cached = (
                self._tx_repo.get_cached_rates(effective_date)
                or self._tx_repo.get_latest_cached_rates()
            )
            if cached is not None:
                if tasa_bcv is None and cached.tasa_bcv is not None:
                    tasa_bcv = cached.tasa_bcv
                    bcv_from_cache = True
                if tasa_p2p is None and cached.tasa_usdt_p2p is not None:
                    tasa_p2p = cached.tasa_usdt_p2p
                    p2p_from_cache = True

        # Actualizar caché diario cuando hay al menos una tasa fresca
        if self._tx_repo is not None and (
            (tasa_bcv is not None and not bcv_from_cache)
            or (tasa_p2p is not None and not p2p_from_cache)
        ):
            try:
                self._tx_repo.upsert_cached_rates(
                    target_date=effective_date,
                    tasa_bcv=tasa_bcv,
                    tasa_usdt_p2p=tasa_p2p,
                )
            except Exception as exc:
                logger.warning("No se pudo actualizar tasas_cache", extra={"error": str(exc)})

        return ExchangeRatesSnapshot(
            fecha=effective_date,
            tasa_bcv=tasa_bcv,
            tasa_usdt_p2p=tasa_p2p,
            tasa_personalizada=normalized_custom,
            bcv_from_cache=bcv_from_cache,
            p2p_from_cache=p2p_from_cache,
        )
