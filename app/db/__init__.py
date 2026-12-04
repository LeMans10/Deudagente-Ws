"""Capa de acceso a datos en Supabase (PostgreSQL)."""

from app.db.client import get_supabase_client
from app.db.debtors import DebtorRepository
from app.db.models import (
    CachedRates,
    CollectionReminder,
    Debtor,
    DebtorBalance,
    DebtorMatch,
    EstadoRecordatorio,
    EstadoTransaccion,
    Evidence,
    EvidenceCreate,
    FxBalanceSummary,
    FxCurrencyBalance,
    MonedaTipo,
    MonthlySummary,
    RecurrenciaRecordatorio,
    ReminderCreate,
    TipoTransaccion,
    Transaction,
    TransactionCreate,
    TransactionDraftUpdate,
)
from app.db.reminders import ReminderRepository
from app.db.transactions import TransactionRepository

__all__ = [
    "CachedRates",
    "CollectionReminder",
    "Debtor",
    "DebtorBalance",
    "DebtorMatch",
    "DebtorRepository",
    "EstadoRecordatorio",
    "EstadoTransaccion",
    "Evidence",
    "EvidenceCreate",
    "FxBalanceSummary",
    "FxCurrencyBalance",
    "MonedaTipo",
    "MonthlySummary",
    "RecurrenciaRecordatorio",
    "ReminderCreate",
    "ReminderRepository",
    "TipoTransaccion",
    "Transaction",
    "TransactionCreate",
    "TransactionDraftUpdate",
    "TransactionRepository",
    "get_supabase_client",
]
