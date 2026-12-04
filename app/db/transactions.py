"""Repositorio de transacciones, evidencias, saldos, tasas_cache y auditoría."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from uuid import UUID

from app.db.models import (
    CachedRates,
    DebtorBalance,
    EstadoTransaccion,
    Evidence,
    EvidenceCreate,
    FxBalanceSummary,
    FxCurrencyBalance,
    MonedaTipo,
    MonthlySummary,
    TipoTransaccion,
    Transaction,
    TransactionCreate,
    TransactionDraftUpdate,
)

MONEY_QUANTUM = Decimal("0.01")
RATE_QUANTUM = Decimal("0.0001")
FX_CURRENCIES = (MonedaTipo.USD, MonedaTipo.USDT)
FX_TYPES = (TipoTransaccion.COMPRA_DIVISA, TipoTransaccion.VENTA_DIVISA)


class TransactionRepository:
    """Gestiona operaciones contables inmutables sobre Supabase."""

    def __init__(self, client: Any) -> None:
        self._client = client

    def exists_by_wamid(self, wamid: str) -> bool:
        """Verifica idempotencia por identificador único de mensaje WhatsApp (`wamid`)."""
        response = (
            self._client.table("transacciones")
            .select("id")
            .eq("wamid", wamid)
            .limit(1)
            .execute()
        )
        return bool(response.data)

    def get_by_id(self, tx_id: UUID) -> Transaction | None:
        """Obtiene una transacción por UUID."""
        response = (
            self._client.table("transacciones")
            .select("*")
            .eq("id", str(tx_id))
            .limit(1)
            .execute()
        )
        rows = response.data or []
        return Transaction.model_validate(rows[0]) if rows else None

    def get_by_reference(self, referencia: str) -> Transaction | None:
        """Busca la transacción confirmada más reciente por referencia bancaria."""
        response = (
            self._client.table("transacciones")
            .select("*")
            .eq("referencia", referencia.strip())
            .order("created_at", desc=True)
            .limit(1)
            .execute()
        )
        rows = response.data or []
        return Transaction.model_validate(rows[0]) if rows else None

    def get_latest_pending(self) -> Transaction | None:
        """Obtiene el borrador `pending` más reciente."""
        response = (
            self._client.table("transacciones")
            .select("*")
            .eq("estado", EstadoTransaccion.PENDING.value)
            .order("created_at", desc=True)
            .limit(1)
            .execute()
        )
        rows = response.data or []
        return Transaction.model_validate(rows[0]) if rows else None

    def create_draft(self, draft: TransactionCreate) -> Transaction:
        """Inserta una transacción en estado `pending` y registra creación en `auditoria`."""
        payload = draft.to_db_payload()
        response = self._client.table("transacciones").insert(payload).execute()
        rows = response.data or []
        if not rows:
            raise RuntimeError("Supabase no retornó la transacción creada.")
        tx = Transaction.model_validate(rows[0])

        self._record_audit(
            tx_id=tx.id,
            accion="create_draft",
            payload_anterior=None,
            payload_nuevo=rows[0],
        )
        return tx

    def update_draft(self, tx_id: UUID, patch: TransactionDraftUpdate) -> Transaction:
        """Actualiza campos de un borrador `pending` y registra el cambio en `auditoria`."""
        current = self.get_by_id(tx_id)
        if current is None:
            raise LookupError(f"Transacción no encontrada: {tx_id}")
        if current.estado != EstadoTransaccion.PENDING:
            raise ValueError(
                f"Solo se pueden editar borradores en estado pending (actual: {current.estado})."
            )

        update_payload = patch.to_db_payload()
        if not update_payload:
            return current

        response = (
            self._client.table("transacciones")
            .update(update_payload)
            .eq("id", str(tx_id))
            .eq("estado", EstadoTransaccion.PENDING.value)
            .execute()
        )
        rows = response.data or []
        if not rows:
            raise RuntimeError(f"No se pudo actualizar el borrador {tx_id}.")

        updated = Transaction.model_validate(rows[0])
        self._record_audit(
            tx_id=tx_id,
            accion="edit_draft",
            payload_anterior=current.model_dump(mode="json"),
            payload_nuevo=rows[0],
        )
        return updated

    def confirm_atomic(self, tx_id: UUID) -> Transaction:
        """Confirma atómicamente una transacción vía RPC `fn_confirmar_transaccion`.

        Actualiza `estado = confirmed`, incrementa `deudores.frecuencia_uso` y escribe `auditoria`.
        """
        response = self._client.rpc(
            "fn_confirmar_transaccion",
            {"p_transaccion_id": str(tx_id)},
        ).execute()
        rows = response.data or []
        if not rows:
            raise RuntimeError(f"La confirmación atómica no devolvió datos para {tx_id}.")
        return Transaction.model_validate(rows[0])

    def cancel_draft(self, tx_id: UUID) -> Transaction:
        """Marca un borrador `pending` como `cancelled` sin eliminar el registro."""
        current = self.get_by_id(tx_id)
        if current is None:
            raise LookupError(f"Transacción no encontrada: {tx_id}")
        if current.estado != EstadoTransaccion.PENDING:
            raise ValueError(
                f"Solo se pueden cancelar borradores en estado pending (actual: {current.estado})."
            )

        response = (
            self._client.table("transacciones")
            .update({"estado": EstadoTransaccion.CANCELLED.value})
            .eq("id", str(tx_id))
            .eq("estado", EstadoTransaccion.PENDING.value)
            .execute()
        )
        rows = response.data or []
        if not rows:
            raise RuntimeError(f"No se pudo cancelar el borrador {tx_id}.")

        cancelled = Transaction.model_validate(rows[0])
        self._record_audit(
            tx_id=tx_id,
            accion="cancel_draft",
            payload_anterior=current.model_dump(mode="json"),
            payload_nuevo=rows[0],
        )
        return cancelled

    def void_transaction(
        self,
        tx_id: UUID,
        motivo: str,
        contra_wamid: str | None = None,
    ) -> Transaction:
        """Anula una transacción `confirmed` vía RPC `fn_anular_transaccion` (inmutable)."""
        response = self._client.rpc(
            "fn_anular_transaccion",
            {
                "p_transaccion_id": str(tx_id),
                "p_motivo": motivo,
                "p_contra_wamid": contra_wamid,
            },
        ).execute()
        rows = response.data or []
        if not rows:
            raise RuntimeError(f"La anulación no devolvió datos para {tx_id}.")
        return Transaction.model_validate(rows[0])

    def save_evidence(self, evidence: EvidenceCreate) -> Evidence:
        """Persiste metadatos de un capture subido a Google Drive en `evidencias`."""
        response = self._client.table("evidencias").insert(evidence.to_db_payload()).execute()
        rows = response.data or []
        if not rows:
            raise RuntimeError("Supabase no retornó la evidencia creada.")
        return Evidence.model_validate(rows[0])

    def get_evidence_by_transaction(self, tx_id: UUID) -> Evidence | None:
        """Retorna la evidencia asociada a una transacción específica."""
        response = (
            self._client.table("evidencias")
            .select("*")
            .eq("transaccion_id", str(tx_id))
            .order("created_at", desc=True)
            .limit(1)
            .execute()
        )
        rows = response.data or []
        return Evidence.model_validate(rows[0]) if rows else None

    def get_latest_evidence(self) -> Evidence | None:
        """Retorna la evidencia registrada más reciente."""
        response = (
            self._client.table("evidencias")
            .select("*")
            .order("created_at", desc=True)
            .limit(1)
            .execute()
        )
        rows = response.data or []
        return Evidence.model_validate(rows[0]) if rows else None

    def get_debtor_balances(self, debtor_id: UUID | None = None) -> list[DebtorBalance]:
        """Consulta saldos confirmados desde la vista `v_saldos_deudores` en `Decimal`."""
        query = self._client.table("v_saldos_deudores").select("*")
        if debtor_id is not None:
            query = query.eq("deudor_id", str(debtor_id))
        response = query.execute()
        return [DebtorBalance.model_validate(row) for row in (response.data or [])]

    def get_monthly_summary(self, year: int, month: int) -> MonthlySummary:
        """Agrega movimientos `confirmed` del mes calendario indicado usando `Decimal`."""
        start = datetime(year, month, 1, tzinfo=UTC)
        end = datetime(year + 1, 1, 1, tzinfo=UTC) if month == 12 else datetime(
            year, month + 1, 1, tzinfo=UTC
        )

        response = (
            self._client.table("transacciones")
            .select("tipo,monto,moneda")
            .eq("estado", EstadoTransaccion.CONFIRMED.value)
            .gte("fecha_movimiento", start.isoformat())
            .lt("fecha_movimiento", end.isoformat())
            .execute()
        )
        rows = response.data or []

        totals: dict[MonedaTipo, dict[TipoTransaccion, Decimal]] = {}
        for row in rows:
            moneda = MonedaTipo(row["moneda"])
            tipo = TipoTransaccion(row["tipo"])
            monto = Decimal(str(row["monto"]))
            currency_bucket = totals.setdefault(moneda, {})
            currency_bucket[tipo] = currency_bucket.get(tipo, Decimal("0.00")) + monto

        return MonthlySummary(
            year=year,
            month=month,
            totals_by_currency=totals,
            transaction_count=len(rows),
        )

    def list_confirmed_fx_transactions(self) -> list[Transaction]:
        """Lista todas las compras y ventas confirmadas de USD y USDT ordenadas por fecha."""
        response = (
            self._client.table("transacciones")
            .select("*")
            .eq("estado", EstadoTransaccion.CONFIRMED.value)
            .order("fecha_movimiento", desc=False)
            .execute()
        )
        results: list[Transaction] = []
        for row in response.data or []:
            tx = Transaction.model_validate(row)
            if tx.tipo in FX_TYPES and tx.moneda in FX_CURRENCIES:
                results.append(tx)
        return results

    def get_fx_balance(self) -> FxBalanceSummary:
        """Calcula el balance consolidado de compra/venta de USD y USDT contra VES en `Decimal`."""
        fx_txs = self.list_confirmed_fx_transactions()

        by_currency: list[FxCurrencyBalance] = []
        agg_comprado = Decimal("0.00")
        agg_vendido = Decimal("0.00")
        agg_ves_compras = Decimal("0.00")
        agg_ves_ventas = Decimal("0.00")

        for moneda in FX_CURRENCIES:
            txs_moneda = [tx for tx in fx_txs if tx.moneda == moneda]
            if not txs_moneda:
                continue

            comprado = Decimal("0.00")
            vendido = Decimal("0.00")
            ves_compras = Decimal("0.00")
            ves_ventas = Decimal("0.00")
            ops_compra = 0
            ops_venta = 0

            for tx in txs_moneda:
                effective_rate = tx.tasa_personalizada or tx.tasa_usdt_p2p or tx.tasa_bcv
                ves_amount = (
                    (tx.monto * effective_rate).quantize(MONEY_QUANTUM, rounding=ROUND_HALF_UP)
                    if effective_rate is not None
                    else Decimal("0.00")
                )
                if tx.tipo == TipoTransaccion.COMPRA_DIVISA:
                    comprado += tx.monto
                    ves_compras += ves_amount
                    ops_compra += 1
                else:
                    vendido += tx.monto
                    ves_ventas += ves_amount
                    ops_venta += 1

            avg_buy = (
                (ves_compras / comprado).quantize(RATE_QUANTUM, rounding=ROUND_HALF_UP)
                if comprado > Decimal("0") and ves_compras > Decimal("0")
                else None
            )
            avg_sell = (
                (ves_ventas / vendido).quantize(RATE_QUANTUM, rounding=ROUND_HALF_UP)
                if vendido > Decimal("0") and ves_ventas > Decimal("0")
                else None
            )
            spread = (
                (avg_sell - avg_buy).quantize(RATE_QUANTUM, rounding=ROUND_HALF_UP)
                if avg_buy is not None and avg_sell is not None
                else None
            )
            matched_volume = min(comprado, vendido)
            realized_pnl = (
                (spread * matched_volume).quantize(MONEY_QUANTUM, rounding=ROUND_HALF_UP)
                if spread is not None and matched_volume > Decimal("0")
                else None
            )

            by_currency.append(
                FxCurrencyBalance(
                    moneda=moneda,
                    total_comprado=comprado.quantize(MONEY_QUANTUM, rounding=ROUND_HALF_UP),
                    total_vendido=vendido.quantize(MONEY_QUANTUM, rounding=ROUND_HALF_UP),
                    saldo_neto_divisa=(comprado - vendido).quantize(
                        MONEY_QUANTUM, rounding=ROUND_HALF_UP
                    ),
                    ves_gastado_compras=ves_compras.quantize(MONEY_QUANTUM, rounding=ROUND_HALF_UP),
                    ves_recibido_ventas=ves_ventas.quantize(MONEY_QUANTUM, rounding=ROUND_HALF_UP),
                    tasa_promedio_compra=avg_buy,
                    tasa_promedio_venta=avg_sell,
                    spread_promedio_ves=spread,
                    ganancia_realizada_ves=realized_pnl,
                    operaciones_compra=ops_compra,
                    operaciones_venta=ops_venta,
                )
            )
            agg_comprado += comprado
            agg_vendido += vendido
            agg_ves_compras += ves_compras
            agg_ves_ventas += ves_ventas

        agg_avg_buy = (
            (agg_ves_compras / agg_comprado).quantize(RATE_QUANTUM, rounding=ROUND_HALF_UP)
            if agg_comprado > Decimal("0") and agg_ves_compras > Decimal("0")
            else None
        )
        agg_avg_sell = (
            (agg_ves_ventas / agg_vendido).quantize(RATE_QUANTUM, rounding=ROUND_HALF_UP)
            if agg_vendido > Decimal("0") and agg_ves_ventas > Decimal("0")
            else None
        )
        agg_spread = (
            (agg_avg_sell - agg_avg_buy).quantize(RATE_QUANTUM, rounding=ROUND_HALF_UP)
            if agg_avg_buy is not None and agg_avg_sell is not None
            else None
        )
        agg_matched = min(agg_comprado, agg_vendido)
        agg_pnl = (
            (agg_spread * agg_matched).quantize(MONEY_QUANTUM, rounding=ROUND_HALF_UP)
            if agg_spread is not None and agg_matched > Decimal("0")
            else None
        )

        return FxBalanceSummary(
            by_currency=by_currency,
            total_comprado_usd_equiv=agg_comprado.quantize(MONEY_QUANTUM, rounding=ROUND_HALF_UP),
            total_vendido_usd_equiv=agg_vendido.quantize(MONEY_QUANTUM, rounding=ROUND_HALF_UP),
            saldo_neto_usd_equiv=(agg_comprado - agg_vendido).quantize(
                MONEY_QUANTUM, rounding=ROUND_HALF_UP
            ),
            ves_gastado_compras=agg_ves_compras.quantize(MONEY_QUANTUM, rounding=ROUND_HALF_UP),
            ves_recibido_ventas=agg_ves_ventas.quantize(MONEY_QUANTUM, rounding=ROUND_HALF_UP),
            tasa_promedio_compra=agg_avg_buy,
            tasa_promedio_venta=agg_avg_sell,
            spread_promedio_ves=agg_spread,
            ganancia_realizada_ves=agg_pnl,
        )

    def get_cached_rates(self, target_date: date) -> CachedRates | None:
        """Obtiene la entrada de `tasas_cache` para una fecha específica."""
        response = (
            self._client.table("tasas_cache")
            .select("*")
            .eq("fecha", target_date.isoformat())
            .limit(1)
            .execute()
        )
        rows = response.data or []
        return CachedRates.model_validate(rows[0]) if rows else None

    def get_latest_cached_rates(self) -> CachedRates | None:
        """Obtiene el registro más reciente en `tasas_cache` como fallback ante caídas externas."""
        response = (
            self._client.table("tasas_cache")
            .select("*")
            .order("fecha", desc=True)
            .limit(1)
            .execute()
        )
        rows = response.data or []
        return CachedRates.model_validate(rows[0]) if rows else None

    def upsert_cached_rates(
        self,
        target_date: date,
        tasa_bcv: Decimal | None,
        tasa_usdt_p2p: Decimal | None,
    ) -> CachedRates:
        """Inserta o actualiza las tasas diarias en `tasas_cache`."""
        payload = {
            "fecha": target_date.isoformat(),
            "tasa_bcv": (
                str(tasa_bcv.quantize(Decimal("0.0001"))) if tasa_bcv is not None else None
            ),
            "tasa_usdt_p2p": (
                str(tasa_usdt_p2p.quantize(Decimal("0.0001")))
                if tasa_usdt_p2p is not None
                else None
            ),
            "updated_at": datetime.now(UTC).isoformat(),
        }
        response = self._client.table("tasas_cache").upsert(payload).execute()
        rows = response.data or []
        if not rows:
            raise RuntimeError("Supabase no retornó el registro de tasas_cache.")
        return CachedRates.model_validate(rows[0])

    def _record_audit(
        self,
        tx_id: UUID,
        accion: str,
        payload_anterior: dict[str, Any] | None,
        payload_nuevo: dict[str, Any] | None,
    ) -> None:
        self._client.table("auditoria").insert(
            {
                "transaccion_id": str(tx_id),
                "accion": accion,
                "payload_anterior": payload_anterior,
                "payload_nuevo": payload_nuevo,
            }
        ).execute()
