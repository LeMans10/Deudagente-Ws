"""Gestión de carpetas YYYY/MM, subida privada sin permisos públicos y SHA-256 en Google Drive."""

from __future__ import annotations

import hashlib
import io
import mimetypes
import re
import unicodedata
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseUpload
from pydantic import BaseModel, Field

from app.config import Settings
from app.core.logging import get_logger

logger = get_logger(__name__)

DRIVE_SCOPE = "https://www.googleapis.com/auth/drive.file"
GOOGLE_TOKEN_URI = "https://oauth2.googleapis.com/token"
FOLDER_MIME_TYPE = "application/vnd.google-apps.folder"
CARACAS_TZ = ZoneInfo("America/Caracas")

_MIME_EXTENSIONS: dict[str, str] = {
    "image/jpeg": "jpg",
    "image/jpg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
    "application/pdf": "pdf",
    "audio/ogg": "ogg",
    "audio/mpeg": "mp3",
}


class DriveUploadResult(BaseModel):
    """Resultado estructurado de una subida privada a Google Drive."""

    drive_file_id: str = Field(..., min_length=1)
    drive_web_view_link: str = Field(..., min_length=1)
    file_name: str = Field(..., min_length=1)
    mime_type: str = Field(..., min_length=1)
    sha256_hash: str = Field(..., min_length=64, max_length=64)
    folder_id: str = Field(..., min_length=1)


def compute_sha256(content: bytes) -> str:
    """Calcula el hash criptográfico SHA-256 hexadecimal de los bytes recibidos."""
    return hashlib.sha256(content).hexdigest()


def slugify_alias(alias: str) -> str:
    """Normaliza un alias a un slug seguro para nombres de archivo."""
    normalized = unicodedata.normalize("NFKD", alias.strip())
    ascii_only = normalized.encode("ascii", "ignore").decode("ascii").lower()
    slug = re.sub(r"[^a-z0-9]+", "_", ascii_only).strip("_")
    return slug[:32] or "sin_alias"


def extension_for_mime(mime_type: str) -> str:
    """Resuelve la extensión de archivo apropiada para un MIME type."""
    cleaned = mime_type.split(";", maxsplit=1)[0].strip().lower()
    if cleaned in _MIME_EXTENSIONS:
        return _MIME_EXTENSIONS[cleaned]
    guessed = mimetypes.guess_extension(cleaned)
    if guessed:
        return guessed.lstrip(".")
    return "bin"


def build_evidence_filename(
    fecha: datetime,
    alias: str,
    tipo: str,
    tx_id: UUID | str,
    mime_type: str,
) -> str:
    """Construye el nombre estándar `{YYYYMMDD}_{alias_slug}_{tipo}_{tx_id_corto}.{ext}`."""
    local_dt = fecha.astimezone(CARACAS_TZ)
    date_part = local_dt.strftime("%Y%m%d")
    alias_slug = slugify_alias(alias)
    tipo_slug = slugify_alias(tipo)
    short_id = str(tx_id).replace("-", "")[:8].lower()
    ext = extension_for_mime(mime_type)
    return f"{date_part}_{alias_slug}_{tipo_slug}_{short_id}.{ext}"


def build_drive_service(settings: Settings) -> Any:
    """Construye el cliente de Google Drive API v3 usando OAuth2 Refresh Token (`drive.file`)."""
    credentials = Credentials(  # type: ignore[no-untyped-call]
        token=None,
        refresh_token=settings.GDRIVE_REFRESH_TOKEN.get_secret_value(),
        token_uri=GOOGLE_TOKEN_URI,
        client_id=settings.GDRIVE_CLIENT_ID,
        client_secret=settings.GDRIVE_CLIENT_SECRET.get_secret_value(),
        scopes=[DRIVE_SCOPE],
    )
    return build("drive", "v3", credentials=credentials, cache_discovery=False)


