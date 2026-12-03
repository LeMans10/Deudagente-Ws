"""Verificación criptográfica HMAC-SHA256 de Meta y lista blanca estricta de wa_id."""

from __future__ import annotations

import hashlib
import hmac

SIGNATURE_PREFIX = "sha256="


def compute_meta_signature(raw_body: bytes, app_secret: str) -> str:
    """Calcula la firma esperada `sha256=<hex>` sobre el cuerpo crudo HTTP."""
    digest = hmac.new(
        key=app_secret.encode("utf-8"),
        msg=raw_body,
        digestmod=hashlib.sha256,
    ).hexdigest()
    return f"{SIGNATURE_PREFIX}{digest}"


def verify_meta_signature(
    raw_body: bytes,
    signature_header: str | None,
    app_secret: str,
) -> bool:
    """Valida el encabezado `X-Hub-Signature-256` en tiempo constante."""
    if not signature_header or not app_secret:
        return False
    cleaned = signature_header.strip()
    if not cleaned.startswith(SIGNATURE_PREFIX):
        return False
    expected = compute_meta_signature(raw_body, app_secret)
    return hmac.compare_digest(cleaned.lower(), expected.lower())


def is_allowed_sender(wa_id: str | None, allowed_wa_id: str) -> bool:
    """Comprueba en tiempo constante si el remitente coincide con `ALLOWED_WA_ID`."""
    if not wa_id or not allowed_wa_id:
        return False
    return hmac.compare_digest(wa_id.strip(), allowed_wa_id.strip())
