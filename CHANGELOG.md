# Changelog

Todos los cambios notables de **DeudAgente** se documentan en este archivo.

El formato está basado en [Keep a Changelog](https://keepachangelog.com/es-ES/1.1.0/),
y este proyecto adhiere a [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- Script local OAuth2 `scripts/auth_gdrive.py` restringido al scope `https://www.googleapis.com/auth/drive.file` para generar `GDRIVE_REFRESH_TOKEN`.
- Almacenamiento privado en Google Drive (`app/drive/storage.py`) con creación idempotente de `FinanzasBot/Evidencias/YYYY/MM/`, cálculo de hash SHA-256, subida sin permisos públicos y soporte para respaldos con retención de 30 días.
- Pruebas unitarias de Google Drive con mocks en `tests/test_drive.py`.

## [0.1.0] - 2026-12-02

### Added
- Estructura inicial del repositorio con soporte nativo para Python en Windows (sin Docker).
- Configuración centralizada en `pyproject.toml` (SemVer `0.1.0`, Ruff, Mypy en modo estricto y Pytest).
- Validación 12-Factor de variables de entorno con `pydantic-settings` en `app/config.py`.
- Logging estructurado en JSON con `correlation_id` y redacción automática de secretos en `app/core/logging.py`.
- Envoltorios estándar JSON:API (`data`, `meta`, `errors`) en `app/core/responses.py`.
- Migración SQL inicial `migrations/001_initial_schema.sql` con extensiones `pgcrypto`/`pg_trgm`, enums, 5 tablas con RLS estricto, vista `v_saldos_deudores`, funciones RPC atómicas y triggers de contabilidad inmutable.
- Cliente Supabase (`service_role`) y repositorios `DebtorRepository` y `TransactionRepository` con precisión financiera `Decimal`.
