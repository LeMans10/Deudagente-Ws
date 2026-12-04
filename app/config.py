"""Validación 12-Factor de configuración y variables de entorno."""

from __future__ import annotations

from decimal import Decimal
from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Configuración tipada de la aplicación cargada desde el entorno o `.env`."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )

    # Entorno de aplicación
    APP_ENV: Literal["development", "staging", "production", "test"] = "development"
    APP_VERSION: str = "1.1.0"
    LOG_LEVEL: str = "INFO"
    TIMEZONE: str = "America/Caracas"

    # WhatsApp Cloud API
    WHATSAPP_TOKEN: SecretStr = Field(..., description="Token permanente de WhatsApp Cloud API.")
    WHATSAPP_PHONE_NUMBER_ID: str = Field(..., min_length=1)
    WHATSAPP_VERIFY_TOKEN: SecretStr = Field(..., description="Token de verificación GET /webhook.")
    WHATSAPP_APP_SECRET: SecretStr = Field(..., description="App Secret para HMAC-SHA256.")
    ALLOWED_WA_ID: str = Field(
        ...,
        min_length=7,
        description="Único wa_id autorizado en lista blanca estricta.",
    )
    WHATSAPP_REMINDER_TEMPLATE_NAME: str | None = Field(
        default=None,
        description=(
            "Nombre opcional de plantilla Meta aprobada para recordatorios de cobro "
            "fuera de la ventana de 24h."
        ),
    )
    WHATSAPP_REMINDER_TEMPLATE_LANG: str = Field(
        default="es",
        min_length=2,
        description="Código de idioma de la plantilla Meta (ej. es, es_ES).",
    )

    # Gemini API
    GEMINI_API_KEY: SecretStr = Field(..., description="API Key de Google Gemini.")
    GEMINI_MODEL: str = Field(
        default="gemini-4-hydrogen",
        min_length=1,
        description="Modelo Gemini para extracción estructurada y OCR multimodal.",
    )

    # Supabase (datos estructurados)
    SUPABASE_URL: str = Field(..., min_length=1)
    SUPABASE_SERVICE_ROLE_KEY: SecretStr = Field(
        ...,
        description="Clave service_role de Supabase (nunca exponer al cliente).",
    )

    # Google Drive (OAuth2 personal con scope drive.file)
    GDRIVE_CLIENT_ID: str = Field(..., min_length=1)
    GDRIVE_CLIENT_SECRET: SecretStr = Field(...)
    GDRIVE_REFRESH_TOKEN: SecretStr = Field(...)
    GDRIVE_ROOT_FOLDER_ID: str = Field(..., min_length=1)
    GDRIVE_FX_SPREADSHEET_ID: str | None = Field(
        default=None,
        description=(
            "ID opcional de la hoja Google Sheets para balance de divisas "
            "(si se omite, se busca/crea automáticamente en FinanzasBot/)."
        ),
    )

    # Seguridad y respaldo
    SECURITY_PIN_HASH: SecretStr = Field(
        ...,
        description="Hash seguro (Argon2id o PBKDF2-HMAC-SHA256) del PIN de verificación.",
    )
    HIGH_AMOUNT_THRESHOLD_USD: Decimal = Field(
        default=Decimal("200"),
        ge=Decimal("0"),
        description="Umbral en USD a partir del cual se exige verificación de PIN.",
    )
    BACKUP_ENCRYPTION_KEY: SecretStr = Field(
        ...,
        description="Clave Fernet base64 url-safe para respaldos diarios cifrados.",
    )

    @field_validator("ALLOWED_WA_ID")
    @classmethod
    def _validate_wa_id(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned.isdigit():
            raise ValueError("ALLOWED_WA_ID debe contener únicamente dígitos numéricos.")
        return cleaned

    @field_validator("LOG_LEVEL")
    @classmethod
    def _validate_log_level(cls, value: str) -> str:
        upper = value.strip().upper()
        allowed = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
        if upper not in allowed:
            raise ValueError(f"LOG_LEVEL inválido: {value}. Valores válidos: {sorted(allowed)}")
        return upper

    @field_validator("SUPABASE_URL")
    @classmethod
    def _validate_supabase_url(cls, value: str) -> str:
        cleaned = value.strip().rstrip("/")
        if not cleaned.startswith(("https://", "http://")):
            raise ValueError("SUPABASE_URL debe iniciar con https:// o http://")
        return cleaned

    @property
    def is_production(self) -> bool:
        """Retorna True cuando la aplicación corre en entorno de producción."""
        return self.APP_ENV == "production"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Devuelve la instancia singleton validada de `Settings`."""
    return Settings()  # type: ignore[call-arg]
