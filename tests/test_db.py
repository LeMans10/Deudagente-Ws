"""Pruebas unitarias de los repositorios Supabase (DebtorRepository y TransactionRepository)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest

from app.db.debtors import DebtorRepository
from app.db.models import (
    EstadoTransaccion,
    EvidenceCreate,
    MonedaTipo,
    TipoTransaccion,
    TransactionCreate,
    TransactionDraftUpdate,
)
from app.db.transactions import TransactionRepository


@dataclass
class _FakeResponse:
    data: list[dict[str, Any]]


class _FakeQuery:
    def __init__(self, store: dict[str, list[dict[str, Any]]], table_name: str) -> None:
        self._store = store
        self._table_name = table_name
        self._op = "select"
        self._payload: Any = None
        self._filters: list[tuple[str, str, Any]] = []
        self._orders: list[tuple[str, bool]] = []
        self._limit: int | None = None

    def select(self, _columns: str = "*") -> _FakeQuery:
        self._op = "select"
        return self

    def insert(self, payload: dict[str, Any]) -> _FakeQuery:
        self._op = "insert"
        self._payload = payload
        return self

    def update(self, payload: dict[str, Any]) -> _FakeQuery:
        self._op = "update"
        self._payload = payload
        return self

    def upsert(self, payload: dict[str, Any]) -> _FakeQuery:
        self._op = "upsert"
        self._payload = payload
        return self

    def eq(self, column: str, value: Any) -> _FakeQuery:
        self._filters.append(("eq", column, value))
        return self

    def ilike(self, column: str, value: str) -> _FakeQuery:
        self._filters.append(("ilike", column, value))
        return self

    def contains(self, column: str, value: list[Any]) -> _FakeQuery:
        self._filters.append(("contains", column, value))
        return self

    def gte(self, column: str, value: Any) -> _FakeQuery:
        self._filters.append(("gte", column, value))
        return self

    def lt(self, column: str, value: Any) -> _FakeQuery:
        self._filters.append(("lt", column, value))
        return self

    def lte(self, column: str, value: Any) -> _FakeQuery:
        self._filters.append(("lte", column, value))
        return self

    def order(self, column: str, desc: bool = False) -> _FakeQuery:
        self._orders.append((column, desc))
        return self

    def limit(self, count: int) -> _FakeQuery:
        self._limit = count
        return self

    def _matches(self, row: dict[str, Any]) -> bool:
        for op, col, val in self._filters:
            current = row.get(col)
            if op == "eq" and current != val:
                return False
            if op == "ilike" and (
                not isinstance(current, str) or current.lower() != str(val).lower()
            ):
                return False
            if op == "contains" and (
                not isinstance(current, list) or not all(item in current for item in val)
            ):
                return False
            if op == "gte" and (current is None or str(current) < str(val)):
                return False
            if op == "lt" and (current is None or str(current) >= str(val)):
                return False
            if op == "lte" and (current is None or str(current) > str(val)):
                return False
        return True

    def execute(self) -> _FakeResponse:
        rows = self._store.setdefault(self._table_name, [])
        now_iso = datetime.now(UTC).isoformat()

        if self._op == "insert":
            record = dict(self._payload)
            record.setdefault("id", str(uuid4()))
            record.setdefault("created_at", now_iso)
            if self._table_name == "deudores":
                record.setdefault("frecuencia_uso", 0)
                record.setdefault("ultima_actividad", None)
                record.setdefault("apodos", [])
            rows.append(record)
            return _FakeResponse(data=[dict(record)])

        if self._op == "upsert":
            record = dict(self._payload)
            key = "fecha" if self._table_name == "tasas_cache" else "id"
            for idx, existing in enumerate(rows):
                if existing.get(key) == record.get(key):
                    rows[idx] = {**existing, **record}
                    return _FakeResponse(data=[dict(rows[idx])])
            rows.append(record)
            return _FakeResponse(data=[dict(record)])

        if self._op == "update":
            updated: list[dict[str, Any]] = []
            for row in rows:
                if self._matches(row):
                    row.update(self._payload)
                    updated.append(dict(row))
            return _FakeResponse(data=updated)

        matched = [dict(r) for r in rows if self._matches(r)]
        for col, desc in reversed(self._orders):
            matched.sort(key=lambda r: (r.get(col) is None, str(r.get(col) or "")), reverse=desc)
        if self._limit is not None:
            matched = matched[: self._limit]
        return _FakeResponse(data=matched)


class _FakeRpc:
    def __init__(
        self,
        store: dict[str, list[dict[str, Any]]],
        fn_name: str,
        params: dict[str, Any],
    ) -> None:
        self._store = store
        self._fn_name = fn_name
        self._params = params

    def execute(self) -> _FakeResponse:
        if self._fn_name == "fn_buscar_deudores_similares":
            query = str(self._params["p_query"]).lower()
            threshold = float(self._params["p_umbral"])
            results: list[dict[str, Any]] = []
            for row in self._store.get("deudores", []):
                alias = row["alias_principal"].lower()
                # Similitud simple de caracteres compartidos para simular pg_trgm
                overlap = len(set(query) & set(alias)) / max(len(set(query) | set(alias)), 1)
                if overlap >= threshold:
                    results.append({**row, "similitud": round(overlap, 3)})
            results.sort(key=lambda r: r["similitud"], reverse=True)
            return _FakeResponse(data=results[: int(self._params["p_limite"])])

        if self._fn_name == "fn_confirmar_transaccion":
            tx_id = self._params["p_transaccion_id"]
            for tx in self._store.get("transacciones", []):
                if tx["id"] == tx_id:
                    if tx["estado"] != "pending":
                        raise RuntimeError("No está pending")
                    before = dict(tx)
                    tx["estado"] = "confirmed"
                    if tx.get("deudor_id"):
                        for debtor in self._store.get("deudores", []):
                            if debtor["id"] == tx["deudor_id"]:
                                debtor["frecuencia_uso"] += 1
                                debtor["ultima_actividad"] = datetime.now(UTC).isoformat()
                    self._store.setdefault("auditoria", []).append(
                        {
                            "id": str(uuid4()),
                            "transaccion_id": tx_id,
                            "accion": "confirm",
                            "payload_anterior": before,
                            "payload_nuevo": dict(tx),
                            "created_at": datetime.now(UTC).isoformat(),
                        }
                    )
                    return _FakeResponse(data=[dict(tx)])
            return _FakeResponse(data=[])

        if self._fn_name == "fn_anular_transaccion":
            tx_id = self._params["p_transaccion_id"]
            for tx in self._store.get("transacciones", []):
                if tx["id"] == tx_id and tx["estado"] == "confirmed":
                    before = dict(tx)
                    tx["estado"] = "voided"
                    self._store.setdefault("auditoria", []).append(
                        {
                            "id": str(uuid4()),
                            "transaccion_id": tx_id,
                            "accion": "void",
                            "payload_anterior": before,
                            "payload_nuevo": {
                                "transaccion": dict(tx),
                                "motivo": self._params["p_motivo"],
                            },
                            "created_at": datetime.now(UTC).isoformat(),
                        }
                    )
                    return _FakeResponse(data=[dict(tx)])
            return _FakeResponse(data=[])

        raise NotImplementedError(self._fn_name)


class FakeSupabaseClient:
    """Cliente Supabase en memoria para pruebas unitarias determinísticas."""

    def __init__(self) -> None:
        self.store: dict[str, list[dict[str, Any]]] = {
            "deudores": [],
            "transacciones": [],
            "evidencias": [],
            "tasas_cache": [],
            "auditoria": [],
            "recordatorios_cobro": [],
            "v_saldos_deudores": [],
        }

    def table(self, name: str) -> _FakeQuery:
        return _FakeQuery(self.store, name)

    def rpc(self, fn_name: str, params: dict[str, Any]) -> _FakeRpc:
        return _FakeRpc(self.store, fn_name, params)


def test_debtor_resolution_exact_nickname_and_trigram() -> None:
    client = FakeSupabaseClient()
    repo = DebtorRepository(client)

    juan = repo.create("Juan Perez", apodos=["El Flaco", "Juancho"])
    assert juan.alias_principal == "Juan Perez"
    assert juan.apodos == ["El Flaco", "Juancho"]

    exact = repo.find_by_alias("juan perez")
    assert exact is not None
    assert exact.match_type == "exact"
    assert exact.debtor.id == juan.id

    nick = repo.find_by_alias("Juancho")
    assert nick is not None
    assert nick.match_type == "nickname"
    assert nick.debtor.id == juan.id

    fuzzy = repo.find_by_alias("Juan Peres", similarity_threshold=0.4)
    assert fuzzy is not None
    assert fuzzy.match_type == "trigram"
    assert fuzzy.debtor.id == juan.id


def test_transaction_draft_edit_confirm_and_void_preserves_decimal_and_audit() -> None:
    client = FakeSupabaseClient()
    debtors = DebtorRepository(client)
    txs = TransactionRepository(client)

    maria = debtors.create("Maria Gomez")

    draft = txs.create_draft(
        TransactionCreate(
            wamid="wamid.001",
            deudor_id=maria.id,
            tipo=TipoTransaccion.DEUDA_POR_COBRAR,
            monto=Decimal("150.25"),
            moneda=MonedaTipo.USD,
            referencia="REF-991",
            tasa_bcv=Decimal("52.3456"),
            tasa_usdt_p2p=Decimal("60.1234"),
            tasa_personalizada=Decimal("58.0000"),
        )
    )
    assert draft.estado == EstadoTransaccion.PENDING
    assert draft.monto == Decimal("150.25")
    assert txs.exists_by_wamid("wamid.001") is True
    assert txs.exists_by_wamid("wamid.other") is False

    edited = txs.update_draft(
        draft.id,
        TransactionDraftUpdate(monto=Decimal("175.50"), tasa_personalizada=Decimal("62.5000")),
    )
    assert edited.monto == Decimal("175.50")
    assert edited.tasa_personalizada == Decimal("62.5000")

    confirmed = txs.confirm_atomic(draft.id)
    assert confirmed.estado == EstadoTransaccion.CONFIRMED

    updated_maria = debtors.get_by_id(maria.id)
    assert updated_maria is not None
    assert updated_maria.frecuencia_uso == 1

    # No se puede editar una transacción ya confirmada
    with pytest.raises(ValueError, match="pending"):
        txs.update_draft(confirmed.id, TransactionDraftUpdate(monto=Decimal("10.00")))

    # Contabilidad inmutable: anular cambia estado a voided y registra auditoría
    voided = txs.void_transaction(
        confirmed.id,
        motivo="Error de monto",
        contra_wamid="wamid.001.void",
    )
    assert voided.estado == EstadoTransaccion.VOIDED

    actions = [entry["accion"] for entry in client.store["auditoria"]]
    assert actions == ["create_draft", "edit_draft", "confirm", "void"]


def test_debtor_balances_evidence_and_rates_cache() -> None:
    client = FakeSupabaseClient()
    txs = TransactionRepository(client)
    debtor_id = uuid4()
    tx_id = uuid4()

    client.store["v_saldos_deudores"].append(
        {
            "deudor_id": str(debtor_id),
            "alias_principal": "Carlos",
            "moneda": "USD",
            "total_por_cobrar": "200.00",
            "total_abonos_recibidos": "50.25",
            "saldo_por_cobrar": "149.75",
            "total_por_pagar": "0.00",
            "total_abonos_realizados": "0.00",
            "saldo_por_pagar": "0.00",
            "saldo_neto": "149.75",
        }
    )

    balances = txs.get_debtor_balances(debtor_id=debtor_id)
    assert len(balances) == 1
    assert balances[0].saldo_neto == Decimal("149.75")
    assert isinstance(balances[0].saldo_neto, Decimal)

    ev = txs.save_evidence(
        EvidenceCreate(
            transaccion_id=tx_id,
            drive_file_id="drive-file-1",
            drive_web_view_link="https://drive.google.com/file/d/drive-file-1/view",
            file_name="20261202_carlos_abono_recibido_12345678.jpg",
            mime_type="image/jpeg",
            sha256_hash="a" * 64,
            ocr_raw_json={"monto": "50.25", "banco": "Banesco"},
        )
    )
    assert ev.transaccion_id == UUID(str(tx_id))
    assert txs.get_latest_evidence() is not None

    cached = txs.upsert_cached_rates(
        target_date=date(2026, 12, 2),
        tasa_bcv=Decimal("52.1000"),
        tasa_usdt_p2p=Decimal("61.2500"),
    )
    assert cached.tasa_bcv == Decimal("52.1000")
    fetched = txs.get_cached_rates(date(2026, 12, 2))
    assert fetched is not None
    assert fetched.tasa_usdt_p2p == Decimal("61.2500")
