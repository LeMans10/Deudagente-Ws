# Changelog

Todos los cambios notables de **DeudAgente** se documentan en este archivo.

El formato está basado en [Keep a Changelog](https://keepachangelog.com/es-ES/1.1.0/),
y este proyecto adhiere a [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- Script local OAuth2 `scripts/auth_gdrive.py` restringido al scope `https://www.googleapis.com/auth/drive.file` para generar `GDRIVE_REFRESH_TOKEN`.
- Almacenamiento privado en Google Drive (`app/drive/storage.py`) con creación idempotente de `FinanzasBot/Evidencias/YYYY/MM/`, cálculo de hash SHA-256, subida sin permisos públicos y soporte para respaldos con retención de 30 días.
- Pruebas unitarias de Google Drive con mocks en `tests/test_drive.py`.
- Capa de seguridad criptográfica (`app/security/webhook_auth.py` con HMAC-SHA256 y lista blanca `ALLOWED_WA_ID`; `app/security/pin_guard.py` con Argon2id y PBKDF2-HMAC-SHA256).
- Cliente asíncrono de WhatsApp Cloud API (`app/whatsapp/client.py`) con texto, botones interactivos (`confirm_`/`edit_`/`cancel_`) y descarga autenticada de media.
- Rutas `GET /webhook`, `POST /webhook` con `BackgroundTasks` y `GET /api/v1/health` bajo JSON:API + OpenAPI 3.1 (`app/main.py`), desactivando `/docs` y `/redoc` en `production`.
- Script `scripts/export_openapi.py` y especificación exportada `docs/openapi.json`.
- Suite de pruebas de seguridad y contrato HTTP en `tests/test_security.py`.
- Motor de tasas de cambio (`app/rates/bcv.py`, `app/rates/binance_p2p.py`, `app/rates/service.py`) con consulta BCV oficial, promedio USDT/VES P2P de comerciantes verificados en `Decimal`, caché diario automático con fallback ante errores/timeouts y preservación independiente de `tasa_personalizada`.
- Suite de pruebas del motor de tasas en `tests/test_rates.py`.
- Esquemas Pydantic v2 y JSON Schema estricto para Structured Outputs (`app/ai/schemas.py`).
- Extractor multimodal NLP + OCR (`app/ai/extractor.py`) sobre `google-genai` Interactions API usando `gemini-4-hydrogen` (sustituyendo al legado `gemini-2.5-flash`), inyección de los top 20 deudores frecuentes, `store=False`, soporte de imágenes/notas de voz y extracción de `tasa_personalizada`.
- Suite de pruebas del extractor IA en `tests/test_extractor.py`.
- Máquina de estados conversacional completa (`app/handlers/message_flow.py`) con idempotencia por `wamid`, flujo de borradores `pending` -> **Confirmar** / **Editar** / **Cancelar**, verificación de PIN para montos altos y anulaciones inmutables, subida diferida de captures a Google Drive y consultas de saldo/deudores/evidencias.
- Integración automática del flujo completo en el lifespan de `app/main.py`.
- Pruebas de punta a punta de la máquina de estados en `tests/test_message_flow.py`.

## [0.1.0] - 2026-12-02

### Added
- Estructura inicial del repositorio con soporte nativo para Python en Windows (sin Docker).
- Configuración centralizada en `pyproject.toml` (SemVer `0.1.0`, Ruff, Mypy en modo estricto y Pytest).
- Validación 12-Factor de variables de entorno con `pydantic-settings` en `app/config.py`.
- Logging estructurado en JSON con `correlation_id` y redacción automática de secretos en `app/core/logging.py`.
- Envoltorios estándar JSON:API (`data`, `meta`, `errors`) en `app/core/responses.py`.
- Migración SQL inicial `migrations/001_initial_schema.sql` con extensiones `pgcrypto`/`pg_trgm`, enums, 5 tablas con RLS estricto, vista `v_saldos_deudores`, funciones RPC atómicas y triggers de contabilidad inmutable.
- Cliente Supabase (`service_role`) y repositorios `DebtorRepository` y `TransactionRepository` con precisión financiera `Decimal`.
