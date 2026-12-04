# Changelog

Todos los cambios notables de **DeudAgente** se documentan en este archivo.

El formato está basado en [Keep a Changelog](https://keepachangelog.com/es-ES/1.1.0/),
y este proyecto adhiere a [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [1.1.0] - 2026-12-03

### Added
- Migración SQL `migrations/002_fx_and_reminders.sql` añadiendo `compra_divisa`/`venta_divisa` al enum `tipo_transaccion`, vista `v_balance_divisas`, tabla `recordatorios_cobro` con RLS estricto y contra-asientos FX en `fn_anular_transaccion`.
- Balance de compra y venta de divisas (`USD` y `USDT` contra `VES`) en `Decimal` (`TransactionRepository.get_fx_balance`) con saldo neto, tasas promedio ponderadas, spread y ganancia realizada en VES.
- Respaldo automático en Google Sheets (`app/drive/sheets.py` — `FxSheetsLedger`) reutilizando el mismo OAuth2 `drive.file`, con pestañas `Movimientos` y `Resumen` dentro de `FinanzasBot/Balance_Divisas_USD_USDT`.
- Gestión de recordatorios de cobro (`app/db/reminders.py`, intenciones `crear_recordatorio`, `listar_recordatorios`, `cancelar_recordatorio` y `consultar_balance_divisas`) con recurrencia única, diaria, semanal o mensual.
- Soporte de mensajes de plantilla Meta (`WhatsAppClient.send_template`) para envíos fuera de la ventana de 24h, despachador programado `scripts/send_reminders.py` y workflow cron por hora `.github/workflows/reminders.yml`.
- Inclusión de `recordatorios_cobro` en el respaldo diario cifrado (`scripts/daily_backup.py`).
- Suite completa de pruebas en `tests/test_fx_and_reminders.py`.

## [1.0.0] - 2026-12-02

### Added
- Script local OAuth2 `scripts/auth_gdrive.py` restringido al scope `https://www.googleapis.com/auth/drive.file` para generar `GDRIVE_REFRESH_TOKEN`.
- Almacenamiento privado en Google Drive (`app/drive/storage.py`) con creación idempotente de `FinanzasBot/Evidencias/YYYY/MM/`, cálculo de hash SHA-256, subida sin permisos públicos y soporte para respaldos con retención de 30 días.
- Capa de seguridad criptográfica (`app/security/webhook_auth.py` con HMAC-SHA256 y lista blanca `ALLOWED_WA_ID`; `app/security/pin_guard.py` con Argon2id y PBKDF2-HMAC-SHA256).
- Cliente asíncrono de WhatsApp Cloud API (`app/whatsapp/client.py`) con texto, botones interactivos (`confirm_`/`edit_`/`cancel_`) y descarga autenticada de media.
- Rutas `GET /webhook`, `POST /webhook` con `BackgroundTasks` y `GET /api/v1/health` bajo JSON:API + OpenAPI 3.1 (`app/main.py`), desactivando `/docs` y `/redoc` en `production`.
- Script `scripts/export_openapi.py` y especificación exportada `docs/openapi.json` (versión `1.0.0`).
- Motor de tasas de cambio (`app/rates/bcv.py`, `app/rates/binance_p2p.py`, `app/rates/service.py`) con consulta BCV oficial, promedio USDT/VES P2P de comerciantes verificados en `Decimal`, caché diario automático con fallback ante errores/timeouts y preservación independiente de `tasa_personalizada`.
- Esquemas Pydantic v2 y JSON Schema estricto para Structured Outputs (`app/ai/schemas.py`) y extractor multimodal NLP + OCR (`app/ai/extractor.py`) sobre `google-genai` (`gemini-4-hydrogen`, sustituyendo al legado `gemini-2.5-flash`).
- Máquina de estados conversacional completa (`app/handlers/message_flow.py`) con idempotencia por `wamid`, flujo `pending` -> Confirmar/Editar/Cancelar, PIN para montos altos y anulaciones inmutables, subida diferida de captures y consultas de saldo/deudores/evidencias.
- Despliegue nativo gratuito en Render sin Docker (`render.yaml`), CI en GitHub Actions (`.github/workflows/ci.yml`), respaldo diario cifrado con Fernet hacia Google Drive (`scripts/daily_backup.py` y `.github/workflows/backup.yml`) y documentación operativa en `README.md`.
- Suites completas de pruebas automatizadas (`test_core`, `test_db`, `test_drive`, `test_security`, `test_rates`, `test_extractor`, `test_message_flow`, `test_backup`).

## [0.1.0] - 2026-12-02

### Added
- Estructura inicial del repositorio con soporte nativo para Python en Windows (sin Docker).
- Configuración centralizada en `pyproject.toml` (SemVer `0.1.0`, Ruff, Mypy en modo estricto y Pytest).
- Validación 12-Factor de variables de entorno con `pydantic-settings` en `app/config.py`.
- Logging estructurado en JSON con `correlation_id` y redacción automática de secretos en `app/core/logging.py`.
- Envoltorios estándar JSON:API (`data`, `meta`, `errors`) en `app/core/responses.py`.
- Migración SQL inicial `migrations/001_initial_schema.sql` con extensiones `pgcrypto`/`pg_trgm`, enums, 5 tablas con RLS estricto, vista `v_saldos_deudores`, funciones RPC atómicas y triggers de contabilidad inmutable.
- Cliente Supabase (`service_role`) y repositorios `DebtorRepository` y `TransactionRepository` con precisión financiera `Decimal`.
