"""Extractor multimodal NLP + OCR usando el SDK `google-genai` (Interactions API)."""

from __future__ import annotations

import base64
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

from google import genai

from app.ai.schemas import ExtractionResult, extraction_json_schema
from app.core.logging import get_logger
from app.db.models import Debtor

logger = get_logger(__name__)

# Sustitución recomendada: `gemini-2.5-flash` está deprecado; usar `gemini-4-hydrogen`.
DEFAULT_GEMINI_MODEL = "gemini-4-hydrogen"
DEFAULT_FALLBACK_MODELS: tuple[str, ...] = ("gemini-3.5-flash-lite", "gemini-3.1-flash-lite")
CARACAS_TZ = ZoneInfo("America/Caracas")

_TRANSIENT_ERROR_MARKERS = (
    "503",
    "429",
    "500",
    "502",
    "504",
    "service_unavailable",
    "unavailable",
    "high demand",
    "overloaded",
    "rate limit",
    "resource_exhausted",
    "timeout",
)


def _is_transient_ai_error(exc: Exception) -> bool:
    status_code = getattr(exc, "status_code", None) or getattr(exc, "code", None)
    if status_code in (429, 500, 502, 503, 504):
        return True
    message = str(exc).lower()
    return any(marker in message for marker in _TRANSIENT_ERROR_MARKERS)


def build_system_instruction(
    frequent_debtors: Sequence[Debtor] = (),
    now_utc: datetime | None = None,
    active_draft_context: str | None = None,
) -> str:
    """Construye el prompt de sistema inyectando los top 20 deudores frecuentes."""
    local_now = (now_utc or datetime.now(UTC)).astimezone(CARACAS_TZ)
    debtor_lines: list[str] = []
    for debtor in list(frequent_debtors)[:20]:
        apodos_str = f" (apodos: {', '.join(debtor.apodos)})" if debtor.apodos else ""
        debtor_lines.append(
            f"- {debtor.alias_principal}{apodos_str} [usos: {debtor.frecuencia_uso}]"
        )
    debtors_block = "\n".join(debtor_lines) if debtor_lines else "- (Sin contactos registrados aún)"

    draft_block = (
        f"\nBORRADOR ACTIVO EN EDICIÓN:\n{active_draft_context}\n"
        if active_draft_context
        else ""
    )

    return (
        "Eres el motor de extracción financiera de DeudAgente, un asistente privado de finanzas "
        "personales en Venezuela (USD, VES, USDT).\n"
        f"Fecha y hora actual (America/Caracas): {local_now.isoformat()}.\n\n"
        "REGLAS ESTRICTAS:\n"
        "1. Devuelve SIEMPRE un objeto JSON válido que cumpla exactamente el esquema provisto.\n"
        "2. Clasifica la intención en uno de: registrar_movimiento, editar_borrador, "
        "consultar_saldo, consultar_balance_divisas, listar_deudores, ver_evidencia, "
        "anular_movimiento, crear_recordatorio, listar_recordatorios, cancelar_recordatorio, "
        "consulta_general.\n"
        "3. Para registrar_movimiento, usa el tipo exacto:\n"
        "   - deuda_por_cobrar: alguien me debe o le presté dinero.\n"
        "   - deuda_por_pagar: yo le debo dinero a alguien o pedí prestado.\n"
        "   - abono_recibido: alguien me pagó o abonó a una deuda.\n"
        "   - abono_realizado: yo pagué o aboné a una deuda mía.\n"
        "   - entrada: ingreso personal no asociado a deuda (sueldo, venta, comisión).\n"
        "   - salida: gasto personal no asociado a deuda (mercado, comida, transporte).\n"
        "   - compra_divisa: compré USD o USDT pagando en bolívares (VES). Coloca el monto en "
        "USD o USDT, moneda='USD' o 'USDT', y la tasa acordada en `tasa_personalizada`.\n"
        "   - venta_divisa: vendí USD o USDT recibiendo bolívares (VES). Coloca el monto en "
        "USD o USDT, moneda='USD' o 'USDT', y la tasa acordada en `tasa_personalizada`.\n"
        "4. Normaliza el alias del contacto usando la lista de deudores frecuentes cuando haya "
        "coincidencia o apodo evidente.\n"
        "5. Expresa `monto`, `monto_esperado` y `tasa_personalizada` como cadenas decimales "
        "exactas con punto decimal (ej. '150.25', '65.00'). Si el usuario menciona una tasa "
        "acordada (ej. 'a tasa 65', 'lo calculamos a 72', 'compré 100$ a 68'), colócala en "
        "`tasa_personalizada`.\n"
        "6. Cuando haya una imagen adjunta (capture de Pago Móvil, Zelle, Binance o banco), "
        "extrae monto, moneda, referencia, fecha y banco en `ocr_raw_json` y combina esos datos "
        "con el texto/caption del usuario dentro de `movimiento`.\n"
        "7. Si existe un borrador activo y el usuario corrige un dato (monto, alias, referencia, "
        "tasa personalizada), usa intent='editar_borrador' con solo los campos a modificar.\n"
        "8. Si el usuario pregunta por su balance de dólares/USDT comprados y vendidos o pide "
        "la hoja de Google Sheets de divisas, usa intent='consultar_balance_divisas'.\n"
        "9. Si el usuario pide un recordatorio para cobrarle a alguien (ej. 'recuérdame "
        "cobrarle a Juan mañana a las 10am', 'recordatorio semanal para cobrarle 50$ a María'), "
        "usa intent='crear_recordatorio' y calcula `programado_para` en formato ISO 8601 "
        "con offset -04:00 usando la fecha actual (si no menciona hora, asume 09:00:00-04:00).\n\n"
        f"TOP 20 DEUDORES FRECUENTES:\n{debtors_block}\n"
        f"{draft_block}"
    )


