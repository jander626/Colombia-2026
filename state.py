"""
Estado global compartido entre módulos.

Usar este módulo evita el problema de importar desde __main__:
cuando Python ejecuta `python main.py`, el módulo se carga como
'__main__'. Si otro módulo hace `from main import X`, Python
recarga main.py como 'main' (módulo separado), creando objetos
distintos. Al centralizar el estado aquí, todos importan desde
el mismo módulo 'state'.
"""
import threading

# Flag global: se activa cuando el bootstrap inicial termina.
# Handlers lo consultan para informar al usuario si el bot aún está iniciando.
bootstrap_ready = threading.Event()

# Últimos requests restantes de The Odds API (actualizado tras cada fetch).
# None = todavía no se ha hecho ninguna llamada en esta sesión.
odds_api_remaining: int | None = None
# Cuántos requests se consumieron en el último ciclo de fetch (11 ligas).
odds_api_last_consumed: int | None = None
# Timestamp UTC del último fetch exitoso de cuotas (para evitar re-fetches en redeploys).
odds_api_last_fetch_utc: float | None = None  # time.time()
