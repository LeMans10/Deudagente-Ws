# PLAN.md — Agente Financiero Personal por WhatsApp (Supabase + Google Drive)

Especificación técnica y plan de implementación por fases para que **Antigravity** construya, pruebe y despliegue un chatbot privado de WhatsApp para gestión personal de finanzas (deudas, abonos, entradas y salidas), **100% gratuito para una sola persona**, **sin Docker** (nativo en Python para Windows), con **datos estructurados en Supabase** y **captures de evidencia en Google Drive**.

## 1. Requisitos funcionales y de negocio

1. **Registro integral de movimientos:** Soportar `deuda_por_cobrar`, `deuda_por_pagar`, `abono_recibido`, `abono_realizado`, `entrada` y `salida` con sus campos relevantes: alias, monto, moneda (`USD`, `VES`, `USDT`), tipo de transacción, fecha, referencia bancaria/pago (opcional), descripción (opcional) y vínculo opcional a una deuda padre.

2. **Almacenamiento híbrido en la nube (gratis):**

   * **Supabase (PostgreSQL):** Toda la información estructurada, historial, saldos, memoria de deudores, caché de tasas y auditoría inmutable.

   * **Google Drive (cuenta personal, 15 GB gratis):** Captures de evidencia adjuntos (pago móvil, Zelle, Binance, efectivo) organizados por año y mes, además de respaldos diarios cifrados de la base de datos.

3. **Protocolos de seguridad y verificación:** Autenticación criptográfica de webhook (`X-Hub-Signature-256`), lista blanca estricta de un único número (`ALLOWED_WA_ID`), idempotencia por `wamid`, confirmación humana antes de escribir en la tabla definitiva, PIN para anulaciones o montos altos, y contabilidad inmutable (sin `DELETE` físicos).

4. **Evidencias vinculadas e íntegras:** Cada capture adjunto se descarga desde WhatsApp, se calcula su hash **SHA-256**, se sube a Google Drive sin permisos públicos y se vincula a la transacción en Supabase junto con el JSON extraído por OCR.

5. **Memoria de deudores frecuentes:** Recordar alias principales, apodos/variantes y frecuencia de uso, resolviendo nombres con búsqueda difusa (`pg_trgm`) para evitar duplicados.

6. **Triple referencia cambiaria congelada por transacción:** Guardar automáticamente la **tasa BCV del día** y la **tasa promedio USDT P2P de Binance**, permitiendo además registrar una **tasa personalizada** acordada sin sobrescribir las dos tasas de referencia.

## 2. Stack técnico y decisiones de arquitectura

| Capa | Tecnología | Cuota gratuita | Responsabilidad |
| ----- | ----- | ----- | ----- |
| **Mensajería** | WhatsApp Cloud API (Meta Graph v21.0+) | Gratis (mensajes iniciados por el usuario) | Recibe texto, notas de voz y captures; envía botones interactivos |
| **Backend** | Python 3.12 (`venv` nativo) + FastAPI + Pydantic v2 + `httpx` | Render Web Service Python (tier gratuito, sin Docker) | Seguridad, orquestación, motor de tasas y máquina de estados |
| **IA y OCR** | `google-genai` (`gemini-2.5-flash`) | Capa gratuita diaria | Extracción estructurada (JSON) y OCR multimodal de captures |
| **Base de datos** | Supabase (PostgreSQL + `pg_trgm` + RLS) | 500 MB + backups | Deudores, transacciones, metadata de evidencias, tasas y auditoría |
| **Archivos y backups** | Google Drive API v3 (OAuth2 Refresh Token) | 15 GB cuenta personal | Captures privados (`FinanzasBot/Evidencias/YYYY/MM/`) y backups cifrados |
| **Automatización** | GitHub Actions (cron diario) | 2,000 min/mes (repo privado) | Exportación diaria cifrada de Supabase hacia Google Drive |

### Decisión crítica sobre Google Drive

