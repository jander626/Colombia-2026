"""
Registra gastos en Google Sheets (una hoja por año, filas por gasto).
Usa la misma cuenta de servicio que drive.py.

Variable de entorno:
  GOOGLE_SHEETS_ID -> ID de la hoja de cálculo maestra
"""

import json
from pathlib import Path
from datetime import datetime

from google.oauth2 import service_account
from googleapiclient.discovery import build

from config import GOOGLE_SERVICE_ACCOUNT_JSON, GOOGLE_SHEETS_ID
from utils.logger import log

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
]

HEADERS = [
    "Fecha", "Comercio", "Categoría", "Items",
    "Monto Original", "Moneda Original", "Monto COP", "Drive URL", "Notas"
]

_service = None


def _get_service():
    global _service
    if _service is not None:
        return _service

    if not GOOGLE_SERVICE_ACCOUNT_JSON or not GOOGLE_SHEETS_ID:
        raise ValueError("Faltan variables: GOOGLE_SERVICE_ACCOUNT_JSON y/o GOOGLE_SHEETS_ID")

    creds_path = Path(GOOGLE_SERVICE_ACCOUNT_JSON)
    if creds_path.exists():
        credentials = service_account.Credentials.from_service_account_file(
            str(creds_path), scopes=SCOPES
        )
    else:
        creds_dict = json.loads(GOOGLE_SERVICE_ACCOUNT_JSON)
        credentials = service_account.Credentials.from_service_account_info(
            creds_dict, scopes=SCOPES
        )

    _service = build("sheets", "v4", credentials=credentials, cache_discovery=False)
    return _service


def _get_or_create_sheet(year: str) -> str:
    """Busca o crea una hoja con el nombre del año. Devuelve el nombre."""
    service = _get_service()
    spreadsheet = service.spreadsheets().get(spreadsheetId=GOOGLE_SHEETS_ID).execute()
    sheets = spreadsheet.get("sheets", [])
    existing = [s["properties"]["title"] for s in sheets]

    if year not in existing:
        body = {
            "requests": [
                {
                    "addSheet": {
                        "properties": {"title": year}
                    }
                }
            ]
        }
        service.spreadsheets().batchUpdate(
            spreadsheetId=GOOGLE_SHEETS_ID, body=body
        ).execute()
        log.info(f"Hoja creada en Sheets: {year}")

        # Agregar encabezados
        service.spreadsheets().values().update(
            spreadsheetId=GOOGLE_SHEETS_ID,
            range=f"{year}!A1",
            valueInputOption="RAW",
            body={"values": [HEADERS]},
        ).execute()

    return year


def append_expense(data: dict, drive_url: str | None = None) -> None:
    """
    Agrega una fila al Google Sheet con los datos del gasto.

    Args:
        data: dict devuelto por receipt.parser.process_receipt()
        drive_url: URL de la imagen en Drive (opcional)
    """
    service = _get_service()

    date_obj = datetime.strptime(data["date"], "%Y-%m-%d")
    year = str(date_obj.year)

    sheet_name = _get_or_create_sheet(year)

    items_str = " | ".join(data.get("items", []))
    row = [
        data["date"],
        data["merchant"],
        data["category"],
        items_str,
        data["amount_original"],
        data["currency_original"],
        data["amount_cop"],
        drive_url or "",
        data.get("notes", ""),
    ]

    service.spreadsheets().values().append(
        spreadsheetId=GOOGLE_SHEETS_ID,
        range=f"{sheet_name}!A1",
        valueInputOption="RAW",
        insertDataOption="INSERT_ROWS",
        body={"values": [row]},
    ).execute()

    log.info(f"Gasto registrado en Sheets: {data['merchant']} {data['amount_cop']} COP")