def _strip_code_fences(raw_text: str) -> str:
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        return "\n".join(lines).strip()
    return cleaned


class FinancialExtractor:
    """Extrae intenciones, entidades financieras y OCR de comprobantes mediante Gemini."""

    def __init__(
        self,
        api_key: str | None = None,
        model: str = DEFAULT_GEMINI_MODEL,
        client: Any | None = None,
        fallback_models: Sequence[str] = DEFAULT_FALLBACK_MODELS,
    ) -> None:
        if client is not None:
            self._client = client
        else:
            if not api_key:
                raise ValueError("Se requiere GEMINI_API_KEY o un cliente genai inyectado.")
            self._client = genai.Client(api_key=api_key)
        self._model = model
        self._fallback_models = tuple(m for m in fallback_models if m != model)

    @property
    def model(self) -> str:
        """Retorna el identificador del modelo Gemini configurado."""
        return self._model

    async def extract(
        self,
        text: str | None = None,
        frequent_debtors: Sequence[Debtor] = (),
        image_bytes: bytes | None = None,
        image_mime_type: str | None = None,
        audio_bytes: bytes | None = None,
        audio_mime_type: str | None = None,
        active_draft_context: str | None = None,
        now_utc: datetime | None = None,
    ) -> ExtractionResult:
        """Ejecuta extracción estructurada NLP/OCR multimodal y devuelve `ExtractionResult`."""
        parts: list[dict[str, Any]] = []
        if text and text.strip():
            parts.append({"type": "text", "text": text.strip()})
        elif image_bytes is not None:
            parts.append(
                {
                    "type": "text",
                    "text": "Analiza este comprobante de pago y extrae todos los datos.",
                }
            )
        elif audio_bytes is not None:
            parts.append(
                {
                    "type": "text",
                    "text": "Escucha esta nota de voz financiera y extrae la intención y datos.",
                }
            )
        else:
            raise ValueError("Se requiere texto, imagen o nota de voz para extraer datos.")

        if image_bytes is not None:
            parts.append(
                {
                    "type": "image",
                    "data": base64.b64encode(image_bytes).decode("ascii"),
                    "mime_type": image_mime_type or "image/jpeg",
                }
            )

        if audio_bytes is not None:
            parts.append(
                {
                    "type": "audio",
                    "data": base64.b64encode(audio_bytes).decode("ascii"),
                    "mime_type": audio_mime_type or "audio/ogg",
                }
            )

        system_instruction = build_system_instruction(
            frequent_debtors=frequent_debtors,
            now_utc=now_utc,
            active_draft_context=active_draft_context,
        )

        candidate_models = (self._model, *self._fallback_models)
        interaction: Any = None
        used_model = self._model
        last_error: Exception | None = None

        for idx, model_name in enumerate(candidate_models):
            try:
                interaction = await self._client.aio.interactions.create(
                    model=model_name,
                    input=parts,
                    system_instruction=system_instruction,
                    response_format={
                        "type": "text",
                        "mime_type": "application/json",
                        "schema_": extraction_json_schema(),
                    },
                    store=False,
                )
                used_model = model_name
                break
            except Exception as exc:
                last_error = exc
                has_more = idx < len(candidate_models) - 1
                if has_more and _is_transient_ai_error(exc):
                    logger.warning(
                        "Modelo Gemini con error transitorio, intentando fallback",
                        extra={"failed_model": model_name, "error": str(exc)[:200]},
                    )
                    continue
                raise

        if interaction is None:
            raise RuntimeError("No se obtuvo respuesta de ningún modelo Gemini.") from last_error

        raw_output = interaction.output_text
        if not raw_output:
            raise RuntimeError("Gemini devolvió una respuesta vacía sin JSON estructurado.")

        cleaned_json = _strip_code_fences(raw_output)
        result = ExtractionResult.model_validate_json(cleaned_json)
        logger.info(
            "Extracción IA completada",
            extra={
                "model": used_model,
                "intent": result.intent.value,
                "has_ocr": result.ocr_raw_json is not None,
            },
        )
        return result