En cuentas personales gratuitas de Gmail, las *Service Accounts* no poseen cuota propia de almacenamiento y devuelven `storageQuotaExceeded` al subir archivos. Por ello, **este proyecto debe usar OAuth2 con Refresh Token** de la cuenta personal del usuario, generado una única vez mediante `scripts/auth_gdrive.py`, restringido estrictamente al scope `https://www.googleapis.com/auth/drive.file` (el agente solo accede a carpetas y archivos creados por la propia app).

### Decisión de entorno local y despliegue (sin Docker)

* **Desarrollo local en Windows:** Entorno virtual nativo de Python (`python -m venv .venv` y `.venv\Scripts\activate`) ejecutando `uvicorn app.main:app --reload`. Para probar webhooks desde Meta en local, usar un túnel ligero como `cloudflared` o `ngrok`.

* **Despliegue en producción:** **Render (Web Service nativo en Python)** conectado directamente al repositorio de GitHub mediante `render.yaml`, sin requerir Docker ni contenedores locales. Como alternativa opcional, Google Cloud Run permite desplegar directamente desde código fuente (`gcloud run deploy --source .`) usando Buildpacks en la nube sin instalar Docker en tu PC.

## 3. Estándares de ingeniería y buenas prácticas obligatorias

Antigravity debe aplicar estos estándares de forma transversal durante todo el desarrollo:

| Área | Estándar / Herramienta | Regla de aplicación en este proyecto |
| ----- | ----- | ----- |
| **Documentación viva** | **Context7 (MCP)** | Consultar Context7 antes de implementar integraciones con `google-genai`, `fastapi`, `pydantic`, `supabase` o `google-api-python-client` para usar siempre APIs vigentes y evitar métodos deprecados |
| **Contrato de API** | **OpenAPI 3.1** | Tipar todos los endpoints de FastAPI con `summary`, `description`, `tags`, `response_model` y códigos de error documentados; exportar `docs/openapi.json` y desactivar `/docs` y `/redoc` cuando `APP_ENV=production` |
| **Formato de respuestas** | **JSON:API / RFC 9457** | Respetar el contrato exacto de Meta en `/webhook`; para endpoints propios (`/api/v1/health`, futuras rutas de consulta o administración), devolver respuestas consistentes bajo **JSON:API** (`data`, `meta`, `errors`) y errores estandarizados |
| **Control de versiones** | **Conventional Commits 1.0.0** | Todos los commits deben seguir `<tipo>(<alcance>): <descripción>` usando `feat`, `fix`, `docs`, `refactor`, `test`, `chore`, `ci` o `security` (ej. `feat(rates): agregar promedio USDT P2P Binance con caché`) |
| **Versionado** | **SemVer 2.0.0 + Keep a Changelog** | Mantener la versión única en `pyproject.toml` (iniciar en `0.1.0`, subir a `1.0.0` al completar las 7 fases) y registrar cada avance relevante en `CHANGELOG.md` |
| **Precisión financiera** | **`decimal.Decimal` + ISO 8601 / 4217** | Prohibido usar `float` para dinero, saldos o tasas de cambio; usar siempre `Decimal`. Almacenar fechas en **ISO 8601 UTC** (mostrar en `America/Caracas`) y códigos de moneda estándar (`USD`, `VES`, `USDT`) |
| **Calidad de código** | **Ruff + Mypy + Pytest** | Centralizar reglas en `pyproject.toml`: linting/formateo con `ruff`, verificación de tipos con `mypy` en lógica financiera y suite de tests asíncronos con `pytest` |
| **Arquitectura y logs** | **Clean Architecture ligera + 12-Factor** | Separar rutas HTTP, lógica de dominio, repositorios y clientes externos; logging estructurado en JSON con `correlation_id` (`wamid`) y enmascaramiento estricto de secretos, tokens y PINs |

## 4. Estructura del repositorio

