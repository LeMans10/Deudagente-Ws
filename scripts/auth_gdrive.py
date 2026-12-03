"""Script local de ejecución única para obtener `GDRIVE_REFRESH_TOKEN` vía OAuth2.

Uso en Windows (con `.venv` activado):
    python scripts/auth_gdrive.py --client-secrets client_secret.json
o definiendo `GDRIVE_CLIENT_ID` y `GDRIVE_CLIENT_SECRET` en el entorno / `.env`.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from google_auth_oauthlib.flow import InstalledAppFlow

from app.drive.storage import DRIVE_SCOPE

GOOGLE_AUTH_URI = "https://accounts.google.com/o/oauth2/auth"
GOOGLE_TOKEN_URI = "https://oauth2.googleapis.com/token"


def build_oauth_flow(client_secrets_path: Path | None = None) -> InstalledAppFlow:
    """Construye el flujo OAuth2 restringido únicamente al scope `drive.file`."""
    if client_secrets_path is not None:
        return InstalledAppFlow.from_client_secrets_file(
            str(client_secrets_path),
            scopes=[DRIVE_SCOPE],
        )

    client_id = os.getenv("GDRIVE_CLIENT_ID", "").strip()
    client_secret = os.getenv("GDRIVE_CLIENT_SECRET", "").strip()
    if not client_id or not client_secret:
        raise ValueError(
            "Proporciona --client-secrets <archivo.json> o define "
            "GDRIVE_CLIENT_ID y GDRIVE_CLIENT_SECRET en tu .env."
        )

    client_config = {
        "installed": {
            "client_id": client_id,
            "client_secret": client_secret,
            "auth_uri": GOOGLE_AUTH_URI,
            "token_uri": GOOGLE_TOKEN_URI,
            "redirect_uris": ["http://localhost"],
        }
    }
    return InstalledAppFlow.from_client_config(client_config, scopes=[DRIVE_SCOPE])


def main() -> int:
    """Ejecuta el flujo OAuth2 local e imprime el Refresh Token para copiar en `.env`."""
    load_dotenv()
    parser = argparse.ArgumentParser(
        description="Autoriza DeudAgente en Google Drive con scope drive.file."
    )
    parser.add_argument(
        "--client-secrets",
        type=Path,
        default=None,
        help="Ruta al archivo OAuth client_secret.json descargado de Google Cloud.",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=0,
        help="Puerto local para el callback OAuth2 (0 elige uno libre).",
    )
    args = parser.parse_args()

    try:
        flow = build_oauth_flow(args.client_secrets)
    except ValueError as exc:
        print(f"Error de configuración: {exc}", file=sys.stderr)
        return 1

    credentials = flow.run_local_server(
        port=args.port,
        access_type="offline",
        prompt="consent",
    )
    if not credentials.refresh_token:
        print(
            "Google no devolvió refresh_token. Revoca el acceso previo en "
            "https://myaccount.google.com/permissions y vuelve a ejecutar el script.",
            file=sys.stderr,
        )
        return 1

    print("\nAutorización exitosa con scope:", DRIVE_SCOPE)
    print("Copia la siguiente línea en tu archivo .env (nunca la subas a Git):\n")
    print(f"GDRIVE_REFRESH_TOKEN={credentials.refresh_token}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
