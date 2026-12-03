"""Inicialización singleton del cliente Supabase con `service_role`."""

from __future__ import annotations

from functools import lru_cache

from supabase import Client, create_client

from app.config import Settings, get_settings


def create_supabase_client(settings: Settings) -> Client:
    """Crea una instancia del cliente Supabase usando la clave `service_role`."""
    return create_client(
        settings.SUPABASE_URL,
        settings.SUPABASE_SERVICE_ROLE_KEY.get_secret_value(),
    )


@lru_cache(maxsize=1)
def get_supabase_client() -> Client:
    """Retorna el cliente Supabase singleton configurado desde el entorno."""
    return create_supabase_client(get_settings())