```text
ws-finance-agent/
├── app/
│   ├── main.py                  # Instancia FastAPI (OpenAPI 3.1), lifespan y /api/v1/health
│   ├── config.py                # Validación de entorno con pydantic-settings (12-Factor)
│   ├── core/
│   │   ├── logging.py           # Logging estructurado JSON con redacción de secretos
│   │   └── responses.py         # Envoltorios JSON:API (data/meta/errors) para endpoints propios
│   ├── security/
│   │   ├── webhook_auth.py      # Verificación HMAC-SHA256 + Whitelist ALLOWED_WA_ID
│   │   └── pin_guard.py         # Verificación de PIN con hash seguro (Argon2 / PBKDF2)
│   ├── whatsapp/
│   │   ├── client.py            # Envío de texto, botones interactivos y descarga de media
│   │   └── router.py            # GET /webhook (reto Meta) y POST /webhook (eventos)
│   ├── rates/
│   │   ├── bcv.py               # Consulta tasa oficial BCV + fallback a caché
│   │   ├── binance_p2p.py       # Promedio top 5-10 anuncios verificados USDT/VES
│   │   └── service.py           # Consolida BCV, Binance P2P y tasa personalizada (Decimal)
│   ├── ai/
│   │   ├── schemas.py           # Modelos Pydantic para Structured Outputs
│   │   └── extractor.py         # Prompt de sistema + extracción NLP/OCR multimodal
│   ├── db/
│   │   ├── client.py            # Cliente Supabase inicializado con service_role
│   │   ├── debtors.py           # Top frecuentes, apodos y búsqueda difusa pg_trgm
│   │   └── transactions.py      # Borradores, confirmación, saldos y log de auditoría
│   ├── drive/
│   │   └── storage.py           # Gestión de carpetas YYYY/MM, subida privada y SHA-256
│   └── handlers/
│       └── message_flow.py      # Máquina de estados (borrador -> confirmar/editar/cancelar)
├── docs/
│   └── openapi.json             # Especificación OpenAPI 3.1 exportada automáticamente
├── migrations/
│   └── 001_initial_schema.sql   # Extensiones, enums, tablas, índices, vista y RLS
├── scripts/
│   ├── auth_gdrive.py           # Script local único para obtener GDRIVE_REFRESH_TOKEN
│   ├── export_openapi.py        # Exporta docs/openapi.json desde FastAPI
│   └── daily_backup.py          # Backup cifrado de Supabase hacia Google Drive
├── .github/
│   └── workflows/
│       ├── ci.yml               # Ejecuta ruff, mypy y pytest en cada push/PR
│       └── backup.yml           # Cron diario en GitHub Actions
├── tests/
│   ├── test_security.py
│   ├── test_rates.py
│   ├── test_drive.py
│   ├── test_extractor.py
│   └── test_message_flow.py
├── pyproject.toml               # SemVer, dependencias, Ruff, Mypy y Pytest
├── render.yaml                  # Despliegue gratuito nativo en Render (sin Docker)
├── requirements.txt
├── CHANGELOG.md                 # Historial de versiones (Keep a Changelog)
├── .env.example
└── PLAN.md
```

## 5. Variables de entorno (`.env.example`)

El agente debe validar todas estas variables al iniciar en `app/config.py` y nunca hardcodear secretos en el código:

```env
# Entorno de aplicación
APP_ENV=development
APP_VERSION=0.1.0
LOG_LEVEL=INFO

# WhatsApp Cloud API
WHATSAPP_TOKEN=
WHATSAPP_PHONE_NUMBER_ID=
WHATSAPP_VERIFY_TOKEN=
WHATSAPP_APP_SECRET=
ALLOWED_WA_ID=584121234567

# Gemini API
GEMINI_API_KEY=

# Supabase (datos estructurados)
SUPABASE_URL=
SUPABASE_SERVICE_ROLE_KEY=

# Google Drive (OAuth2 personal con scope drive.file)
GDRIVE_CLIENT_ID=
GDRIVE_CLIENT_SECRET=
GDRIVE_REFRESH_TOKEN=
GDRIVE_ROOT_FOLDER_ID=

# Seguridad y respaldo
SECURITY_PIN_HASH=
HIGH_AMOUNT_THRESHOLD_USD=200
BACKUP_ENCRYPTION_KEY=
```

## 6. Modelo de datos en Supabase (`migrations/001_initial_schema.sql`)

### Extensiones y tipos

* Habilitar `pgcrypto` y `pg_trgm`.

