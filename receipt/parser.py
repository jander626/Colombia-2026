"""
Combina análisis de imagen + conversión de moneda en un resultado final estructurado.
"""

from datetime import datetime, timezone
from pathlib import Path

from receipt.analyzer import analyze_receipt
from receipt.converter import convert_to_cop
from utils.logger import log


def process_receipt(image_path: str | Path) -> dict:
    """
    Pipeline completo: analiza recibo y convierte montos a COP.

    Returns dict con:
      merchant, date, currency_original, amount_original,
      amount_cop, items, category, notes
    """
    raw = analyze_receipt(image_path)

    currency = (raw.get("currency") or "COP").upper().strip()
    total = float(raw.get("total_amount") or 0.0)
    amount_cop = convert_to_cop(total, currency)

    # Fecha: usar la del recibo o hoy si no hay
    date_str = raw.get("date")
    if date_str:
        try:
            datetime.strptime(date_str, "%Y-%m-%d")
        except ValueError:
            date_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    else:
        date_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    items = raw.get("items") or []
    if isinstance(items, str):
        items = [items]

    result = {
        "merchant": raw.get("merchant") or "Desconocido",
        "date": date_str,
        "currency_original": currency,
        "amount_original": total,
        "amount_cop": amount_cop,
        "items": items,
        "category": raw.get("category") or "Otro",
        "notes": raw.get("notes") or "",
    }

    log.info(
        f"Recibo procesado: {result['merchant']} | "
        f"{total} {currency} = ${amount_cop:,.0f} COP"
    )
    return result


def format_receipt_message(data: dict, drive_url: str | None = None) -> str:
    """Formatea el resultado para enviar como mensaje de Telegram (HTML)."""
    items_text = ""
    if data["items"]:
        items_list = "\n".join(f"  • {item}" for item in data["items"][:5])
        items_text = f"\n<b>Items:</b>\n{items_list}"

    conv_text = ""
    if data["currency_original"] != "COP":
        conv_text = (
            f"\n<b>Total original:</b> {data['amount_original']:,.2f} {data['currency_original']}"
        )

    drive_text = ""
    if drive_url:
        drive_text = f'\n\n<a href="{drive_url}">Ver en Google Drive</a>'

    return (
        f"<b>Recibo procesado</b>\n\n"
        f"<b>Comercio:</b> {data['merchant']}\n"
        f"<b>Fecha:</b> {data['date']}\n"
        f"<b>Categoria:</b> {data['category']}"
        f"{items_text}"
        f"{conv_text}\n"
        f"<b>Total en COP:</b> ${data['amount_cop']:,.0f}"
        f"{drive_text}"
    )
