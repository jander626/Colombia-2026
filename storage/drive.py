"""
Sube imágenes de recibos a Google Drive organizado por año/mes.
Requiere una cuenta de servicio con acceso a la carpeta raíz de Drive.

Variables de entorno necesarias:
  GOOGLE_SERVICE_ACCOUNT_JSON  -> ruta al archivo .json de la cuenta de servicio
  GOOGLE_DRIVE_FOLDER_ID       -> ID de la carpeta raíz "Gastos" en Drive
"""

import json
import os
from pathlib import Path

from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

from config import GOOGLE_SERVICE_ACCOUNT_JSON, GOOGLE_DRIVE_FOLDER_ID
from utils.logger import log

SCOPES = [
    "https://www.googleapis.com/auth/drive",
]

_service = None


def _get_service():
    global _service
    if _service is not None:
        return _service

    if not GOOGLE_SERVICE_ACCOUNT_JSON or not GOOGLE_DRIVE_FOLDER_ID:
        raise ValueError(
            "Faltan variables: GOOGLE_SERVICE_ACCOUNT_JSON y/o GOOGLE_DRIVE_FOLDER_ID"
        )

    creds_path = Path(GOOGLE_SERVICE_ACCOUNT_JSON)
    if creds_path.exists():
        credentials = service_account.Credentials.from_service_account_file(
            str(creds_path), scopes=SCOPES
        )
    else:
        # Soporte para variable con JSON en línea (útil en Railway)
        creds_dict = json.loads(GOOGLE_SERVICE_ACCOUNT_JSON)
        credentials = service_account.Credentials.from_service_account_info(
            creds_dict, scopes=SCOPES
        )

    _service = build("drive", "v3", credentials=credentials, cache_discovery=False)
    return _service


def _get_or_create_folder(parent_id: str, name: str) -> str:
    """Busca o crea una subcarpeta en Drive. Devuelve su ID."""
    service = _get_service()

    query = (
        f"name='{name}' and "
        f"'{parent_id}' in parents and "
        "mimeType='application/vnd.google-apps.folder' and "
        "trashed=false"
    )
    results = service.files().list(q=query, fields="files(id, name)").execute()
    files = results.get("files", [])

    if files:
        return files[0]["id"]

    metadata = {
        "name": name,
        "mimeType": "application/vnd.google-apps.folder",
        "parents": [parent_id],
    }
    folder = service.files().create(body=metadata, fields="id").execute()
    log.info(f"Carpeta creada en Drive: {name} (id={folder['id']})")
    return folder["id"]


def upload_receipt(image_path: str | Path, filename: str, year: str, month: str) -> str:
    """
    Sube la imagen a Drive en la ruta: Gastos/{year}/{month}/{filename}

    Args:
        image_path: ruta local de la imagen
        filename: nombre con el que guardar (ej: "2026-04-08_Starbucks_51250COP.jpg")
        year: año (ej: "2026")
        month: nombre del mes en español (ej: "Abril")

    Returns:
        URL de vista en Drive del archivo subido
    """
    service = _get_service()
    image_path = Path(image_path)

    year_folder_id = _get_or_create_folder(GOOGLE_DRIVE_FOLDER_ID, year)
    month_folder_id = _get_or_create_folder(year_folder_id, month)

    suffix = image_path.suffix.lower()
    mime_map = {
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
        ".webp": "image/webp",
    }
    mime_type = mime_map.get(suffix, "image/jpeg")

    file_metadata = {
        "name": filename,
        "parents": [month_folder_id],
    }
    media = MediaFileUpload(str(image_path), mimetype=mime_type, resumable=False)

    uploaded = (
        service.files()
        .create(body=file_metadata, media_body=media, fields="id, webViewLink")
        .execute()
    )

    file_id = uploaded["id"]
    view_link = uploaded.get("webViewLink", f"https://drive.google.com/file/d/{file_id}/view")

    # Hacer el archivo legible por cualquiera con el link
    service.permissions().create(
        fileId=file_id,
        body={"type": "anyone", "role": "reader"},
    ).execute()

    log.info(f"Imagen subida a Drive: {filename} -> {view_link}")
    return view_link


def build_filename(data: dict, image_path: str | Path) -> str:
    """
    Construye el nombre del archivo para Drive.
    Formato: YYYY-MM-DD_Comercio_MontoXXXXCOP.ext
    """
    image_path = Path(image_path)
    merchant_clean = data["merchant"].replace(" ", "_").replace("/", "-")[:30]
    amount = int(data["amount_cop"])
    return f"{data['date']}_{merchant_clean}_{amount}COP{image_path.suffix.lower()}"