* `tipo_transaccion`: `deuda_por_cobrar`, `deuda_por_pagar`, `abono_recibido`, `abono_realizado`, `entrada`, `salida`.

* `moneda_tipo`: `USD`, `VES`, `USDT`.

* `estado_transaccion`: `pending`, `confirmed`, `voided`, `cancelled`.

### Tablas obligatorias

| Tabla | Columnas clave | Propósito |
| ----- | ----- | ----- |
| `deudores` | `id (uuid PK)`, `alias_principal (text unique)`, `apodos (text[])`, `frecuencia_uso (int default 0)`, `ultima_actividad (timestamptz)`, `created_at (timestamptz)` | Memoria de contactos frecuentes y resolución de alias |
| `transacciones` | `id (uuid PK)`, `wamid (text unique)`, `deudor_id (uuid FK)`, `deuda_padre_id (uuid FK nullable)`, `tipo (tipo_transaccion)`, `monto (numeric(14,2))`, `moneda (moneda_tipo)`, `fecha_movimiento (timestamptz)`, `referencia (text)`, `descripcion (text)`, `tasa_bcv (numeric(12,4))`, `tasa_usdt_p2p (numeric(12,4))`, `tasa_personalizada (numeric(12,4))`, `estado (estado_transaccion)`, `created_at (timestamptz)` | Registro principal de movimientos con tasas congeladas |
| `evidencias` | `id (uuid PK)`, `transaccion_id (uuid FK)`, `drive_file_id (text unique)`, `drive_web_view_link (text)`, `file_name (text)`, `mime_type (text)`, `sha256_hash (text)`, `ocr_raw_json (jsonb)`, `created_at (timestamptz)` | Vínculo inmutable entre transacción y capture en Drive |
| `tasas_cache` | `fecha (date PK)`, `tasa_bcv (numeric(12,4))`, `tasa_usdt_p2p (numeric(12,4))`, `updated_at (timestamptz)` | Caché diario/intradía y respaldo si una API externa cae |
| `auditoria` | `id (uuid PK)`, `transaccion_id (uuid FK)`, `accion (text)`, `payload_anterior (jsonb)`, `payload_nuevo (jsonb)`, `created_at (timestamptz)` | Bitácora inmutable de confirmaciones, ediciones y anulaciones |

### Índices, vista y RLS

* Índice GIN con `gin_trgm_ops` sobre `deudores.alias_principal` e índice GIN sobre `deudores.apodos`.

* Índice por `estado` y `fecha_movimiento` en `transacciones`.

* Vista `v_saldos_deudores`: agrupa por `deudor_id` y `moneda` considerando exclusivamente `estado = 'confirmed'`, sumando deudas por cobrar y restando abonos recibidos (y análogamente para deudas por pagar vs. abonos realizados).

* **RLS activado en las 5 tablas** sin políticas para `anon` ni `authenticated`; únicamente el backend con `service_role` puede leer y escribir.

## 7. Protocolos de seguridad y verificación

1. **Firma criptográfica obligatoria:** Todo `POST /webhook` valida `X-Hub-Signature-256` contra el cuerpo crudo (`await request.body()`) usando `hmac.compare_digest`. Firma ausente o inválida responde `401 Unauthorized`.

2. **Whitelist de usuario único:** Solo se procesan mensajes cuyo `from` (`wa_id`) coincida exactamente con `ALLOWED_WA_ID`. Cualquier otro remitente retorna `200 OK` vacío de inmediato sin consumir Gemini, Supabase ni Drive.

3. **Idempotencia:** Antes de procesar un mensaje, verificar si `wamid` ya existe en `transacciones`. Si existe, responder `200 OK` sin duplicar operaciones.

4. **Confirmación humana (Human-in-the-Loop):** La IA nunca escribe directo como `confirmed`. Todo movimiento inicia en `pending`, muestra un resumen estructurado en WhatsApp (alias, tipo, monto, moneda, referencia, tasas BCV/P2P/personalizada y si trae capture) y espera acción mediante botones interactivos: **Confirmar**, **Editar** o **Cancelar**.

