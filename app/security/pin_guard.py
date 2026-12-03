"""Verificación segura de PIN de 4–6 dígitos con Argon2id y soporte PBKDF2-HMAC-SHA256."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from decimal import Decimal
from typing import Literal

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

_argon2_hasher = PasswordHasher(
    time_cost=3,
    memory_cost=65536,
    parallelism=4,
    hash_len=32,
    salt_len=16,
)

PBKDF2_PREFIX = "pbkdf2_sha256$"
PBKDF2_DEFAULT_ITERATIONS = 310_000


def validate_pin_format(pin: str) -> bool:
    """Valida que el PIN tenga entre 4 y 6 dígitos numéricos."""
    cleaned = pin.strip()
    return cleaned.isdigit() and 4 <= len(cleaned) <= 6


def hash_pin(
    pin: str,
    algorithm: Literal["argon2", "pbkdf2"] = "argon2",
    iterations: int = PBKDF2_DEFAULT_ITERATIONS,
) -> str:
    """Genera un hash criptográfico seguro para almacenar en `SECURITY_PIN_HASH`."""
    cleaned = pin.strip()
    if not validate_pin_format(cleaned):
        raise ValueError("El PIN debe contener entre 4 y 6 dígitos numéricos.")

    if algorithm == "argon2":
        return _argon2_hasher.hash(cleaned)

    salt = secrets.token_bytes(16)
    derived = hashlib.pbkdf2_hmac("sha256", cleaned.encode("utf-8"), salt, iterations)
    salt_b64 = base64.urlsafe_b64encode(salt).decode("ascii")
    derived_b64 = base64.urlsafe_b64encode(derived).decode("ascii")
    return f"{PBKDF2_PREFIX}{iterations}${salt_b64}${derived_b64}"


def verify_pin(pin: str, stored_hash: str) -> bool:
    """Verifica un PIN contra un hash Argon2id o PBKDF2-HMAC-SHA256 sin filtrar el valor."""
    cleaned = pin.strip()
    if not validate_pin_format(cleaned) or not stored_hash:
        return False

    if stored_hash.startswith("$argon2"):
        try:
            return bool(_argon2_hasher.verify(stored_hash, cleaned))
        except (VerifyMismatchError, VerificationError, InvalidHashError):
            return False

    if stored_hash.startswith(PBKDF2_PREFIX):
        parts = stored_hash.split("$")
        if len(parts) != 4:
            return False
        _, iterations_raw, salt_b64, expected_b64 = parts
        try:
            iterations = int(iterations_raw)
            salt = base64.urlsafe_b64decode(salt_b64.encode("ascii"))
            expected = base64.urlsafe_b64decode(expected_b64.encode("ascii"))
        except (ValueError, TypeError):
            return False
        derived = hashlib.pbkdf2_hmac("sha256", cleaned.encode("utf-8"), salt, iterations)
        return hmac.compare_digest(derived, expected)

    return False


def requires_pin(
    action: str,
    amount_usd_equivalent: Decimal | None,
    threshold_usd: Decimal,
) -> bool:
    """Determina si una operación exige verificación de PIN (anulación o monto alto)."""
    if action == "anular_movimiento":
        return True
    return amount_usd_equivalent is not None and amount_usd_equivalent > threshold_usd
