"""
BetCol — Bot de Análisis de Apuestas Deportivas
Entry point: inicia el bot de Telegram y el scheduler de jobs.
"""
import sys
import os
import threading
import time

# Asegurar que el directorio raíz del proyecto esté en el path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from utils.logger import log
from database.db import init_db
from bot.handlers import build_application
from scheduler.jobs import build_scheduler
from config import TELEGRAM_TOKEN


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

        log.info("[STARTUP] Descargando cuotas actuales...")
        from data.odds_api import fetch_and_save_all_odds
        fetch_and_save_all_odds()

        log.info("[STARTUP] Corriendo predicciones iniciales...")
        from scheduler.jobs import run_predictions
        run_predictions()

        log.info("[STARTUP] Bootstrap completado.")

    except Exception as e:
        log.error(f"[STARTUP] Bootstrap falló: {e}", exc_info=True)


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

    # Iniciar bot de Telegram (blocking) — arranca de inmediato
    log.info("Iniciando polling de Telegram...")
    app = build_application()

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
