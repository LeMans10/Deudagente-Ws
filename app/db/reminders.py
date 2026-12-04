"""Repositorio de recordatorios de cobro (`recordatorios_cobro`) en Supabase."""

from __future__ import annotations

import calendar
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from app.db.models import (
    CollectionReminder,
    EstadoRecordatorio,
    RecurrenciaRecordatorio,
    ReminderCreate,
)

CARACAS_TZ = ZoneInfo("America/Caracas")


def compute_next_schedule(
    current_utc: datetime,
    recurrencia: RecurrenciaRecordatorio,
) -> datetime | None:
    """Calcula la próxima fecha/hora UTC respetando el reloj local `America/Caracas`."""
    if recurrencia == RecurrenciaRecordatorio.ONCE:
        return None

    local_dt = current_utc.astimezone(CARACAS_TZ)
    if recurrencia == RecurrenciaRecordatorio.DAILY:
        next_local = local_dt + timedelta(days=1)
    elif recurrencia == RecurrenciaRecordatorio.WEEKLY:
        next_local = local_dt + timedelta(days=7)
    else:
        # Monthly: avanzar un mes ajustando el último día del mes si corresponde (ej. 31 -> 28/30)
        next_year = local_dt.year + (1 if local_dt.month == 12 else 0)
        next_month = 1 if local_dt.month == 12 else local_dt.month + 1
        last_day = calendar.monthrange(next_year, next_month)[1]
        next_local = local_dt.replace(
            year=next_year,
            month=next_month,
            day=min(local_dt.day, last_day),
        )
    return next_local.astimezone(UTC)


class ReminderRepository:
    """Gestiona los recordatorios de cobro en Supabase."""

    def __init__(self, client: Any) -> None:
        self._client = client

    def create(self, reminder: ReminderCreate) -> CollectionReminder:
        """Crea un recordatorio de cobro en estado `pending`."""
        response = (
            self._client.table("recordatorios_cobro")
            .insert(reminder.to_db_payload())
            .execute()
        )
        rows = response.data or []
        if not rows:
            raise RuntimeError("Supabase no retornó el recordatorio creado.")
        return CollectionReminder.model_validate(rows[0])

    def get_by_id(self, reminder_id: UUID) -> CollectionReminder | None:
        """Obtiene un recordatorio por UUID."""
        response = (
            self._client.table("recordatorios_cobro")
            .select("*")
            .eq("id", str(reminder_id))
            .limit(1)
            .execute()
        )
        rows = response.data or []
        return CollectionReminder.model_validate(rows[0]) if rows else None

    def list_pending(self, debtor_id: UUID | None = None) -> list[CollectionReminder]:
        """Lista recordatorios pendientes ordenados cronológicamente."""
        query = (
            self._client.table("recordatorios_cobro")
            .select("*")
            .eq("estado", EstadoRecordatorio.PENDING.value)
        )
        if debtor_id is not None:
            query = query.eq("deudor_id", str(debtor_id))
        response = query.order("programado_para", desc=False).execute()
        return [CollectionReminder.model_validate(row) for row in (response.data or [])]

    def get_due_reminders(self, as_of: datetime | None = None) -> list[CollectionReminder]:
        """Retorna todos los recordatorios `pending` cuya fecha programada ya se cumplió."""
        cutoff = (as_of or datetime.now(UTC)).astimezone(UTC).isoformat()
        response = (
            self._client.table("recordatorios_cobro")
            .select("*")
            .eq("estado", EstadoRecordatorio.PENDING.value)
            .lte("programado_para", cutoff)
            .order("programado_para", desc=False)
            .execute()
        )
        return [CollectionReminder.model_validate(row) for row in (response.data or [])]

    def mark_sent(
        self,
        reminder_id: UUID,
        sent_at: datetime | None = None,
    ) -> CollectionReminder:
        """Registra el envío; si es recurrente reprograma la siguiente ocurrencia."""
        current = self.get_by_id(reminder_id)
        if current is None:
            raise LookupError(f"Recordatorio no encontrado: {reminder_id}")

        effective_sent = (sent_at or datetime.now(UTC)).astimezone(UTC)
        next_run = compute_next_schedule(current.programado_para, current.recurrencia)

        if next_run is not None:
            # Si hubo retraso de varios ciclos, avanzar hasta quedar en el futuro respecto a sent_at
            while next_run <= effective_sent:
                candidate = compute_next_schedule(next_run, current.recurrencia)
                if candidate is None:
                    break
                next_run = candidate
            patch = {
                "estado": EstadoRecordatorio.PENDING.value,
                "programado_para": next_run.isoformat(),
                "ultimo_envio": effective_sent.isoformat(),
            }
        else:
            patch = {
                "estado": EstadoRecordatorio.SENT.value,
                "ultimo_envio": effective_sent.isoformat(),
            }

        response = (
            self._client.table("recordatorios_cobro")
            .update(patch)
            .eq("id", str(reminder_id))
            .execute()
        )
        rows = response.data or []
        if not rows:
            raise RuntimeError(f"No se pudo actualizar el recordatorio {reminder_id}.")
        return CollectionReminder.model_validate(rows[0])

    def mark_completed(self, reminder_id: UUID) -> CollectionReminder:
        """Marca un recordatorio como `completed`."""
        response = (
            self._client.table("recordatorios_cobro")
            .update({"estado": EstadoRecordatorio.COMPLETED.value})
            .eq("id", str(reminder_id))
            .execute()
        )
        rows = response.data or []
        if not rows:
            raise LookupError(f"Recordatorio no encontrado: {reminder_id}")
        return CollectionReminder.model_validate(rows[0])

    def cancel(self, reminder_id: UUID) -> CollectionReminder:
        """Cancela un recordatorio pendiente."""
        response = (
            self._client.table("recordatorios_cobro")
            .update({"estado": EstadoRecordatorio.CANCELLED.value})
            .eq("id", str(reminder_id))
            .execute()
        )
        rows = response.data or []
        if not rows:
            raise LookupError(f"Recordatorio no encontrado: {reminder_id}")
        return CollectionReminder.model_validate(rows[0])
