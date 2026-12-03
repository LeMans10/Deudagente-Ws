"""Envoltorios estándar JSON:API (data, meta, errors) para endpoints propios."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.core.logging import get_correlation_id


class JsonApiMeta(BaseModel):
    """Metadatos estándar incluidos en respuestas JSON:API."""

    model_config = ConfigDict(extra="allow")

    timestamp: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    correlation_id: str | None = Field(default_factory=get_correlation_id)


class JsonApiResource[T](BaseModel):
    """Objeto de recurso JSON:API (`type`, `id`, `attributes`)."""

    type: str = Field(..., description="Tipo de recurso JSON:API.")
    id: str = Field(..., description="Identificador único del recurso.")
    attributes: T = Field(..., description="Atributos tipados del recurso.")


class JsonApiDocument[T](BaseModel):
    """Documento de respuesta exitosa bajo formato JSON:API."""

    data: JsonApiResource[T]
    meta: JsonApiMeta = Field(default_factory=JsonApiMeta)


class JsonApiError(BaseModel):
    """Objeto de error estándar compatible con JSON:API / RFC 9457."""

    status: str = Field(..., description="Código HTTP en formato cadena.")
    code: str = Field(..., description="Código simbólico de error interno.")
    title: str = Field(..., description="Resumen legible del error.")
    detail: str | None = Field(default=None, description="Detalle específico del error.")


class JsonApiErrorDocument(BaseModel):
    """Documento de respuesta de error bajo formato JSON:API."""

    errors: list[JsonApiError]
    meta: JsonApiMeta = Field(default_factory=JsonApiMeta)


def jsonapi_success[T](
    resource_type: str,
    resource_id: str,
    attributes: T,
    extra_meta: dict[str, Any] | None = None,
) -> JsonApiDocument[T]:
    """Construye un documento JSON:API de éxito."""
    meta = JsonApiMeta(**(extra_meta or {}))
    return JsonApiDocument(
        data=JsonApiResource(
            type=resource_type,
            id=resource_id,
            attributes=attributes,
        ),
        meta=meta,
    )


def jsonapi_error(
    status: int,
    code: str,
    title: str,
    detail: str | None = None,
    extra_meta: dict[str, Any] | None = None,
) -> JsonApiErrorDocument:
    """Construye un documento JSON:API de error."""
    meta = JsonApiMeta(**(extra_meta or {}))
    return JsonApiErrorDocument(
        errors=[
            JsonApiError(
                status=str(status),
                code=code,
                title=title,
                detail=detail,
            )
        ],
        meta=meta,
    )
