"""
BetCol — Bot de Análisis de Apuestas Deportivas
Entry point: inicia el bot de Telegram y el scheduler de jobs.
"""
import sys
import os
import threading
import time
import asyncio

# Asegurar que el directorio raíz del proyecto esté en el path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from utils.logger import log
from database.db import init_db
from bot.handlers import build_application
from scheduler.jobs import build_scheduler
from config import TELEGRAM_TOKEN, TELEGRAM_CHAT_ID
from state import bootstrap_ready as _bootstrap_ready


def _bootstrap_data():
    """
    Descarga datos históricos si la DB está vacía, luego corre predicciones.
    Se ejecuta en un thread de fondo para no bloquear el polling de Telegram.
    """
    # Pequeña espera para que el polling esté activo antes de empezar
    time.sleep(5)
    try:
        from database.db import get_db
        from database.models import Match

        with get_db() as db:
            count = db.query(Match).filter(Match.status == "finished").count()

        log.info(f"[STARTUP] Partidos históricos en DB: {count}")

        if count < 100:
            log.info("[STARTUP] DB vacía — descargando datos históricos de football-data.co.uk...")
            from data.football_data import download_historical_data
            total = download_historical_data()
            log.info(f"[STARTUP] Descarga completa: {total} partidos guardados.")
            from models.model_cache import invalidate as invalidate_model_cache
            invalidate_model_cache()   # nuevos datos → forzar re-entrenamiento
        else:
            log.info("[STARTUP] DB con datos suficientes, saltando descarga histórica.")

        # Smart skip: si ya se descargaron cuotas en las últimas 20 horas, no volver a llamar a la API.
        # El timestamp se persiste en DB para sobrevivir a redeploys del mismo día.
        import time as _time
        from database.queries import get_app_config, set_app_config
        _TWENTY_HOURS = 20 * 3600
        _skip_fetch = False
        with get_db() as _db:
            _last_ts = get_app_config(_db, "last_odds_fetch_ts")
            if _last_ts:
                _elapsed = _time.time() - float(_last_ts)
                if _elapsed < _TWENTY_HOURS:
                    _hours_ago = _elapsed / 3600
                    log.info(f"[STARTUP] Cuotas recientes (hace {_hours_ago:.1f}h) — saltando fetch para ahorrar requests.")
                    _skip_fetch = True

        if not _skip_fetch:
            log.info("[STARTUP] Descargando cuotas actuales...")
            from data.odds_api import fetch_and_save_all_odds
            fetch_and_save_all_odds()
            with get_db() as _db:
                set_app_config(_db, "last_odds_fetch_ts", str(_time.time()))

        log.info("[STARTUP] Corriendo predicciones iniciales...")
        from scheduler.jobs import run_predictions
        run_predictions()

        # Bootstrap según la hora actual en Colombia
        import pytz
        from datetime import datetime as _dt
        _BOGOTA_TZ = pytz.timezone("America/Bogota")
        _now_col = _dt.now(_BOGOTA_TZ)
        _hour = _now_col.hour
        _min  = _now_col.minute

        if _hour == 16 and _min >= 30 or _hour == 16 and _min < 30:
            # 4:30 PM - 5:00 PM: fetch + predicciones (el bot llegó justo a tiempo)
            if _min >= 30:
                log.info(f"[STARTUP] Ventana 4:30 PM ({_now_col.strftime('%H:%M')} COL) — descargando cuotas y calculando predicciones...")
                from scheduler.jobs import fetch_predict_pm
                fetch_predict_pm()
        elif 17 <= _hour < 23 or (_hour == 23 and _min < 59):
            # 5:00 PM - 11:58 PM: cuotas ya descargadas, solo enviar alertas
            log.info(f"[STARTUP] Ventana de notificación ({_now_col.strftime('%H:%M')} COL) — enviando alertas del día...")
            from scheduler.jobs import send_daily_alerts_job
            send_daily_alerts_job()
        else:
            # Fuera de ventana (madrugada o mañana): sin acción, esperar el cron de 4:30 PM
            log.info(f"[STARTUP] Fuera de ventana de notificación ({_now_col.strftime('%H:%M')} COL) — esperando cron de las 4:30 PM.")

        log.info("[STARTUP] Bootstrap completado. Bot listo.")
        _bootstrap_ready.set()   # señalizar que el bot está listo

        # Notificar en Telegram que el bot está operativo
        _notify_ready()

    except Exception as e:
        log.error(f"[STARTUP] Bootstrap falló: {e}", exc_info=True)
        _bootstrap_ready.set()   # set igual para no bloquear indefinidamente


def _notify_ready():
    """Envía un mensaje a Telegram indicando que el bot está listo."""
    if not TELEGRAM_CHAT_ID:
        return
    try:
        from bot.alerts import send_message_sync
        send_message_sync(
            "✅ <b>BetCol listo</b>\n\n"
            "El modelo ha sido entrenado y las cuotas están actualizadas.\n"
            "Puedes usar /analizar, /hoy, /noticias, /stats_bot o /diagnostico."
        )
    except Exception as e:
        log.warning(f"[STARTUP] No se pudo notificar inicio: {e}")


async def _error_handler(update, context):
    """Manejador global de errores del bot."""
    from telegram.error import Conflict, NetworkError, TimedOut
    err = context.error

    if isinstance(err, Conflict):
        # Ocurre durante deploys cuando la instancia anterior aún no terminó.
        # Se resuelve solo en segundos — no es un error real.
        log.warning("[TELEGRAM] Conflict detectado (otra instancia activa). Se resolverá automáticamente.")
        return

    if isinstance(err, (NetworkError, TimedOut)):
        log.warning(f"[TELEGRAM] Error de red (transitorio): {err}")
        return

    # Cualquier otro error sí se loguea completo
    log.error(f"[TELEGRAM] Error no manejado: {err}", exc_info=context.error)


def main():
    log.info("=" * 50)
    log.info("Iniciando BetCol Bot...")
    log.info("=" * 50)

    # Validar configuración mínima
    if not TELEGRAM_TOKEN:
        log.error("TELEGRAM_TOKEN no configurado. Agrega la variable de entorno TELEGRAM_TOKEN.")
        sys.exit(1)

    # Inicializar base de datos
    init_db()
    log.info("Base de datos lista.")

    # Iniciar scheduler en background
    scheduler = build_scheduler()
    scheduler.start()
    log.info("Scheduler iniciado.")

    # Bootstrap de datos en thread separado — no bloquea el polling
    bootstrap_thread = threading.Thread(target=_bootstrap_data, daemon=True, name="bootstrap")
    bootstrap_thread.start()
    log.info("Bootstrap de datos iniciado en background.")

    # Construir aplicación y registrar error handler
    log.info("Iniciando polling de Telegram...")
    app = build_application()
    app.add_error_handler(_error_handler)

    log.info("Bot en línea. Presiona Ctrl+C para detener.")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        log.info("Bot detenido por el usuario.")
    except Exception as e:
        log.error(f"Error fatal: {e}")
        raise
