"""Pruebas unitarias para el respaldo diario cifrado con Fernet (Fase 7)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from cryptography.fernet import Fernet

from app.db.debtors import DebtorRepository
from app.db.models import MonedaTipo, TipoTransaccion, TransactionCreate
from app.db.transactions import TransactionRepository
from app.drive.storage import DriveStorage
from scripts.daily_backup import (
    BACKUP_TABLES,
    decrypt_backup_bundle,
    run_daily_backup,
)
from tests.test_db import FakeSupabaseClient
from tests.test_drive import _FakeDriveService


def test_daily_backup_exports_encrypts_decrypts_and_prunes_old_backups() -> None:
    fake_db = FakeSupabaseClient()
    debtors = DebtorRepository(fake_db)
    txs = TransactionRepository(fake_db)

    ana = debtors.create("Ana Lopez", apodos=["Anita"])
    txs.create_draft(
        TransactionCreate(
            wamid="wamid.bk.1",
            deudor_id=ana.id,
            tipo=TipoTransaccion.ENTRADA,
            monto=Decimal("85.50"),
            moneda=MonedaTipo.USD,
            referencia="BK-001",
        )
    )

    drive_service = _FakeDriveService()
    drive_storage = DriveStorage(service=drive_service, root_folder_id="root-bk")
    now = datetime(2026, 12, 2, 7, 0, tzinfo=UTC)  # 03:00 AM VET

    # Pre-cargar un respaldo con 35 días de antigüedad para validar retención de 30 días
    backups_folder = drive_storage.ensure_folder_path(["FinanzasBot", "Backups"])
    drive_service.files_resource.uploaded_files.append(
        {
            "id": "expired-backup-id",
            "name": "backup_20261028.enc",
            "parents": [backups_folder],
            "createdTime": (now - timedelta(days=35)).isoformat(),
        }
    )

    # Capturar los bytes subidos para verificar descifrado íntegro
    uploaded_payloads: list[bytes] = []
    original_create = drive_service.files_resource.create

    def _spy_create(body: dict[str, object], media_body: object = None, **kwargs: object) -> object:
        if media_body is not None and hasattr(media_body, "stream"):
            stream = media_body.stream()
            stream.seek(0)
            uploaded_payloads.append(stream.read())
            stream.seek(0)
        return original_create(body=body, media_body=media_body, **kwargs)

    drive_service.files_resource.create = _spy_create  # type: ignore[method-assign]

    fernet_key = Fernet.generate_key().decode("utf-8")
    result, deleted_ids = run_daily_backup(
        supabase_client=fake_db,
        drive_storage=drive_storage,
        encryption_key=fernet_key,
        retention_days=30,
        now=now,
        app_version="1.0.0",
    )

    assert result.file_name == "backup_20261202.enc"
    assert deleted_ids == ["expired-backup-id"]
    assert len(uploaded_payloads) == 1

    # Verificar que el contenido en Drive está realmente cifrado y descifra al bundle completo
    encrypted_bytes = uploaded_payloads[0]
    assert b"Ana Lopez" not in encrypted_bytes

    restored = decrypt_backup_bundle(encrypted_bytes, fernet_key)
    assert restored["schema_version"] == "1.0.0"
    assert set(restored["tables"].keys()) == set(BACKUP_TABLES)
    assert restored["tables"]["deudores"][0]["alias_principal"] == "Ana Lopez"
    assert restored["tables"]["transacciones"][0]["monto"] == "85.50"
    assert len(restored["tables"]["auditoria"]) == 1
