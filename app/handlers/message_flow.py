"""Máquina de estados conversacional completa (borrador -> confirmar/editar/cancelar/consultas)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from app.ai.extractor import FinancialExtractor
from app.ai.schemas import ExtractionResult, IntentType
from app.config import Settings
from app.core.logging import get_logger
from app.db.debtors import DebtorRepository
from app.db.models import (
    Debtor,
    EstadoTransaccion,
    EvidenceCreate,
    FxBalanceSummary,
    MonedaTipo,
    RecurrenciaRecordatorio,
    ReminderCreate,
    TipoTransaccion,
    Transaction,
    TransactionCreate,
    TransactionDraftUpdate,
)
from app.db.reminders import ReminderRepository
from app.db.transactions import TransactionRepository
from app.drive.sheets import FxSheetsLedger
from app.drive.storage import DriveStorage
from app.rates.service import ExchangeRatesSnapshot, RatesService
from app.security.pin_guard import requires_pin, validate_pin_format, verify_pin
from app.whatsapp.client import IncomingWhatsAppMessage, WhatsAppClient

logger = get_logger(__name__)

CARACAS_TZ = ZoneInfo("America/Caracas")
MONEY_QUANTUM = Decimal("0.01")
FX_TYPES = (TipoTransaccion.COMPRA_DIVISA, TipoTransaccion.VENTA_DIVISA)
FX_CURRENCIES = (MonedaTipo.USD, MonedaTipo.USDT)

_TIPO_LABELS: dict[TipoTransaccion, str] = {
    TipoTransaccion.DEUDA_POR_COBRAR: "Deuda por cobrar",
    TipoTransaccion.DEUDA_POR_PAGAR: "Deuda por pagar",
    TipoTransaccion.ABONO_RECIBIDO: "Abono recibido",
    TipoTransaccion.ABONO_REALIZADO: "Abono realizado",
    TipoTransaccion.ENTRADA: "Entrada",
    TipoTransaccion.SALIDA: "Salida",
    TipoTransaccion.COMPRA_DIVISA: "Compra de divisas",
    TipoTransaccion.VENTA_DIVISA: "Venta de divisas",
}

_RECURRENCIA_LABELS: dict[RecurrenciaRecordatorio, str] = {
    RecurrenciaRecordatorio.ONCE: "Una vez",
    RecurrenciaRecordatorio.DAILY: "Diario",
    RecurrenciaRecordatorio.WEEKLY: "Semanal",
    RecurrenciaRecordatorio.MONTHLY: "Mensual",
}


@dataclass(slots=True)
class PendingCapture:
    """Capture descargado desde WhatsApp en espera de confirmación humana antes de subir a Drive."""

    content: bytes
    mime_type: str
    ocr_raw_json: dict[str, Any] | None = None


@dataclass(slots=True)
class PendingPinChallenge:
    """Operación sensible en espera de verificación de PIN (monto alto o anulación)."""

    action: Literal["confirm", "void"]
    tx_id: UUID
    source_wamid: str
    motivo: str | None = None


class MessageFlowHandler:
    """Orquesta el flujo completo de mensajes entrantes autorizados de DeudAgente."""

    def __init__(
        self,
        settings: Settings,
        whatsapp: WhatsAppClient,
        debtor_repo: DebtorRepository,
        tx_repo: TransactionRepository,
        rates_service: RatesService,
        extractor: FinancialExtractor,
        drive_storage: DriveStorage,
        reminder_repo: ReminderRepository | None = None,
        fx_sheets: FxSheetsLedger | None = None,
    ) -> None:
        self._settings = settings
        self._whatsapp = whatsapp
        self._debtor_repo = debtor_repo
        self._tx_repo = tx_repo
        self._rates_service = rates_service
        self._extractor = extractor
        self._drive_storage = drive_storage
        self._reminder_repo = reminder_repo
        self._fx_sheets = fx_sheets

        # Estado conversacional efímero (los borradores contables viven en Supabase)
        self._processed_wamids: set[str] = set()
        self._pending_captures: dict[UUID, PendingCapture] = {}
        self._editing_draft_by_user: dict[str, UUID] = {}
        self._pending_pin_by_user: dict[str, PendingPinChallenge] = {}

    async def handle_message(self, message: IncomingWhatsAppMessage) -> None:
        """Procesa un mensaje autorizado garantizando idempotencia por `wamid`."""
        if message.wamid in self._processed_wamids or self._tx_repo.exists_by_wamid(message.wamid):
            logger.info(
                "Mensaje duplicado ignorado por idempotencia",
                extra={"wamid": message.wamid},
            )
            return
        self._processed_wamids.add(message.wamid)

        # 1. Acciones de botones interactivos (Confirmar / Editar / Cancelar)
        if message.message_type == "interactive" and message.button_id:
            await self._handle_button_action(message)
            return

        # 2. Verificación de PIN pendiente (nunca se loguea el texto del PIN)
        if message.wa_id in self._pending_pin_by_user and message.text:
            await self._handle_pin_reply(message)
            return

        # 3. Descargar media adjunta (imagen o nota de voz) si corresponde
        image_bytes: bytes | None = None
        image_mime: str | None = None
        audio_bytes: bytes | None = None
        audio_mime: str | None = None

        if message.media_id and message.message_type in ("image", "document"):
            image_bytes, image_mime = await self._whatsapp.download_media(message.media_id)
        elif message.media_id and message.message_type == "audio":
            audio_bytes, audio_mime = await self._whatsapp.download_media(message.media_id)

        user_text = message.text or message.caption
        if not user_text and image_bytes is None and audio_bytes is None:
            await self._whatsapp.send_text(
                message.wa_id,
                "No pude leer contenido de ese mensaje. Envíame texto, nota de voz o un capture.",
            )
            return

        # 4. Contexto de borrador en edición (si el usuario presionó Editar)
        active_draft_id = self._editing_draft_by_user.get(message.wa_id)
        active_draft_context: str | None = None
        if active_draft_id is not None:
            draft = self._tx_repo.get_by_id(active_draft_id)
            if draft is not None and draft.estado == EstadoTransaccion.PENDING:
                active_draft_context = self._format_draft_context(draft)
            else:
                self._editing_draft_by_user.pop(message.wa_id, None)
                active_draft_id = None

        # 5. Extracción multimodal con inyección de top 20 deudores frecuentes
        frequent_debtors = self._debtor_repo.get_top_frequent(limit=20)
        try:
            extraction = await self._extractor.extract(
                text=user_text,
                frequent_debtors=frequent_debtors,
                image_bytes=image_bytes,
                image_mime_type=image_mime,
                audio_bytes=audio_bytes,
                audio_mime_type=audio_mime,
                active_draft_context=active_draft_context,
            )
        except Exception as exc:
            self._processed_wamids.discard(message.wamid)
            logger.error(
                "Error llamando al extractor Gemini",
                extra={"wamid": message.wamid, "error": str(exc)[:250]},
            )
            await self._whatsapp.send_text(
                message.wa_id,
                "El servicio de IA está saturado temporalmente (503). "
                "Por favor reenvía tu mensaje en unos segundos.",
            )
            return

        # Si el usuario estaba explícitamente editando un borrador y envió correcciones
        if active_draft_id is not None and extraction.intent in (
            IntentType.EDITAR_BORRADOR,
            IntentType.REGISTRAR_MOVIMIENTO,
        ):
            await self._handle_edit_draft(message.wa_id, active_draft_id, extraction)
            return

        await self._route_intent(
            message=message,
            extraction=extraction,
            image_bytes=image_bytes,
            image_mime=image_mime,
        )

    async def _route_intent(
        self,
        message: IncomingWhatsAppMessage,
        extraction: ExtractionResult,
        image_bytes: bytes | None,
        image_mime: str | None,
    ) -> None:
        intent = extraction.intent
        if intent == IntentType.REGISTRAR_MOVIMIENTO:
            await self._handle_register_draft(message, extraction, image_bytes, image_mime)
        elif intent == IntentType.EDITAR_BORRADOR:
            latest = self._tx_repo.get_latest_pending()
            if latest is None:
                await self._whatsapp.send_text(
                    message.wa_id,
                    "No tienes ningún borrador pendiente para editar.",
                )
                return
            await self._handle_edit_draft(message.wa_id, latest.id, extraction)
        elif intent == IntentType.CONSULTAR_SALDO:
            await self._handle_balance_query(message.wa_id, extraction)
        elif intent == IntentType.CONSULTAR_BALANCE_DIVISAS:
            await self._handle_fx_balance_query(message.wa_id)
        elif intent == IntentType.LISTAR_DEUDORES:
            await self._handle_list_debtors(message.wa_id)
        elif intent == IntentType.VER_EVIDENCIA:
            await self._handle_view_evidence(message.wa_id, extraction)
        elif intent == IntentType.ANULAR_MOVIMIENTO:
            await self._handle_void_request(message, extraction)
        elif intent == IntentType.CREAR_RECORDATORIO:
            await self._handle_create_reminder(message.wa_id, extraction)
        elif intent == IntentType.LISTAR_RECORDATORIOS:
            await self._handle_list_reminders(message.wa_id)
        elif intent == IntentType.CANCELAR_RECORDATORIO:
            await self._handle_cancel_reminder(message.wa_id, extraction)
        else:
            reply = extraction.respuesta_sugerida or (
                "Puedo registrar deudas, abonos, entradas, salidas y compra/venta de USD/USDT "
                "(con respaldo automático en Google Sheets), gestionar recordatorios de cobro, "
                "consultar saldos, listar deudores, mostrar evidencias o anular movimientos."
            )
            await self._whatsapp.send_text(message.wa_id, reply)

    async def _handle_register_draft(
        self,
        message: IncomingWhatsAppMessage,
        extraction: ExtractionResult,
        image_bytes: bytes | None,
        image_mime: str | None,
    ) -> None:
        mov = extraction.movimiento
        if mov is None or mov.tipo is None or mov.monto is None or mov.moneda is None:
            await self._whatsapp.send_text(
                message.wa_id,
                "Faltan datos para crear el borrador (necesito tipo, monto y moneda). "
                "Ejemplo: 'Juan me abonó 50 USD por pago móvil ref 1234'.",
            )
            return

        debtor: Debtor | None = None
        if mov.alias:
            debtor, _created = self._debtor_repo.get_or_create(mov.alias)

        parent_tx_id: UUID | None = None
        if mov.deuda_padre_referencia:
            parent_tx = self._tx_repo.get_by_reference(mov.deuda_padre_referencia)
            if parent_tx is not None:
                parent_tx_id = parent_tx.id

        rates = await self._rates_service.get_rates(tasa_personalizada=mov.tasa_personalizada)

        referencia = mov.referencia or (
            extraction.ocr_raw_json.referencia if extraction.ocr_raw_json else None
        )

        draft = self._tx_repo.create_draft(
            TransactionCreate(
                wamid=message.wamid,
                deudor_id=debtor.id if debtor else None,
                deuda_padre_id=parent_tx_id,
                tipo=mov.tipo,
                monto=mov.monto,
                moneda=mov.moneda,
                fecha_movimiento=mov.fecha_movimiento or datetime.now(UTC),
                referencia=referencia,
                descripcion=mov.descripcion,
                tasa_bcv=rates.tasa_bcv,
                tasa_usdt_p2p=rates.tasa_usdt_p2p,
                tasa_personalizada=rates.tasa_personalizada,
            )
        )

        has_capture = False
        if image_bytes is not None:
            ocr_dict = (
                extraction.ocr_raw_json.model_dump(mode="json")
                if extraction.ocr_raw_json
                else None
            )
            self._pending_captures[draft.id] = PendingCapture(
                content=image_bytes,
                mime_type=image_mime or "image/jpeg",
                ocr_raw_json=ocr_dict,
            )
            has_capture = True

        summary = self._format_draft_summary(
            tx=draft,
            alias=debtor.alias_principal if debtor else None,
            has_capture=has_capture,
        )
        await self._whatsapp.send_draft_confirmation_buttons(
            to_wa_id=message.wa_id,
            summary_text=summary,
            tx_id=draft.id,
        )

    async def _handle_edit_draft(
        self,
        wa_id: str,
        tx_id: UUID,
        extraction: ExtractionResult,
    ) -> None:
        mov = extraction.movimiento
        if mov is None:
            await self._whatsapp.send_text(
                wa_id,
                "No detecté qué campo deseas cambiar. Indica por ejemplo: 'monto 80' o 'tasa 72'.",
            )
            return

        patch_fields: dict[str, Any] = {}
        alias_name: str | None = None

        if mov.alias is not None:
            debtor, _ = self._debtor_repo.get_or_create(mov.alias)
            patch_fields["deudor_id"] = debtor.id
            alias_name = debtor.alias_principal
        if mov.tipo is not None:
            patch_fields["tipo"] = mov.tipo
        if mov.monto is not None:
            patch_fields["monto"] = mov.monto
        if mov.moneda is not None:
            patch_fields["moneda"] = mov.moneda
        if mov.fecha_movimiento is not None:
            patch_fields["fecha_movimiento"] = mov.fecha_movimiento
        if mov.referencia is not None:
            patch_fields["referencia"] = mov.referencia
        if mov.descripcion is not None:
            patch_fields["descripcion"] = mov.descripcion
        if mov.tasa_personalizada is not None:
            patch_fields["tasa_personalizada"] = mov.tasa_personalizada

        updated = self._tx_repo.update_draft(tx_id, TransactionDraftUpdate(**patch_fields))
        self._editing_draft_by_user.pop(wa_id, None)

        if alias_name is None and updated.deudor_id is not None:
            existing_debtor = self._debtor_repo.get_by_id(updated.deudor_id)
            alias_name = existing_debtor.alias_principal if existing_debtor else None

        summary = self._format_draft_summary(
            tx=updated,
            alias=alias_name,
            has_capture=updated.id in self._pending_captures,
        )
        await self._whatsapp.send_draft_confirmation_buttons(
            to_wa_id=wa_id,
            summary_text=f"Borrador actualizado:\n\n{summary}",
            tx_id=updated.id,
        )

    async def _handle_button_action(self, message: IncomingWhatsAppMessage) -> None:
        button_id = message.button_id or ""
        if "_" not in button_id:
            await self._whatsapp.send_text(message.wa_id, "Acción interactiva no reconocida.")
            return

        action, raw_tx_id = button_id.split("_", maxsplit=1)
        try:
            tx_id = UUID(raw_tx_id)
        except ValueError:
            await self._whatsapp.send_text(message.wa_id, "Identificador de transacción inválido.")
            return

        tx = self._tx_repo.get_by_id(tx_id)
        if tx is None:
            await self._whatsapp.send_text(message.wa_id, "Transacción no encontrada.")
            return

        if tx.estado != EstadoTransaccion.PENDING:
            await self._whatsapp.send_text(
                message.wa_id,
                f"Esta transacción ya fue procesada (estado actual: {tx.estado.value}).",
            )
            return

        if action == "cancel":
            self._tx_repo.cancel_draft(tx.id)
            self._pending_captures.pop(tx.id, None)
            self._editing_draft_by_user.pop(message.wa_id, None)
            await self._whatsapp.send_text(
                message.wa_id,
                "Borrador cancelado. No se modificaron saldos ni se subió evidencia a Drive.",
            )
            return

        if action == "edit":
            self._editing_draft_by_user[message.wa_id] = tx.id
            await self._whatsapp.send_text(
                message.wa_id,
                "Modo edición activo. Escríbeme qué deseas corregir "
                "(monto, alias, moneda, referencia o tasa personalizada).",
            )
            return

        if action == "confirm":
            snapshot = ExchangeRatesSnapshot(
                fecha=tx.fecha_movimiento.astimezone(CARACAS_TZ).date(),
                tasa_bcv=tx.tasa_bcv,
                tasa_usdt_p2p=tx.tasa_usdt_p2p,
                tasa_personalizada=tx.tasa_personalizada,
            )
            usd_eq = snapshot.to_usd_equivalent(tx.monto, tx.moneda)
            if requires_pin(
                action="registrar_movimiento",
                amount_usd_equivalent=usd_eq,
                threshold_usd=self._settings.HIGH_AMOUNT_THRESHOLD_USD,
            ):
                self._pending_pin_by_user[message.wa_id] = PendingPinChallenge(
                    action="confirm",
                    tx_id=tx.id,
                    source_wamid=message.wamid,
                )
                await self._whatsapp.send_text(
                    message.wa_id,
                    f"Este movimiento supera el umbral de seguridad "
                    f"({self._settings.HIGH_AMOUNT_THRESHOLD_USD} USD). "
                    "Ingresa tu PIN de 4–6 dígitos para confirmar (o escribe 'cancelar').",
                )
                return

            await self._finalize_confirmation(message.wa_id, tx)
            return

        await self._whatsapp.send_text(message.wa_id, "Acción interactiva desconocida.")

    async def _handle_pin_reply(self, message: IncomingWhatsAppMessage) -> None:
        challenge = self._pending_pin_by_user[message.wa_id]
        raw_reply = (message.text or "").strip()

        if raw_reply.lower() in {"cancelar", "cancel", "salir"}:
            self._pending_pin_by_user.pop(message.wa_id, None)
            await self._whatsapp.send_text(message.wa_id, "Verificación de PIN cancelada.")
            return

        stored_hash = self._settings.SECURITY_PIN_HASH.get_secret_value()
        if not validate_pin_format(raw_reply) or not verify_pin(raw_reply, stored_hash):
            await self._whatsapp.send_text(
                message.wa_id,
                "PIN incorrecto. Intenta con tu PIN de 4–6 dígitos o escribe 'cancelar'.",
            )
            return

        self._pending_pin_by_user.pop(message.wa_id, None)
        tx = self._tx_repo.get_by_id(challenge.tx_id)
        if tx is None:
            await self._whatsapp.send_text(message.wa_id, "La transacción ya no existe.")
            return

        if challenge.action == "confirm":
            await self._finalize_confirmation(message.wa_id, tx)
            return

        # Anulación inmutable (confirmed -> voided + contra-asiento + auditoria)
        voided = self._tx_repo.void_transaction(
            tx_id=tx.id,
            motivo=challenge.motivo or "Anulación autorizada con PIN",
            contra_wamid=f"{message.wamid}.void",
        )
        if voided.tipo in FX_TYPES and self._fx_sheets is not None:
            try:
                self._fx_sheets.sync_summary(self._tx_repo.get_fx_balance())
            except Exception as exc:
                logger.warning(
                    "No se pudo actualizar Resumen en Google Sheets tras anulación FX",
                    extra={"error": str(exc)},
                )
        await self._whatsapp.send_text(
            message.wa_id,
            f"Movimiento anulado correctamente (estado: {voided.estado.value}). "
            f"Se registró el contra-asiento y la auditoría inmutable.",
        )

    async def _finalize_confirmation(self, wa_id: str, draft: Transaction) -> None:
        confirmed = self._tx_repo.confirm_atomic(draft.id)
        self._editing_draft_by_user.pop(wa_id, None)

        alias_name = "sin_alias"
        if confirmed.deudor_id is not None:
            debtor = self._debtor_repo.get_by_id(confirmed.deudor_id)
            if debtor is not None:
                alias_name = debtor.alias_principal

        drive_link: str | None = None
        pending_capture = self._pending_captures.pop(confirmed.id, None)
        if pending_capture is not None:
            upload_res = self._drive_storage.upload_evidence(
                content=pending_capture.content,
                mime_type=pending_capture.mime_type,
                alias=alias_name,
                tipo=confirmed.tipo.value,
                tx_id=confirmed.id,
                fecha=confirmed.fecha_movimiento,
            )
            self._tx_repo.save_evidence(
                EvidenceCreate(
                    transaccion_id=confirmed.id,
                    drive_file_id=upload_res.drive_file_id,
                    drive_web_view_link=upload_res.drive_web_view_link,
                    file_name=upload_res.file_name,
                    mime_type=upload_res.mime_type,
                    sha256_hash=upload_res.sha256_hash,
                    ocr_raw_json=pending_capture.ocr_raw_json,
                )
            )
            drive_link = upload_res.drive_web_view_link

        lines = [
            "Movimiento confirmado",
            f"- Tipo: {_TIPO_LABELS[confirmed.tipo]}",
            f"- Monto: {confirmed.monto:.2f} {confirmed.moneda.value}",
        ]
        if confirmed.deudor_id is not None:
            lines.append(f"- Contacto: {alias_name}")
        if confirmed.referencia:
            lines.append(f"- Referencia: {confirmed.referencia}")
        if confirmed.tasa_personalizada is not None:
            lines.append(f"- Tasa acordada: {confirmed.tasa_personalizada:.4f}")
        if drive_link:
            lines.append(f"- Evidencia privada (Drive): {drive_link}")

        if confirmed.deudor_id is not None:
            balances = self._tx_repo.get_debtor_balances(confirmed.deudor_id)
            if balances:
                lines.append("\nSaldo actualizado:")
                for bal in balances:
                    lines.append(
                        f"  * {bal.moneda.value}: Por cobrar {bal.saldo_por_cobrar:.2f} | "
                        f"Por pagar {bal.saldo_por_pagar:.2f} | Neto {bal.saldo_neto:.2f}"
                    )

        if confirmed.tipo in FX_TYPES and confirmed.moneda in FX_CURRENCIES:
            fx_summary = self._tx_repo.get_fx_balance()
            tasa_aplicada = (
                confirmed.tasa_personalizada or confirmed.tasa_usdt_p2p or confirmed.tasa_bcv
            )
            if tasa_aplicada is not None:
                total_ves = (confirmed.monto * tasa_aplicada).quantize(
                    MONEY_QUANTUM, rounding=ROUND_HALF_UP
                )
                lines.append(
                    f"- Equivalente VES: {total_ves:.2f} VES (tasa {tasa_aplicada:.4f})"
                )
            lines.append(
                f"\nBalance neto divisas (USD+USDT): {fx_summary.saldo_neto_usd_equiv:.2f}"
            )
            if self._fx_sheets is not None:
                try:
                    sync_res = self._fx_sheets.record_fx_transaction(
                        tx=confirmed,
                        summary=fx_summary,
                        alias=alias_name if confirmed.deudor_id is not None else None,
                    )
                    lines.append(f"- Respaldo Google Sheets: {sync_res.spreadsheet_url}")
                except Exception as exc:
                    logger.warning(
                        "Transacción FX confirmada pero falló sincronización con Google Sheets",
                        extra={"tx_id": str(confirmed.id), "error": str(exc)},
                    )
                    lines.append(
                        "- Aviso: guardado en Supabase, pero no se pudo sincronizar Google Sheets."
                    )

        await self._whatsapp.send_text(wa_id, "\n".join(lines))

    async def _handle_balance_query(self, wa_id: str, extraction: ExtractionResult) -> None:
        if extraction.consulta_alias:
            match = self._debtor_repo.find_by_alias(extraction.consulta_alias)
            if match is None:
                await self._whatsapp.send_text(
                    wa_id,
                    f"No encontré ningún contacto parecido a '{extraction.consulta_alias}'.",
                )
                return
            balances = self._tx_repo.get_debtor_balances(match.debtor.id)
            if not balances:
                await self._whatsapp.send_text(
                    wa_id,
                    f"{match.debtor.alias_principal} no tiene saldo pendiente confirmado.",
                )
                return
            lines = [f"Saldo de {match.debtor.alias_principal}:"]
            for bal in balances:
                lines.append(
                    f"- {bal.moneda.value}: Por cobrar {bal.saldo_por_cobrar:.2f} | "
                    f"Por pagar {bal.saldo_por_pagar:.2f} | Neto {bal.saldo_neto:.2f}"
                )
            await self._whatsapp.send_text(wa_id, "\n".join(lines))
            return

        now_local = datetime.now(UTC).astimezone(CARACAS_TZ)
        year = extraction.consulta_anio or now_local.year
        month = extraction.consulta_mes or now_local.month
        summary = self._tx_repo.get_monthly_summary(year=year, month=month)

        if summary.transaction_count == 0:
            await self._whatsapp.send_text(
                wa_id,
                f"No hay movimientos confirmados registrados en {year}-{month:02d}.",
            )
            return

        lines = [f"Resumen del mes {year}-{month:02d} ({summary.transaction_count} movimientos):"]
        for moneda, by_tipo in summary.totals_by_currency.items():
            lines.append(f"\n[{moneda.value}]")
            for tipo, total in by_tipo.items():
                lines.append(f"  - {_TIPO_LABELS[tipo]}: {total:.2f}")
        await self._whatsapp.send_text(wa_id, "\n".join(lines))

    async def _handle_list_debtors(self, wa_id: str) -> None:
        balances = self._tx_repo.get_debtor_balances()
        active = [
            b
            for b in balances
            if b.saldo_por_cobrar != Decimal("0.00") or b.saldo_por_pagar != Decimal("0.00")
        ]
        if active:
            lines = ["Deudores con saldo activo:"]
            for bal in active:
                lines.append(
                    f"- {bal.alias_principal} ({bal.moneda.value}): "
                    f"Cobrar {bal.saldo_por_cobrar:.2f} | Pagar {bal.saldo_por_pagar:.2f} | "
                    f"Neto {bal.saldo_neto:.2f}"
                )
            await self._whatsapp.send_text(wa_id, "\n".join(lines))
            return

        all_debtors = self._debtor_repo.list_all()
        if not all_debtors:
            await self._whatsapp.send_text(wa_id, "Aún no tienes deudores registrados.")
            return
        names = ", ".join(d.alias_principal for d in all_debtors[:20])
        await self._whatsapp.send_text(
            wa_id,
            f"Todos los contactos están en saldo 0. Contactos registrados: {names}.",
        )

    async def _handle_view_evidence(self, wa_id: str, extraction: ExtractionResult) -> None:
        evidence = None
        if extraction.consulta_referencia:
            tx = self._tx_repo.get_by_reference(extraction.consulta_referencia)
            if tx is not None:
                evidence = self._tx_repo.get_evidence_by_transaction(tx.id)
        else:
            evidence = self._tx_repo.get_latest_evidence()

        if evidence is None:
            await self._whatsapp.send_text(
                wa_id,
                "No encontré ninguna evidencia registrada para esa búsqueda.",
            )
            return

        await self._whatsapp.send_text(
            wa_id,
            f"Evidencia encontrada:\n"
            f"- Archivo: {evidence.file_name}\n"
            f"- SHA-256: {evidence.sha256_hash[:16]}...\n"
            f"- Enlace privado Drive: {evidence.drive_web_view_link}",
        )

    async def _handle_void_request(
        self,
        message: IncomingWhatsAppMessage,
        extraction: ExtractionResult,
    ) -> None:
        if not extraction.consulta_referencia:
            await self._whatsapp.send_text(
                message.wa_id,
                "Indícame la referencia exacta de la transacción confirmada que deseas anular.",
            )
            return

        tx = self._tx_repo.get_by_reference(extraction.consulta_referencia)
        if tx is None or tx.estado != EstadoTransaccion.CONFIRMED:
            await self._whatsapp.send_text(
                message.wa_id,
                f"No encontré una transacción confirmada con referencia "
                f"'{extraction.consulta_referencia}'.",
            )
            return

        self._pending_pin_by_user[message.wa_id] = PendingPinChallenge(
            action="void",
            tx_id=tx.id,
            source_wamid=message.wamid,
            motivo=extraction.motivo_anulacion,
        )
        await self._whatsapp.send_text(
            message.wa_id,
            f"Vas a anular el movimiento ref '{tx.referencia}' por "
            f"{tx.monto:.2f} {tx.moneda.value}. "
            "Ingresa tu PIN de 4–6 dígitos para autorizar la anulación (o escribe 'cancelar').",
        )

    async def _handle_fx_balance_query(self, wa_id: str) -> None:
        summary: FxBalanceSummary = self._tx_repo.get_fx_balance()
        if not summary.by_currency:
            await self._whatsapp.send_text(
                wa_id,
                "Aún no tienes compras ni ventas de USD/USDT confirmadas.",
            )
            return

        lines = ["Balance de compra y venta de divisas (USD / USDT):"]
        for item in summary.by_currency:
            lines.append(f"\n[{item.moneda.value}]")
            lines.append(
                f"  - Comprado: {item.total_comprado:.2f} ({item.operaciones_compra} ops) | "
                f"Vendido: {item.total_vendido:.2f} ({item.operaciones_venta} ops)"
            )
            lines.append(f"  - Saldo neto: {item.saldo_neto_divisa:.2f} {item.moneda.value}")
            buy_str = (
                f"{item.tasa_promedio_compra:.4f}"
                if item.tasa_promedio_compra is not None
                else "N/D"
            )
            sell_str = (
                f"{item.tasa_promedio_venta:.4f}"
                if item.tasa_promedio_venta is not None
                else "N/D"
            )
            lines.append(f"  - Tasa prom. compra: {buy_str} | venta: {sell_str}")
            if item.spread_promedio_ves is not None:
                pnl_str = (
                    f"{item.ganancia_realizada_ves:.2f} VES"
                    if item.ganancia_realizada_ves is not None
                    else "N/D"
                )
                lines.append(
                    f"  - Spread prom.: {item.spread_promedio_ves:.4f} VES | "
                    f"Ganancia realizada: {pnl_str}"
                )

        lines.append("\n[TOTAL CONSOLIDADO USD+USDT]")
        lines.append(
            f"  - Comprado: {summary.total_comprado_usd_equiv:.2f} | "
            f"Vendido: {summary.total_vendido_usd_equiv:.2f} | "
            f"Neto: {summary.saldo_neto_usd_equiv:.2f}"
        )
        lines.append(
            f"  - VES compras: {summary.ves_gastado_compras:.2f} | "
            f"VES ventas: {summary.ves_recibido_ventas:.2f}"
        )
        if self._fx_sheets is not None:
            try:
                sheet_url = self._fx_sheets.get_spreadsheet_url()
                lines.append(f"\nHoja Google Sheets: {sheet_url}")
            except Exception as exc:
                logger.warning(
                    "No se pudo obtener enlace de Google Sheets FX",
                    extra={"error": str(exc)},
                )

        await self._whatsapp.send_text(wa_id, "\n".join(lines))

    async def _handle_create_reminder(self, wa_id: str, extraction: ExtractionResult) -> None:
        if self._reminder_repo is None:
            await self._whatsapp.send_text(
                wa_id,
                "El módulo de recordatorios no está habilitado en esta instancia.",
            )
            return

        rem = extraction.recordatorio
        if rem is None or not rem.alias or rem.programado_para is None:
            await self._whatsapp.send_text(
                wa_id,
                "Para crear un recordatorio necesito el contacto y la fecha/hora. "
                "Ejemplo: 'Recuérdame cobrarle 50$ a Juan mañana a las 10am'.",
            )
            return

        scheduled_dt = rem.programado_para
        if scheduled_dt.tzinfo is None:
            scheduled_dt = scheduled_dt.replace(tzinfo=CARACAS_TZ)

        debtor, _ = self._debtor_repo.get_or_create(rem.alias)
        created = self._reminder_repo.create(
            ReminderCreate(
                deudor_id=debtor.id,
                monto_esperado=rem.monto_esperado,
                moneda=rem.moneda or MonedaTipo.USD,
                mensaje=rem.mensaje,
                programado_para=scheduled_dt.astimezone(UTC),
                recurrencia=rem.recurrencia,
            )
        )

        local_str = created.programado_para.astimezone(CARACAS_TZ).strftime("%Y-%m-%d %H:%M")
        lines = [
            "Recordatorio de cobro programado",
            f"- ID: {str(created.id)[:8]}",
            f"- Contacto: {debtor.alias_principal}",
            f"- Fecha/hora: {local_str} (VET)",
            f"- Frecuencia: {_RECURRENCIA_LABELS[created.recurrencia]}",
        ]
        if created.monto_esperado is not None:
            lines.append(
                f"- Monto a cobrar: {created.monto_esperado:.2f} {created.moneda.value}"
            )
        if created.mensaje:
            lines.append(f"- Nota: {created.mensaje}")

        await self._whatsapp.send_text(wa_id, "\n".join(lines))

    async def _handle_list_reminders(self, wa_id: str) -> None:
        if self._reminder_repo is None:
            await self._whatsapp.send_text(
                wa_id,
                "El módulo de recordatorios no está habilitado en esta instancia.",
            )
            return

        pending = self._reminder_repo.list_pending()
        if not pending:
            await self._whatsapp.send_text(
                wa_id,
                "No tienes recordatorios de cobro pendientes.",
            )
            return

        lines = ["Recordatorios de cobro pendientes:"]
        for item in pending:
            debtor = self._debtor_repo.get_by_id(item.deudor_id)
            alias = debtor.alias_principal if debtor else "Contacto"
            local_str = item.programado_para.astimezone(CARACAS_TZ).strftime("%Y-%m-%d %H:%M")
            amount_part = (
                f" | {item.monto_esperado:.2f} {item.moneda.value}"
                if item.monto_esperado is not None
                else ""
            )
            note_part = f" — {item.mensaje}" if item.mensaje else ""
            lines.append(
                f"- [{str(item.id)[:8]}] {alias} ({local_str} VET, "
                f"{_RECURRENCIA_LABELS[item.recurrencia]}){amount_part}{note_part}"
            )
        await self._whatsapp.send_text(wa_id, "\n".join(lines))

    async def _handle_cancel_reminder(self, wa_id: str, extraction: ExtractionResult) -> None:
        if self._reminder_repo is None:
            await self._whatsapp.send_text(
                wa_id,
                "El módulo de recordatorios no está habilitado en esta instancia.",
            )
            return

        rem = extraction.recordatorio
        short_id = rem.recordatorio_id_corto.strip().lower() if (
            rem and rem.recordatorio_id_corto
        ) else None
        alias_query = (rem.alias if rem else None) or extraction.consulta_alias

        candidates = self._reminder_repo.list_pending()
        targets = []
        if short_id:
            targets = [item for item in candidates if str(item.id).lower().startswith(short_id)]
        elif alias_query:
            match = self._debtor_repo.find_by_alias(alias_query)
            if match is not None:
                targets = [item for item in candidates if item.deudor_id == match.debtor.id]

        if not targets:
            await self._whatsapp.send_text(
                wa_id,
                "No encontré ningún recordatorio pendiente que coincida para cancelar.",
            )
            return

        for item in targets:
            self._reminder_repo.cancel(item.id)

        await self._whatsapp.send_text(
            wa_id,
            f"Se cancelaron {len(targets)} recordatorio(s) de cobro correctamente.",
        )

    def _format_draft_summary(
        self,
        tx: Transaction,
        alias: str | None,
        has_capture: bool,
    ) -> str:
        local_dt = tx.fecha_movimiento.astimezone(CARACAS_TZ).strftime("%Y-%m-%d %H:%M")
        lines = [
            "Confirma este movimiento (borrador):",
            f"- Tipo: {_TIPO_LABELS[tx.tipo]}",
            f"- Contacto: {alias or 'N/A'}",
            f"- Monto: {tx.monto:.2f} {tx.moneda.value}",
            f"- Fecha: {local_dt} (VET)",
        ]
        if tx.referencia:
            lines.append(f"- Referencia: {tx.referencia}")
        if tx.descripcion:
            lines.append(f"- Detalle: {tx.descripcion}")

        bcv_str = f"{tx.tasa_bcv:.4f}" if tx.tasa_bcv is not None else "N/D"
        p2p_str = f"{tx.tasa_usdt_p2p:.4f}" if tx.tasa_usdt_p2p is not None else "N/D"
        lines.append(f"- Tasa BCV: {bcv_str} | Binance P2P: {p2p_str}")
        if tx.tasa_personalizada is not None:
            lines.append(f"- Tasa personalizada: {tx.tasa_personalizada:.4f}")
        if tx.tipo in FX_TYPES and tx.moneda in FX_CURRENCIES:
            tasa_eff = tx.tasa_personalizada or tx.tasa_usdt_p2p or tx.tasa_bcv
            if tasa_eff is not None:
                total_ves = (tx.monto * tasa_eff).quantize(MONEY_QUANTUM, rounding=ROUND_HALF_UP)
                lines.append(f"- Equivalente VES: {total_ves:.2f} VES (tasa {tasa_eff:.4f})")
        lines.append(f"- Capture adjunto: {'Sí (se subirá al confirmar)' if has_capture else 'No'}")
        return "\n".join(lines)

    def _format_draft_context(self, tx: Transaction) -> str:
        return (
            f"id={tx.id}, tipo={tx.tipo.value}, monto={tx.monto}, moneda={tx.moneda.value}, "
            f"referencia={tx.referencia}, tasa_personalizada={tx.tasa_personalizada}"
        )
