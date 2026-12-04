"""Despachador programado de recordatorios de cobro por WhatsApp (cron cada hora)."""

from __future__ import annotations

import asyncio
import sys
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import BaseModel

from app.config import Settings, get_settings
from app.core.logging import configure_logging, get_logger
from app.db.client import create_supabase_client
from app.db.debtors import DebtorRepository
from app.db.models import CollectionReminder, DebtorBalance
from app.db.reminders import ReminderRepository
from app.db.transactions import TransactionRepository
from app.whatsapp.client import WhatsAppClient

logger = get_logger(__name__)

CARACAS_TZ = ZoneInfo("America/Caracas")


class DispatchSummary(BaseModel):
    """Resumen de ejecución del despachador de recordatorios."""

    due_count: int = 0
    sent_count: int = 0
    failed_count: int = 0
    sent_ids: list[str] = []


def _format_amount_summary(
    reminder: CollectionReminder,
    balances: list[DebtorBalance],
) -> str:
    if reminder.monto_esperado is not None:
        return f"{reminder.monto_esperado:.2f} {reminder.moneda.value}"

    receivables = [b for b in balances if b.saldo_por_cobrar > Decimal("0.00")]
    if receivables:
        return ", ".join(f"{b.saldo_por_cobrar:.2f} {b.moneda.value}" for b in receivables)
    return "saldo pendiente por confirmar"


def _build_reminder_text(
    alias: str,
    amount_summary: str,
    reminder: CollectionReminder,
) -> str:
    local_str = reminder.programado_para.astimezone(CARACAS_TZ).strftime("%Y-%m-%d %H:%M")
    lines = [
        f"Recordatorio de cobro ({local_str} VET):",
        f"- Contacto: {alias}",
        f"- Monto a cobrar: {amount_summary}",
    ]
    if reminder.mensaje:
        lines.append(f"- Nota: {reminder.mensaje}")
    lines.append(f"- ID: {str(reminder.id)[:8]}")
    return "\n".join(lines)


async def dispatch_due_reminders(
    settings: Settings,
    reminder_repo: ReminderRepository,
    debtor_repo: DebtorRepository,
    tx_repo: TransactionRepository,
    whatsapp: Any,
    now_utc: datetime | None = None,
) -> DispatchSummary:
    """Envía todos los recordatorios vencidos usando plantilla Meta (si existe) o texto libre."""
    effective_now = (now_utc or datetime.now(UTC)).astimezone(UTC)
    due = reminder_repo.get_due_reminders(as_of=effective_now)
    summary = DispatchSummary(due_count=len(due))

    template_name = (settings.WHATSAPP_REMINDER_TEMPLATE_NAME or "").strip() or None
    template_lang = settings.WHATSAPP_REMINDER_TEMPLATE_LANG

    for item in due:
        debtor = debtor_repo.get_by_id(item.deudor_id)
        alias = debtor.alias_principal if debtor else "Contacto"
        balances = tx_repo.get_debtor_balances(item.deudor_id)
        amount_summary = _format_amount_summary(item, balances)
        note_text = item.mensaje or "Cobro programado"

        try:
            if template_name:
                try:
                    await whatsapp.send_template(
                        to_wa_id=settings.ALLOWED_WA_ID,
                        template_name=template_name,
                        language_code=template_lang,
                        body_parameters=[alias, amount_summary, note_text],
                    )
                except Exception as tpl_exc:
                    logger.warning(
                        "Fallo enviando plantilla Meta de recordatorio, intentando texto libre",
                        extra={"reminder_id": str(item.id), "error": str(tpl_exc)},
                    )
                    await whatsapp.send_text(
                        settings.ALLOWED_WA_ID,
                        _build_reminder_text(alias, amount_summary, item),
                    )
            else:
                await whatsapp.send_text(
                    settings.ALLOWED_WA_ID,
                    _build_reminder_text(alias, amount_summary, item),
                )

            reminder_repo.mark_sent(item.id, sent_at=effective_now)
            summary.sent_count += 1
            summary.sent_ids.append(str(item.id))
            logger.info(
                "Recordatorio de cobro enviado",
                extra={"reminder_id": str(item.id), "recurrencia": item.recurrencia.value},
            )
        except Exception as exc:
            summary.failed_count += 1
            logger.error(
                "Error enviando recordatorio de cobro",
                extra={"reminder_id": str(item.id), "error": str(exc)},
            )

    return summary


async def _run_cli() -> int:
    settings: Settings = get_settings()
    configure_logging(settings.LOG_LEVEL)

    supabase_client = create_supabase_client(settings)
    debtor_repo = DebtorRepository(supabase_client)
    tx_repo = TransactionRepository(supabase_client)
    reminder_repo = ReminderRepository(supabase_client)
    whatsapp = WhatsAppClient(
        token=settings.WHATSAPP_TOKEN.get_secret_value(),
        phone_number_id=settings.WHATSAPP_PHONE_NUMBER_ID,
    )

    result = await dispatch_due_reminders(
        settings=settings,
        reminder_repo=reminder_repo,
        debtor_repo=debtor_repo,
        tx_repo=tx_repo,
        whatsapp=whatsapp,
    )
    print(
        f"Recordatorios procesados: vencidos={result.due_count}, "
        f"enviados={result.sent_count}, fallidos={result.failed_count}"
    )
    return 1 if result.failed_count > 0 else 0


def main() -> int:
    return asyncio.run(_run_cli())


if __name__ == "__main__":
    sys.exit(main())
