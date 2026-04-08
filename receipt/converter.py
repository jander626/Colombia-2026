"""
Convierte montos de cualquier moneda a COP usando la API de Frankfurter (gratuita, sin key).
"""

import requests
from utils.logger import log

FRANKFURTER_URL = "https://api.frankfurter.app/latest"

# Cache en memoria para no hacer requests repetidos en la misma sesión
_rate_cache: dict[str, float] = {}


def get_rate_to_cop(currency: str) -> float:
    """
    Devuelve la tasa de cambio de `currency` a COP.
    Si la moneda ya es COP devuelve 1.0.
    """
    currency = currency.upper().strip()
    if currency == "COP":
        return 1.0

    if currency in _rate_cache:
        return _rate_cache[currency]

    try:
        resp = requests.get(
            FRANKFURTER_URL,
            params={"from": currency, "to": "COP"},
            timeout=10,
        )
        resp.raise_for_status()
        data = resp.json()
        rate = data["rates"]["COP"]
        _rate_cache[currency] = rate
        log.info(f"Tasa {currency}->COP: {rate}")
        return rate
    except Exception as e:
        log.error(f"Error obteniendo tasa {currency}->COP: {e}")
        # Tasas de respaldo aproximadas (actualizadas manualmente si falla la API)
        fallback = {
            "USD": 4100.0,
            "EUR": 4500.0,
            "GBP": 5200.0,
            "MXN": 220.0,
            "BRL": 820.0,
            "ARS": 4.5,
            "PEN": 1100.0,
            "CLP": 4.5,
            "VES": 0.11,
        }
        rate = fallback.get(currency, 4100.0)
        log.warning(f"Usando tasa de respaldo para {currency}: {rate}")
        return rate


def convert_to_cop(amount: float, currency: str) -> float:
    """Convierte un monto a COP y lo devuelve redondeado."""
    rate = get_rate_to_cop(currency)
    return round(amount * rate, 2)
