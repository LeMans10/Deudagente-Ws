"""Cliente asíncrono para WhatsApp Cloud API (texto, botones interactivos y media)."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import httpx
from pydantic import BaseModel

from app.core.logging import get_logger

logger = get_logger(__name__)

META_GRAPH_API_VERSION = "v21.0"
META_GRAPH_BASE_URL = f"https://graph.facebook.com/{META_GRAPH_API_VERSION}"


class IncomingWhatsAppMessage(BaseModel):
    """Mensaje normalizado recibido desde el webhook de WhatsApp Cloud API."""

    wamid: str
    wa_id: str
    timestamp: str | None = None
    message_type: str
    text: str | None = None
    caption: str | None = None
    media_id: str | None = None
    mime_type: str | None = None
    button_id: str | None = None
    button_title: str | None = None


def parse_webhook_messages(payload: dict[str, Any]) -> list[IncomingWhatsAppMessage]:
    """Extrae y normaliza mensajes entrantes desde el payload JSON de Meta."""
    messages: list[IncomingWhatsAppMessage] = []
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            for msg in value.get("messages", []):
                wamid = str(msg.get("id", "")).strip()
                wa_id = str(msg.get("from", "")).strip()
                msg_type = str(msg.get("type", "unknown")).strip()
                if not wamid or not wa_id:
                    continue

                text_body: str | None = None
                caption: str | None = None
                media_id: str | None = None
                mime_type: str | None = None
                button_id: str | None = None
                button_title: str | None = None

                if msg_type == "text":
                    text_body = msg.get("text", {}).get("body")
                elif msg_type == "image":
                    image_obj = msg.get("image", {})
                    media_id = image_obj.get("id")
                    mime_type = image_obj.get("mime_type", "image/jpeg")
                    caption = image_obj.get("caption")
                elif msg_type == "audio":
                    audio_obj = msg.get("audio", {})
                    media_id = audio_obj.get("id")
                    mime_type = audio_obj.get("mime_type", "audio/ogg")
                elif msg_type == "document":
                    doc_obj = msg.get("document", {})
                    media_id = doc_obj.get("id")
                    mime_type = doc_obj.get("mime_type", "application/octet-stream")
                    caption = doc_obj.get("caption")
                elif msg_type == "interactive":
                    interactive = msg.get("interactive", {})
                    reply = interactive.get("button_reply") or interactive.get("list_reply") or {}
                    button_id = reply.get("id")
                    button_title = reply.get("title")

                messages.append(
                    IncomingWhatsAppMessage(
                        wamid=wamid,
                        wa_id=wa_id,
                        timestamp=msg.get("timestamp"),
                        message_type=msg_type,
                        text=text_body,
                        caption=caption,
                        media_id=media_id,
                        mime_type=mime_type,
                        button_id=button_id,
                        button_title=button_title,
                    )
                )
    return messages


class WhatsAppClient:
    """Cliente HTTP asíncrono para enviar mensajes y descargar media en Meta Graph API."""

    def __init__(
        self,
        token: str,
        phone_number_id: str,
        http_client: httpx.AsyncClient | None = None,
        base_url: str = META_GRAPH_BASE_URL,
    ) -> None:
        self._token = token
        self._phone_number_id = phone_number_id
        self._base_url = base_url.rstrip("/")
        self._http_client = http_client

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._token}",
            "Content-Type": "application/json",
        }

    async def _post_message(self, payload: dict[str, Any]) -> dict[str, Any]:
        url = f"{self._base_url}/{self._phone_number_id}/messages"
        if self._http_client is not None:
            response = await self._http_client.post(url, json=payload, headers=self._headers())
            response.raise_for_status()
            return dict(response.json())

        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.post(url, json=payload, headers=self._headers())
            response.raise_for_status()
            return dict(response.json())

    async def send_text(self, to_wa_id: str, body: str) -> dict[str, Any]:
        """Envía un mensaje de texto plano al usuario autorizado."""
        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": to_wa_id,
            "type": "text",
            "text": {"preview_url": False, "body": body},
        }
        return await self._post_message(payload)

    async def send_template(
        self,
        to_wa_id: str,
        template_name: str,
        language_code: str = "es",
        body_parameters: list[str] | None = None,
    ) -> dict[str, Any]:
        """Envía un mensaje de plantilla aprobada por Meta (válido fuera de la ventana de 24h)."""
        template_obj: dict[str, Any] = {
            "name": template_name,
            "language": {"code": language_code},
        }
        if body_parameters:
            template_obj["components"] = [
                {
                    "type": "body",
                    "parameters": [
                        {"type": "text", "text": str(param)} for param in body_parameters
                    ],
                }
            ]
        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": to_wa_id,
            "type": "template",
            "template": template_obj,
        }
        return await self._post_message(payload)

    async def send_interactive_buttons(
        self,
        to_wa_id: str,
        body: str,
        buttons: list[tuple[str, str]],
    ) -> dict[str, Any]:
        """Envía un mensaje interactivo con hasta 3 botones de respuesta rápida."""
        if not 1 <= len(buttons) <= 3:
            raise ValueError("WhatsApp Cloud API admite entre 1 y 3 botones interactivos.")

        action_buttons = [
            {"type": "reply", "reply": {"id": btn_id, "title": btn_title[:20]}}
            for btn_id, btn_title in buttons
        ]
        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": to_wa_id,
            "type": "interactive",
            "interactive": {
                "type": "button",
                "body": {"text": body},
                "action": {"buttons": action_buttons},
            },
        }
        return await self._post_message(payload)

    async def send_draft_confirmation_buttons(
        self,
        to_wa_id: str,
        summary_text: str,
        tx_id: UUID | str,
    ) -> dict[str, Any]:
        """Envía el resumen de un borrador `pending` con Confirmar, Editar y Cancelar."""
        tx_str = str(tx_id)
        return await self.send_interactive_buttons(
            to_wa_id=to_wa_id,
            body=summary_text,
            buttons=[
                (f"confirm_{tx_str}", "Confirmar"),
                (f"edit_{tx_str}", "Editar"),
                (f"cancel_{tx_str}", "Cancelar"),
            ],
        )

    async def download_media(self, media_id: str) -> tuple[bytes, str]:
        """Descarga media autenticada desde Meta (`media_id` -> URL temporal -> bytes)."""
        auth_headers = {"Authorization": f"Bearer {self._token}"}
        meta_url = f"{self._base_url}/{media_id}"

        async def _fetch(client: httpx.AsyncClient) -> tuple[bytes, str]:
            info_resp = await client.get(meta_url, headers=auth_headers)
            info_resp.raise_for_status()
            info_data = info_resp.json()
            download_url = info_data.get("url")
            if not download_url:
                raise RuntimeError(f"Meta no retornó URL temporal para media_id={media_id}.")
            mime_type = str(info_data.get("mime_type") or "application/octet-stream")

            file_resp = await client.get(download_url, headers=auth_headers)
            file_resp.raise_for_status()
            return file_resp.content, mime_type

        if self._http_client is not None:
            return await _fetch(self._http_client)

        async with httpx.AsyncClient(timeout=20.0) as client:
            return await _fetch(client)
