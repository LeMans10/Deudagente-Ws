# DeudAgente — Agente Financiero Personal por WhatsApp

Chatbot privado de WhatsApp para gestión personal de finanzas (**deudas por cobrar/pagar, abonos, entradas y salidas**), 100% gratuito para un único usuario, **sin Docker** (nativo en Python para Windows), con datos estructurados en **Supabase (PostgreSQL)**, evidencias privadas y respaldos cifrados en **Google Drive** y extracción multimodal NLP/OCR con **Google Gemini**.

## Arquitectura y características

- **Mensajería:** WhatsApp Cloud API (Meta Graph `v21.0+`) con botones interactivos (**Confirmar**, **Editar**, **Cancelar**), plantillas Meta para recordatorios fuera de la ventana de 24h y descarga autenticada de imágenes y notas de voz.
- **Balance de compra/venta de divisas (USD/USDT) en Google Sheets:** Registra `compra_divisa` y `venta_divisa` contra VES con saldo neto, tasa promedio ponderada, spread y ganancia realizada en `Decimal`, sincronizando automáticamente la hoja `FinanzasBot/Balance_Divisas_USD_USDT` (pestañas `Movimientos` y `Resumen`) con el mismo OAuth2 `drive.file`.
- **Recordatorios de cobro:** Crea, lista y cancela recordatorios únicos o recurrentes (`daily`, `weekly`, `monthly`) por WhatsApp y los despacha automáticamente cada hora mediante GitHub Actions.
- **Seguridad:** Validación criptográfica obligatoria `X-Hub-Signature-256` (HMAC-SHA256 en tiempo constante), lista blanca estricta de un único número (`ALLOWED_WA_ID`), idempotencia por `wamid`, confirmación humana antes de confirmar movimientos, PIN con Argon2id/PBKDF2 para anulaciones y montos altos, y contabilidad inmutable (sin `DELETE` físicos en transacciones confirmadas).
- **Precisión financiera:** Todo cálculo monetario y cambiario usa `decimal.Decimal`, fechas almacenadas en ISO 8601 UTC (visualizadas en `America/Caracas`) y monedas `USD`, `VES` y `USDT`.
- **Triple referencia cambiaria congelada:** Tasa oficial BCV (`ve.dolarapi.com`), promedio USDT/VES de comerciantes verificados en Binance P2P con caché automático en `tasas_cache`, y `tasa_personalizada` independiente.
- **IA Multimodal:** `google-genai` Interactions API usando **`gemini-4-hydrogen`** por defecto (sustituyendo al legado `gemini-2.5-flash`, configurable vía `GEMINI_MODEL`), con Structured Outputs, `store=False` y memoria inyectada de los top 20 deudores frecuentes.
- **Almacenamiento híbrido gratuito:**
  - **Supabase:** `deudores`, `transacciones`, `evidencias`, `tasas_cache`, `auditoria`, vista `v_saldos_deudores`, funciones RPC atómicas (`pg_trgm`) y RLS estricto.
  - **Google Drive (OAuth2 Refresh Token con scope `drive.file`):** Captures privados en `FinanzasBot/Evidencias/YYYY/MM/` con hash SHA-256 y backups diarios cifrados (Fernet) en `FinanzasBot/Backups/`.
- **Contrato de API:** OpenAPI 3.1 exportado en [`docs/openapi.json`](docs/openapi.json) y respuestas JSON:API en `/api/v1/health` (con `/docs` y `/redoc` desactivados automáticamente cuando `APP_ENV=production`).

---

## Instalación y ejecución local en Windows (sin Docker)

