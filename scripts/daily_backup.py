"""Exportación diaria cifrada (Fernet) de las 5 tablas de Supabase hacia Google Drive."""

from __future__ import annotations

import json
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

from cryptography.fernet import Fernet

from app.config import Settings, get_settings
from app.core.logging import configure_logging, get_logger
from app.db.client import create_supabase_client
from app.drive.storage import DriveStorage, DriveUploadResult, build_drive_service

logger = get_logger(__name__)

CARACAS_TZ = ZoneInfo("America/Caracas")
BACKUP_TABLES: tuple[str, ...] = (
    "deudores",
    "transacciones",
    "evidencias",
    "tasas_cache",
    "auditoria",
    "recordatorios_cobro",
)


def export_supabase_tables(
    supabase_client: Any,
    tables: Sequence[str] = BACKUP_TABLES,
    exported_at: datetime | None = None,
    app_version: str = "1.0.0",
) -> dict[str, Any]:
    """Exporta todas las filas de las 5 tablas de Supabase en un diccionario serializable."""
    timestamp = (exported_at or datetime.now(UTC)).astimezone(UTC)
    tables_data: dict[str, list[dict[str, Any]]] = {}
    for table_name in tables:
        response = supabase_client.table(table_name).select("*").execute()
        tables_data[table_name] = list(response.data or [])

    return {
        "schema_version": app_version,
        "exported_at_utc": timestamp.isoformat(),
        "tables": tables_data,
    }


def encrypt_backup_bundle(bundle: dict[str, Any], encryption_key: str) -> bytes:
    """Serializa el respaldo a JSON UTF-8 y lo cifra simétricamente con Fernet."""
    raw_json = json.dumps(bundle, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    fernet = Fernet(encryption_key.encode("utf-8"))
    return fernet.encrypt(raw_json)


def decrypt_backup_bundle(encrypted_bytes: bytes, encryption_key: str) -> dict[str, Any]:
    """Descifra y valida un paquete `.enc` generado por `daily_backup.py`."""
    fernet = Fernet(encryption_key.encode("utf-8"))
    decrypted = fernet.decrypt(encrypted_bytes)
    return dict(json.loads(decrypted.decode("utf-8")))


def build_backup_filename(now: datetime | None = None) -> str:
    """Construye el nombre estándar `backup_YYYYMMDD.enc` usando hora local Venezuela."""
    local_dt = (now or datetime.now(UTC)).astimezone(CARACAS_TZ)
    return f"backup_{local_dt.strftime('%Y%m%d')}.enc"


def run_daily_backup(
    supabase_client: Any,
    drive_storage: DriveStorage,
    encryption_key: str,
    retention_days: int = 30,
    now: datetime | None = None,
    app_version: str = "1.0.0",
) -> tuple[DriveUploadResult, list[str]]:
    """Ejecuta el pipeline completo: exportar -> cifrar Fernet -> subir a Drive -> purgar >30d."""
    effective_now = now or datetime.now(UTC)
    bundle = export_supabase_tables(
        supabase_client=supabase_client,
        exported_at=effective_now,
        app_version=app_version,
    )
    encrypted = encrypt_backup_bundle(bundle, encryption_key=encryption_key)
    file_name = build_backup_filename(effective_now)
    upload_result, deleted_ids = drive_storage.upload_backup(
        content=encrypted,
        file_name=file_name,
        retention_days=retention_days,
        now=effective_now,
    )
    logger.info(
        "Respaldo diario cifrado completado",
        extra={
            "file_name": upload_result.file_name,
            "sha256_prefix": upload_result.sha256_hash[:12],
            "pruned_count": len(deleted_ids),
        },
    )
    return upload_result, deleted_ids


def main() -> int:
    """Punto de entrada CLI para GitHub Actions o ejecución manual local."""
    settings: Settings = get_settings()
    configure_logging(settings.LOG_LEVEL)

    supabase_client = create_supabase_client(settings)
    drive_service = build_drive_service(settings)
    drive_storage = DriveStorage(
        service=drive_service,
        root_folder_id=settings.GDRIVE_ROOT_FOLDER_ID,
    )

    try:
        result, deleted_ids = run_daily_backup(
            supabase_client=supabase_client,
            drive_storage=drive_storage,
            encryption_key=settings.BACKUP_ENCRYPTION_KEY.get_secret_value(),
            retention_days=30,
            app_version=settings.APP_VERSION,
        )
    except Exception as exc:
        logger.error("Fallo ejecutando respaldo diario cifrado", extra={"error": str(exc)})
        return 1

    print(
        f"Respaldo subido: {result.file_name} (id={result.drive_file_id}, "
        f"antiguos eliminados={len(deleted_ids)})"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