5. **PIN de verificación:** Si la acción es `anular_movimiento` o si el monto equivalente supera `HIGH_AMOUNT_THRESHOLD_USD`, el bot solicita el PIN de 4–6 dígitos antes de ejecutar el cambio de estado.

6. **Contabilidad inmutable:** Prohibido ejecutar `DELETE` sobre registros `confirmed`. Las correcciones posteriores se hacen mediante cambio de estado a `voided` más registro de contra-asiento, siempre escribiendo el antes y después en `auditoria`.

## 8. Fases de implementación paso a paso

### Fase 1 — Base del proyecto, estándares y Supabase

* **Entregables:** `pyproject.toml` (SemVer `0.1.0`, Ruff, Mypy, Pytest), `requirements.txt`, `.env.example`, `CHANGELOG.md`, `app/config.py`, `app/core/logging.py`, `app/core/responses.py`, `migrations/001_initial_schema.sql`, `app/db/client.py`, `app/db/debtors.py`, `app/db/transactions.py`.

* **Requisitos:**

  * Consultar Context7 (si está disponible) para verificar la versión vigente de `supabase` y `pydantic-settings`.

  * Configurar entorno virtual nativo de Python (`python -m venv .venv`) compatible con Windows.

  * Implementar búsqueda de deudores por coincidencia exacta, array `apodos` y similitud `pg_trgm` (umbral sugerido `>= 0.4`).

  * Implementar CRUD de borradores (`pending`), confirmación atómica (actualiza `transacciones.estado`, incrementa `deudores.frecuencia_uso` y registra en `auditoria`) y consulta de saldos desde `v_saldos_deudores` usando `Decimal`.

* **Criterio de aceptación:** Migración SQL válida, `ruff check .`, `mypy app` y `pytest` pasando 100%, y commit inicial siguiendo Conventional Commits (`feat(db): inicializar esquema Supabase y repositorios base`).

### Fase 2 — Almacenamiento de captures en Google Drive

* **Entregables:** `scripts/auth_gdrive.py`, `app/drive/storage.py`, `tests/test_drive.py`.

* **Requisitos:**

  * `auth_gdrive.py` ejecuta flujo OAuth2 local con scope `https://www.googleapis.com/auth/drive.file` e imprime el `GDRIVE_REFRESH_TOKEN` para copiarlo en `.env`.

  * `storage.py` busca o crea automáticamente la ruta `FinanzasBot/Evidencias/{YYYY}/{MM}/` dentro de `GDRIVE_ROOT_FOLDER_ID`.

  * Calcula `sha256_hash` de los bytes de la imagen, sube el archivo con nombre `{YYYYMMDD}_{alias_slug}_{tipo}_{tx_id_corto}.{ext}` sin crear permisos públicos y retorna `drive_file_id`, `drive_web_view_link`, `file_name` y `sha256_hash`.

* **Criterio de aceptación:** Tests unitarios con mocks de la API de Drive verificando creación idempotente de carpetas `YYYY/MM`, cálculo de SHA-256, `ruff`/`mypy` limpios y actualización de `CHANGELOG.md`.

### Fase 3 — Seguridad, OpenAPI 3.1 y Webhook de WhatsApp Cloud API

* **Entregables:** `app/security/webhook_auth.py`, `app/security/pin_guard.py`, `app/whatsapp/client.py`, `app/whatsapp/router.py`, `app/main.py`, `scripts/export_openapi.py`, `docs/openapi.json`, `tests/test_security.py`.

* **Requisitos:**

  * `GET /api/v1/health` responde bajo formato **JSON:API** (`{"data": {"type": "health", "id": "service", "attributes": {"status": "ok", "version": "..."}}}`) y se documenta completamente en **OpenAPI 3.1**.

  * `GET /webhook` valida `hub.verify_token` y retorna `hub.challenge`.

  * `POST /webhook` aplica verificación HMAC-SHA256, Whitelist `ALLOWED_WA_ID` y responde rápido (`200 OK`) delegando el procesamiento en segundo plano (`BackgroundTasks`) para evitar timeouts de Meta.

  * `whatsapp/client.py` implementa envío de texto, mensajes interactivos con 3 botones (`confirm_{tx_id}`, `edit_{tx_id}`, `cancel_{tx_id}`) y descarga autenticada de media (`media_id` -> URL temporal -> bytes).

