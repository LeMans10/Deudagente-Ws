"""Capa de acceso a datos en Supabase (PostgreSQL)."""

from app.db.client import get_supabase_client
from app.db.debtors import DebtorRepository
from app.db.models import (
    CachedRates,
    Debtor,
    DebtorBalance,
    DebtorMatch,
    EstadoTransaccion,
    Evidence,
    EvidenceCreate,
    MonedaTipo,
    MonthlySummary,
    TipoTransaccion,
    Transaction,
    TransactionCreate,
    TransactionDraftUpdate,
)
from app.db.transactions import TransactionRepository

__all__ = [
    "CachedRates",
    "Debtor",
    "DebtorBalance",
    "DebtorMatch",
    "DebtorRepository",
    "EstadoTransaccion",
    "Evidence",
    "EvidenceCreate",
    "MonedaTipo",
    "MonthlySummary",
    "TipoTransaccion",
    "Transaction",
    "TransactionCreate",
    "TransactionDraftUpdate",
    "TransactionRepository",
    "get_supabase_client",
]
