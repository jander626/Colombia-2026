"""
Analiza fotos de recibos/facturas usando Claude Vision.
Extrae: comercio, fecha, ítems, monto total, moneda.
"""

import base64
import json
import re
from pathlib import Path

import anthropic
from config import ANTHROPIC_API_KEY
from utils.logger import log

_client: anthropic.Anthropic | None = None


def _get_client() -> anthropic.Anthropic:
    global _client
    if _client is None:
        _client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
    return _client


EXTRACTION_PROMPT = """Analiza esta imagen de recibo/factura y extrae la información en formato JSON.

Devuelve ÚNICAMENTE un JSON válido con esta estructura exacta (sin texto adicional):
{
  "merchant": "nombre del comercio o establecimiento",
  "date": "fecha en formato YYYY-MM-DD (si no hay fecha visible usa null)",
  "currency": "código ISO de 3 letras (USD, COP, EUR, MXN, etc.)",
  "total_amount": 0.00,
  "items": ["descripción item 1", "descripción item 2"],
  "category": "una de: Alimentación, Transporte, Salud, Entretenimiento, Ropa, Hogar, Tecnología, Servicios, Otro",
  "notes": "cualquier información adicional relevante del recibo"
}

Reglas:
- Si el recibo está en pesos colombianos sin símbolo explícito, asume COP.
- Si ves "$" sin país claro y parece Colombia, usa COP. Si parece USA, usa USD.
- El total_amount debe ser el TOTAL FINAL incluyendo impuestos.
- items debe ser una lista corta y descriptiva (máximo 5 ítems representativos).
- Si no puedes leer claramente un campo, usa null.
- Responde SOLO con el JSON, sin markdown, sin explicaciones."""


def analyze_receipt(image_path: str | Path) -> dict:
    """
    Analiza una imagen de recibo y devuelve los datos estructurados.

    Args:
        image_path: Ruta local a la imagen (JPEG, PNG, WEBP)

    Returns:
        dict con los campos extraídos del recibo
    """
    image_path = Path(image_path)

    with open(image_path, "rb") as f:
        image_data = base64.standard_b64encode(f.read()).decode("utf-8")

    suffix = image_path.suffix.lower()
    media_type_map = {
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
        ".webp": "image/webp",
        ".gif": "image/gif",
    }
    media_type = media_type_map.get(suffix, "image/jpeg")

    client = _get_client()

    log.info(f"Enviando imagen a Claude Vision: {image_path.name}")

    message = client.messages.create(
        model="claude-sonnet-4-6",
        max_tokens=1024,
        messages=[
            {
                "role": "user",
                "content": [
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": media_type,
                            "data": image_data,
                        },
                    },
                    {
                        "type": "text",
                        "text": EXTRACTION_PROMPT,
                    },
                ],
            }
        ],
    )

    raw_text = message.content[0].text.strip()
    log.debug(f"Respuesta Claude: {raw_text}")

    # Extraer JSON aunque venga con backticks
    json_match = re.search(r"\{.*\}", raw_text, re.DOTALL)
    if not json_match:
        raise ValueError(f"Claude no devolvió JSON válido: {raw_text[:200]}")

    data = json.loads(json_match.group())
    return data