### 1. Crear y activar el entorno virtual

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -e ".[dev]"
```

### 2. Configurar variables de entorno

Copia `.env.example` a `.env` y completa tus credenciales:

```powershell
Copy-Item .env.example .env
```

Genera el hash de tu PIN de seguridad (4–6 dígitos) y tu clave de cifrado Fernet para backups:

```powershell
python -c "from app.security.pin_guard import hash_pin; print('SECURITY_PIN_HASH=' + hash_pin('TU_PIN'))"
python -c "from cryptography.fernet import Fernet; print('BACKUP_ENCRYPTION_KEY=' + Fernet.generate_key().decode())"
```

### 3. Aplicar migraciones en Supabase

Ejecuta en orden en el **SQL Editor** de tu proyecto Supabase:
1. [`migrations/001_initial_schema.sql`](migrations/001_initial_schema.sql)
2. [`migrations/002_fx_and_reminders.sql`](migrations/002_fx_and_reminders.sql)

### 4. Autorizar Google Drive y Google Sheets (una sola vez)

Asegúrate de tener habilitadas **Google Drive API** y **Google Sheets API** en tu proyecto de Google Cloud. El scope `drive.file` autoriza automáticamente tanto las carpetas de evidencias/backups como la hoja de Google Sheets (`Balance_Divisas_USD_USDT`) que crea la propia app.

Con `GDRIVE_CLIENT_ID` y `GDRIVE_CLIENT_SECRET` configurados en `.env` (o pasando `--client-secrets client_secret.json`):

```powershell
python scripts/auth_gdrive.py
```

Copia el `GDRIVE_REFRESH_TOKEN` resultante en tu `.env`.

### 5. Levantar el servidor localmente en Windows

```powershell
uvicorn app.main:app --reload
```

Verifica el endpoint de salud (JSON:API):

```powershell
Invoke-RestMethod http://127.0.0.1:8000/api/v1/health
```

### 6. Exponer el puerto local para probar webhooks de Meta

Durante pruebas locales, abre otra terminal de PowerShell y expón el puerto `8000`:

**Opción A — Cloudflare Tunnel (`cloudflared`):**
```powershell
cloudflared tunnel --url http://localhost:8000
```

**Opción B — ngrok:**
```powershell
ngrok http 8000
```

Configura la URL HTTPS resultante + `/webhook` y tu `WHATSAPP_VERIFY_TOKEN` en el panel de Meta for Developers.

---

## Calidad de código, pruebas y OpenAPI

```powershell
ruff check .
mypy app
pytest -v
python scripts/export_openapi.py
```

---

## Despliegue gratuito en Render (sin Docker)

1. Sube este repositorio a GitHub.
2. En [Render](https://render.com), selecciona **New -> Blueprint** y conecta el repositorio.
3. Render leerá automáticamente [`render.yaml`](render.yaml) (`runtime: python`, `plan: free`, sin Docker) y te pedirá cargar las variables secretas marcadas con `sync: false`.
4. Una vez desplegado, apunta el webhook de WhatsApp Cloud API a `https://<tu-servicio>.onrender.com/webhook`.

## Respaldo diario cifrado y recordatorios automáticos (GitHub Actions)

- **Backup diario cifrado:** El workflow [`.github/workflows/backup.yml`](.github/workflows/backup.yml) se ejecuta todos los días a las **03:00 AM hora de Venezuela (`0 7 * * *` UTC)**, exporta las 6 tablas de Supabase (`deudores`, `transacciones`, `evidencias`, `tasas_cache`, `auditoria`, `recordatorios_cobro`), cifra el JSON con **Fernet** (`BACKUP_ENCRYPTION_KEY`) y lo sube a `FinanzasBot/Backups/backup_YYYYMMDD.enc` conservando los últimos 30 días.
- **Recordatorios de cobro cada hora:** El workflow [`.github/workflows/reminders.yml`](.github/workflows/reminders.yml) ejecuta `python scripts/send_reminders.py` al inicio de cada hora (`0 * * * *`). Para garantizar entrega fuera de la ventana de 24h de WhatsApp, crea en Meta Business Manager una plantilla de utilidad con 3 variables de cuerpo (`{{1}}` contacto, `{{2}}` monto/saldo, `{{3}}` nota) y configura su nombre en `WHATSAPP_REMINDER_TEMPLATE_NAME` (si no se define, el bot envía texto libre cuando la ventana de 24h esté abierta).
- Configura las variables de `.env.example` como **Repository Secrets** en GitHub.