* **Criterio de aceptación:** `pytest tests/test_security.py` pasando 100% (firma inválida 401, número ajeno ignorado, PIN válido/inválido) y `docs/openapi.json` exportado sin errores.

### Fase 4 — Motor de tasas (BCV, Binance P2P y personalizada)

* **Entregables:** `app/rates/bcv.py`, `app/rates/binance_p2p.py`, `app/rates/service.py`, `tests/test_rates.py`.

* **Requisitos:**

  * `bcv.py` consulta `https://ve.dolarapi.com/v1/dolares/oficial` con timeout corto (5s) y usa caché diario en `tasas_cache` como fallback automático.

  * `binance_p2p.py` consulta el endpoint público de anuncios P2P de Binance (`asset=USDT`, `fiat=VES`, `tradeType=BUY`, `publisherType=merchant`) y calcula el promedio en `Decimal` de los primeros 5–10 precios válidos.

  * `service.py` combina ambas tasas con la `tasa_personalizada` opcional extraída del mensaje del usuario, devolviendo siempre un objeto inmutable de tasas para congelar en `transacciones`.

* **Criterio de aceptación:** `pytest tests/test_rates.py` probando cálculo de promedio P2P en `Decimal`, respuesta exitosa de BCV, fallback ante timeout/5xx y preservación independiente de `tasa_personalizada`.

### Fase 5 — Agente IA multimodal (NLP + OCR + memoria de deudores)

* **Entregables:** `app/ai/schemas.py`, `app/ai/extractor.py`, `tests/test_extractor.py`.

* **Requisitos:**

  * Consultar Context7 (si está disponible) para verificar la sintaxis vigente del SDK `google-genai` con Structured Outputs.

  * Usar `gemini-2.5-flash` con `response_mime_type="application/json"` y `response_schema` basado en Pydantic.

  * Clasificar intención: `registrar_movimiento`, `editar_borrador`, `consultar_saldo`, `listar_deudores`, `ver_evidencia`, `anular_movimiento`, `consulta_general`.

  * Inyectar en el prompt los 20 deudores más frecuentes desde Supabase para que la IA normalice alias automáticamente.

  * Cuando llegue una imagen (capture de pago móvil, Zelle, Binance), pasar bytes de imagen + caption a Gemini para extraer monto, moneda, referencia, fecha y banco en `ocr_raw_json`.

  * Extraer `tasa_personalizada` si el usuario menciona una tasa acordada (ej. *"a tasa 65"*, *"lo calculamos a 72"*).

* **Criterio de aceptación:** `pytest tests/test_extractor.py` validando parseo correcto de deudas, abonos con capture, entradas/salidas, tasas personalizadas y consultas de saldo.

### Fase 6 — Máquina de estados conversacional (flujo completo)

* **Entregables:** `app/handlers/message_flow.py`, `tests/test_message_flow.py`.

* **Requisitos:**

  * **Registro:** Extrae entidades -> consulta tasas -> crea transacción `pending` en Supabase -> envía resumen con botones **Confirmar**, **Editar**, **Cancelar**.

  * **Confirmar:** Si supera umbral o es anulación, exige PIN; luego confirma atómicamente en Supabase, sube el capture pendiente a Google Drive, guarda la fila en `evidencias`, actualiza `frecuencia_uso` del deudor y envía recibo con saldo actualizado y enlace privado de Drive.

  * **Editar:** Acepta correcciones en lenguaje natural sobre el borrador `pending` activo (monto, alias, referencia, tasa personalizada) y vuelve a mostrar el resumen con botones.

  * **Cancelar:** Marca `pending` como `cancelled` sin subir evidencia a Drive ni alterar saldos.

  * **Consultas:** Responde saldo de un alias específico, lista de todos los deudores activos, resumen del mes y enlace privado de Drive de la evidencia más reciente o de una transacción por referencia.

