"""Pruebas unitarias para el almacenamiento privado en Google Drive (Fase 2)."""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from app.drive.storage import (
    FOLDER_MIME_TYPE,
    DriveStorage,
    build_evidence_filename,
    compute_sha256,
    slugify_alias,
)


class _Exec:
    def __init__(self, result: Any) -> None:
        self._result = result

    def execute(self) -> Any:
        return self._result


class _FakeFilesResource:
    def __init__(self) -> None:
        self.folders: list[dict[str, Any]] = []
        self.uploaded_files: list[dict[str, Any]] = []
        self.deleted_file_ids: list[str] = []
        self._seq = 0

    def list(self, q: str = "", **_kwargs: Any) -> _Exec:
        if FOLDER_MIME_TYPE in q:
            name_match = re.search(r"name = '([^']+)'", q)
            parent_match = re.search(r"'([^']+)' in parents", q)
            name = name_match.group(1) if name_match else ""
            parent = parent_match.group(1) if parent_match else ""
            matched = [
                f for f in self.folders if f["name"] == name and parent in f["parents"]
            ]
            return _Exec({"files": matched[:1]})

        parent_match = re.search(r"'([^']+)' in parents", q)
        parent = parent_match.group(1) if parent_match else ""
        matched_files = [
            f
            for f in self.uploaded_files
            if parent in f["parents"] and f["id"] not in self.deleted_file_ids
        ]
        return _Exec({"files": matched_files})

    def create(self, body: dict[str, Any], media_body: Any = None, **_kwargs: Any) -> _Exec:
        self._seq += 1
        file_id = f"gdrive-id-{self._seq}"
        if body.get("mimeType") == FOLDER_MIME_TYPE:
            folder = {
                "id": file_id,
                "name": body["name"],
                "parents": list(body.get("parents", [])),
            }
            self.folders.append(folder)
            return _Exec({"id": file_id, "name": folder["name"]})

        record = {
            "id": file_id,
            "name": body["name"],
            "parents": list(body.get("parents", [])),
            "appProperties": dict(body.get("appProperties", {})),
            "webViewLink": f"https://drive.google.com/file/d/{file_id}/view",
            "createdTime": datetime.now(UTC).isoformat(),
            "mimetype": media_body.mimetype() if media_body else "application/octet-stream",
        }
        self.uploaded_files.append(record)
        return _Exec(record)

    def delete(self, fileId: str) -> _Exec:  # noqa: N803
        self.deleted_file_ids.append(fileId)
        return _Exec({})


class _FakeDriveService:
    def __init__(self) -> None:
        self.files_resource = _FakeFilesResource()
        self.permissions_called = False

    def files(self) -> _FakeFilesResource:
        return self.files_resource

    def permissions(self) -> Any:
        self.permissions_called = True
        raise AssertionError("No se deben crear permisos públicos en Google Drive.")


def test_slugify_and_evidence_filename_format() -> None:
    tx_id = UUID("12345678-1234-5678-1234-567812345678")
    dt = datetime(2026, 12, 2, 15, 30, tzinfo=UTC)
    assert slugify_alias("José María (El Flaco)") == "jose_maria_el_flaco"
    filename = build_evidence_filename(
        fecha=dt,
        alias="José María",
        tipo="abono_recibido",
        tx_id=tx_id,
        mime_type="image/jpeg",
    )
    assert filename == "20261202_jose_maria_abono_recibido_12345678.jpg"


def test_idempotent_folder_creation_and_private_upload_with_sha256() -> None:
    service = _FakeDriveService()
    storage = DriveStorage(service=service, root_folder_id="root-123")

    sample_bytes = b"\xff\xd8\xff\xe0fake-jpeg-capture-bytes"
    expected_hash = hashlib.sha256(sample_bytes).hexdigest()
    assert compute_sha256(sample_bytes) == expected_hash

    tx_dt = datetime(2026, 12, 2, 18, 0, tzinfo=UTC)
    res1 = storage.upload_evidence(
        content=sample_bytes,
        mime_type="image/jpeg",
        alias="Carlos Ruiz",
        tipo="abono_recibido",
        tx_id="abcdef12-0000-0000-0000-000000000000",
        fecha=tx_dt,
    )
    assert res1.sha256_hash == expected_hash
    assert res1.file_name == "20261202_carlos_ruiz_abono_recibido_abcdef12.jpg"
    assert res1.drive_web_view_link.startswith("https://drive.google.com/file/d/")
    assert service.permissions_called is False
    # Debe haber creado exactamente 4 carpetas: FinanzasBot -> Evidencias -> 2026 -> 12
    assert [f["name"] for f in service.files_resource.folders] == [
        "FinanzasBot",
        "Evidencias",
        "2026",
        "12",
    ]

    # Una nueva instancia sin caché en memoria debe reutilizar las carpetas existentes (idempotente)
    storage2 = DriveStorage(service=service, root_folder_id="root-123")
    res2 = storage2.upload_evidence(
        content=b"second-image",
        mime_type="image/png",
        alias="Ana",
        tipo="entrada",
        tx_id="99887766-0000-0000-0000-000000000000",
        fecha=tx_dt,
    )
    assert res2.folder_id == res1.folder_id
    assert len(service.files_resource.folders) == 4


def test_upload_evidence_rejects_empty_bytes() -> None:
    storage = DriveStorage(service=_FakeDriveService(), root_folder_id="root-123")
    with pytest.raises(ValueError, match="vacío"):
        storage.upload_evidence(
            content=b"",
            mime_type="image/jpeg",
            alias="Luis",
            tipo="salida",
            tx_id="11111111-1111-1111-1111-111111111111",
        )


def test_upload_backup_prunes_files_older_than_retention() -> None:
    service = _FakeDriveService()
    storage = DriveStorage(service=service, root_folder_id="root-123")
    now = datetime(2026, 12, 2, 7, 0, tzinfo=UTC)

    # Pre-crear carpeta Backups y un respaldo antiguo (> 30 días)
    backups_folder_id = storage.ensure_folder_path(["FinanzasBot", "Backups"])
    service.files_resource.uploaded_files.append(
        {
            "id": "old-backup-1",
            "name": "backup_20261015.enc",
            "parents": [backups_folder_id],
            "createdTime": (now - timedelta(days=45)).isoformat(),
        }
    )

    result, deleted_ids = storage.upload_backup(
        content=b"gAAAAABencrypted-payload",
        file_name="backup_20261202.enc",
        retention_days=30,
        now=now,
    )
    assert result.file_name == "backup_20261202.enc"
    assert deleted_ids == ["old-backup-1"]