class DriveStorage:
    """Gestiona carpetas `YYYY/MM` y archivos privados en Google Drive sin permisos públicos."""

    def __init__(
        self,
        service: Any,
        root_folder_id: str,
        app_folder_name: str = "FinanzasBot",
    ) -> None:
        self._service = service
        self._root_folder_id = root_folder_id
        self._app_folder_name = app_folder_name
        self._folder_cache: dict[tuple[str, str], str] = {}

    @property
    def drive_service(self) -> Any:
        """Retorna el cliente subyacente de Google Drive API v3."""
        return self._service

    @property
    def app_folder_name(self) -> str:
        """Retorna el nombre de la carpeta raíz lógica de la aplicación."""
        return self._app_folder_name

    def ensure_folder(self, name: str, parent_id: str) -> str:
        """Busca o crea de forma idempotente una subcarpeta dentro de `parent_id`."""
        cache_key = (parent_id, name)
        if cache_key in self._folder_cache:
            return self._folder_cache[cache_key]

        escaped_name = name.replace("\\", "\\\\").replace("'", "\\'")
        query = (
            f"name = '{escaped_name}' "
            f"and mimeType = '{FOLDER_MIME_TYPE}' "
            f"and '{parent_id}' in parents "
            "and trashed = false"
        )
        list_resp = (
            self._service.files()
            .list(
                q=query,
                spaces="drive",
                fields="files(id, name)",
                pageSize=1,
            )
            .execute()
        )
        files = list_resp.get("files", [])
        if files:
            folder_id = str(files[0]["id"])
            self._folder_cache[cache_key] = folder_id
            return folder_id

        metadata = {
            "name": name,
            "mimeType": FOLDER_MIME_TYPE,
            "parents": [parent_id],
        }
        created = self._service.files().create(body=metadata, fields="id").execute()
        folder_id = str(created["id"])
        self._folder_cache[cache_key] = folder_id
        logger.info("Carpeta creada en Google Drive", extra={"folder_name": name})
        return folder_id

    def ensure_folder_path(
        self,
        segments: Sequence[str],
        start_parent_id: str | None = None,
    ) -> str:
        """Asegura de forma idempotente una jerarquía de carpetas consecutivas."""
        current_parent = start_parent_id or self._root_folder_id
        for segment in segments:
            current_parent = self.ensure_folder(segment, current_parent)
        return current_parent

    def upload_evidence(
        self,
        content: bytes,
        mime_type: str,
        alias: str,
        tipo: str,
        tx_id: UUID | str,
        fecha: datetime | None = None,
    ) -> DriveUploadResult:
        """Sube un capture privado a `FinanzasBot/Evidencias/{YYYY}/{MM}/` y calcula su SHA-256."""
        if not content:
            raise ValueError("El archivo de evidencia está vacío.")

        effective_dt = (fecha or datetime.now(UTC)).astimezone(CARACAS_TZ)
        year_folder = effective_dt.strftime("%Y")
        month_folder = effective_dt.strftime("%m")

        target_folder_id = self.ensure_folder_path(
            [self._app_folder_name, "Evidencias", year_folder, month_folder]
        )
        file_name = build_evidence_filename(
            fecha=effective_dt,
            alias=alias,
            tipo=tipo,
            tx_id=tx_id,
            mime_type=mime_type,
        )
        sha256_hex = compute_sha256(content)

        media = MediaIoBaseUpload(
            io.BytesIO(content),
            mimetype=mime_type,
            resumable=False,
        )
        body = {
            "name": file_name,
            "parents": [target_folder_id],
            "appProperties": {
                "tx_id": str(tx_id),
                "sha256": sha256_hex,
            },
        }
        # Nunca se llama a permissions().create(): el archivo permanece estrictamente privado.
        created = (
            self._service.files()
            .create(
                body=body,
                media_body=media,
                fields="id, name, webViewLink",
            )
            .execute()
        )
        file_id = str(created["id"])
        web_view_link = str(
            created.get("webViewLink") or f"https://drive.google.com/file/d/{file_id}/view"
        )
        logger.info(
            "Evidencia subida a Google Drive",
            extra={"file_name": file_name, "sha256_prefix": sha256_hex[:12]},
        )
        return DriveUploadResult(
            drive_file_id=file_id,
            drive_web_view_link=web_view_link,
            file_name=str(created.get("name") or file_name),
            mime_type=mime_type,
            sha256_hash=sha256_hex,
            folder_id=target_folder_id,
        )

    def upload_backup(
        self,
        content: bytes,
        file_name: str,
        retention_days: int = 30,
        now: datetime | None = None,
    ) -> tuple[DriveUploadResult, list[str]]:
        """Sube un respaldo cifrado a `FinanzasBot/Backups/` y purga copias vencidas."""
        if not content:
            raise ValueError("El paquete de respaldo está vacío.")

        backups_folder_id = self.ensure_folder_path([self._app_folder_name, "Backups"])
        sha256_hex = compute_sha256(content)

        media = MediaIoBaseUpload(
            io.BytesIO(content),
            mimetype="application/octet-stream",
            resumable=False,
        )
        body = {
            "name": file_name,
            "parents": [backups_folder_id],
            "appProperties": {"sha256": sha256_hex, "kind": "encrypted_backup"},
        }
        created = (
            self._service.files()
            .create(
                body=body,
                media_body=media,
                fields="id, name, webViewLink",
            )
            .execute()
        )
        file_id = str(created["id"])
        web_view_link = str(
            created.get("webViewLink") or f"https://drive.google.com/file/d/{file_id}/view"
        )
        result = DriveUploadResult(
            drive_file_id=file_id,
            drive_web_view_link=web_view_link,
            file_name=str(created.get("name") or file_name),
            mime_type="application/octet-stream",
            sha256_hash=sha256_hex,
            folder_id=backups_folder_id,
        )

        deleted_ids = self._prune_old_backups(
            backups_folder_id=backups_folder_id,
            retention_days=retention_days,
            now=now or datetime.now(UTC),
        )
        return result, deleted_ids

    def _prune_old_backups(
        self,
        backups_folder_id: str,
        retention_days: int,
        now: datetime,
    ) -> list[str]:
        cutoff = now - timedelta(days=retention_days)
        query = (
            f"'{backups_folder_id}' in parents "
            "and name contains 'backup_' "
            "and trashed = false"
        )
        resp = (
            self._service.files()
            .list(
                q=query,
                spaces="drive",
                fields="files(id, name, createdTime)",
                orderBy="createdTime desc",
                pageSize=100,
            )
            .execute()
        )
        deleted_ids: list[str] = []
        for entry in resp.get("files", []):
            created_raw = entry.get("createdTime")
            if not created_raw:
                continue
            created_dt = datetime.fromisoformat(str(created_raw).replace("Z", "+00:00"))
            if created_dt < cutoff:
                self._service.files().delete(fileId=entry["id"]).execute()
                deleted_ids.append(str(entry["id"]))
        return deleted_ids