* **Criterio de aceptación:** `pytest tests/test_message_flow.py` cubriendo de punta a punta: mensaje con capture -> borrador -> edición de tasa personalizada -> confirmación -> persistencia en Supabase + Drive + auditoría.

### Fase 7 — CI, despliegue gratuito sin Docker y respaldo diario cifrado

* **Entregables:** `render.yaml`, `scripts/daily_backup.py`, `.github/workflows/ci.yml`, `.github/workflows/backup.yml`, `README.md` y bump de versión SemVer a `1.0.0` en `pyproject.toml` y `CHANGELOG.md`.

* **Requisitos:**

  * `render.yaml` define un servicio web nativo en Python (`runtime: python`, `plan: free`, `buildCommand: pip install -r requirements.txt`, `startCommand: uvicorn app.main:app --host 0.0.0.0 --port $PORT`), eliminando por completo la necesidad de Docker.

  * `.github/workflows/ci.yml` ejecuta `ruff check .`, `mypy app` y `pytest` automáticamente en cada push o pull request.

  * Incluir en `README.md` los comandos exactos para correr y probar en Windows (`python -m venv .venv`, `.venv\Scripts\activate`, `uvicorn app.main:app --reload`) y cómo exponer el puerto local con `cloudflared` o `ngrok` durante pruebas.

  * `daily_backup.py` exporta las 5 tablas de Supabase a JSON, cifra el contenido con `cryptography.fernet` usando `BACKUP_ENCRYPTION_KEY` y sube el archivo a `FinanzasBot/Backups/backup_YYYYMMDD.enc` en Google Drive (conservando los últimos 30 días).

  * `.github/workflows/backup.yml` ejecuta el backup automáticamente todos los días a las 03:00 UTC-4.

* **Criterio de aceptación:** La app levanta localmente en Windows con `uvicorn` sin errores, `GET /api/v1/health` responde `200 OK` en formato JSON:API, `docs/openapi.json` está actualizado, `ruff`/`mypy`/`pytest` pasan al 100% y `daily_backup.py` genera y cifra el paquete de respaldo verificable en test.

## 9. Reglas operativas y prompt inicial para Antigravity

Copia y pega este bloque en el chat de Antigravity una vez que guardes este archivo como `PLAN.md` en la raíz del proyecto:

```text
Lee PLAN.md en la raíz del proyecto y actúa como ingeniero principal para implementarlo de principio a fin.

Reglas estrictas de ejecución:
1. No uses Docker ni generes Dockerfile; todo el entorno debe correr de forma nativa en Windows con Python (venv) y desplegarse directamente desde GitHub en Render mediante render.yaml.
2. Aplica los estándares de la sección 3: consulta Context7 (si está disponible) para librerías externas, documenta contratos con OpenAPI 3.1 (exportando docs/openapi.json), usa JSON:API en endpoints propios, Decimal para todo cálculo financiero, Conventional Commits 1.0.0, SemVer 2.0.0 en pyproject.toml y actualización de CHANGELOG.md.
3. Avanza una sola fase a la vez (empezando por la Fase 1) y no saltes pasos.
4. Antes de pasar a la siguiente fase, ejecuta ruff check, mypy y pytest y confirma que pasen al 100%.
5. Nunca hardcodees credenciales ni dejes el webhook sin validación HMAC-SHA256, Whitelist ALLOWED_WA_ID e idempotencia por wamid.
6. Toda la información estructurada (deudores, transacciones, metadata de evidencias, caché de tasas y auditoría) va a Supabase; todos los captures de evidencia y backups cifrados van a Google Drive mediante OAuth2 Refresh Token con scope drive.file.
7. Al cerrar cada fase, entrega un resumen breve con los archivos creados, el mensaje sugerido de Conventional Commit y el resultado de ruff, mypy y pytest antes de iniciar la siguiente fase.

Inicia ahora con la Fase 1: estructura del repositorio, entorno virtual venv, pyproject.toml, requirements.txt, .env.example, CHANGELOG.md, app/config.py, app/core/, migrations/001_initial_schema.sql y el módulo app/db/.
```