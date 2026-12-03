"""Exporta la especificación OpenAPI 3.1 de FastAPI hacia `docs/openapi.json`."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

from pydantic import SecretStr

from app.config import Settings
from app.main import create_app

ROOT_DIR = Path(__file__).resolve().parent.parent


def _read_project_version() -> str:
    pyproject = ROOT_DIR / "pyproject.toml"
    data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    return str(data["project"]["version"])


def build_export_settings() -> Settings:
    """Crea un objeto `Settings` sin secretos reales solo para introspección OpenAPI."""
    version = _read_project_version()
    return Settings.model_construct(
        APP_ENV="development",
        APP_VERSION=version,
        LOG_LEVEL="WARNING",
        TIMEZONE="America/Caracas",
        WHATSAPP_TOKEN=SecretStr("export-placeholder"),
        WHATSAPP_PHONE_NUMBER_ID="0000000000",
        WHATSAPP_VERIFY_TOKEN=SecretStr("export-placeholder"),
        WHATSAPP_APP_SECRET=SecretStr("export-placeholder"),
        ALLOWED_WA_ID="584121234567",
        GEMINI_API_KEY=SecretStr("export-placeholder"),
        GEMINI_MODEL="gemini-4-hydrogen",
        SUPABASE_URL="https://placeholder.supabase.co",
        SUPABASE_SERVICE_ROLE_KEY=SecretStr("export-placeholder"),
        GDRIVE_CLIENT_ID="placeholder-client-id",
        GDRIVE_CLIENT_SECRET=SecretStr("export-placeholder"),
        GDRIVE_REFRESH_TOKEN=SecretStr("export-placeholder"),
        GDRIVE_ROOT_FOLDER_ID="placeholder-folder-id",
        SECURITY_PIN_HASH=SecretStr("placeholder-hash"),
        BACKUP_ENCRYPTION_KEY=SecretStr("placeholder-key"),
    )


def export_openapi(output_path: Path | None = None) -> Path:
    """Genera y guarda el esquema OpenAPI 3.1 formateado en JSON."""
    target = output_path or (ROOT_DIR / "docs" / "openapi.json")
    target.parent.mkdir(parents=True, exist_ok=True)
    app = create_app(settings=build_export_settings())
    schema = app.openapi()
    target.write_text(
        json.dumps(schema, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return target


def main() -> int:
    output = export_openapi()
    print(f"OpenAPI 3.1 exportado en: {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
