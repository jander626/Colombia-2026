import pandas as pd
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
import pytz
from config import TIMEZONE, MIN_EDGE, DEFAULT_BANKROLL
from utils.logger import log

BOGOTA_TZ = pytz.timezone(TIMEZONE)


def fetch_and_save_odds():
    """Job: descarga cuotas de todas las ligas."""
    try:
        from data.odds_api import fetch_and_save_all_odds
        total = fetch_and_save_all_odds()
        log.info(f"[JOB] fetch_and_save_odds completado: {total} partidos")
    except Exception as e:
        log.error(f"[JOB] fetch_and_save_odds falló: {e}")


def run_predictions():
    """Job: ejecuta el modelo en todos los partidos próximos con cuotas."""
    try:
        from database.db import get_db
        from database.models import Match, Odds, Prediction
        from database.queries import get_upcoming_matches
        from data.odds_api import get_best_odds_by_market
        from models.poisson_model import DixonColesModel
        from models.value_finder import ValueFinder
        from models.kelly import KellyCriterion
        from config import KELLY_FRACTION, MAX_STAKE_PCT

        kelly = KellyCriterion(fraction=KELLY_FRACTION, max_stake_pct=MAX_STAKE_PCT)
        value_finder = ValueFinder(min_edge=MIN_EDGE)

        with get_db() as db:
            # Cargar datos históricos para entrenamiento
            from database.models import Match as MatchModel
            historical = (
                db.query(MatchModel)
                .filter(
                    MatchModel.status == "finished",
                    MatchModel.home_goals != None,
                )
                .order_by(MatchModel.match_date.desc())
                .limit(10000)
                .all()
            )

            if len(historical) < 100:
                log.warning("[JOB] run_predictions: datos insuficientes para entrenar modelo (mínimo 100 partidos)")
                return

            # Preparar DataFrame para entrenamiento
            data = [
                {
                    "HomeTeam": m.home_team,
                    "AwayTeam": m.away_team,
                    "FTHG": m.home_goals,
                    "FTAG": m.away_goals,
                    "Date": m.match_date,
                }
                for m in historical
            ]
            df = pd.DataFrame(data)

            # Entrenar modelo
            model = DixonColesModel()
            model.fit(df)

            # Obtener partidos próximos
            upcoming = get_upcoming_matches(db, days_ahead=2)
            if not upcoming:
                log.info("[JOB] run_predictions: no hay partidos próximos con datos.")
                return

            # Generar predicciones
            predictions_map = {}
            odds_map = {}

            for match in upcoming:
                try:
                    pred = model.predict_match(match.home_team, match.away_team)
                    predictions_map[match.id] = pred

                    odds = get_best_odds_by_market(db, match.id)
                    if odds:
                        odds_map[match.id] = odds
                except Exception as e:
                    log.warning(f"[JOB] Error prediciendo {match.home_team} vs {match.away_team}: {e}")
                    continue

            # Encontrar value bets
            value_bets = value_finder.find_value_bets(predictions_map, odds_map)

            saved = 0
            for vb in value_bets:
                match_id = vb["match_id"]
                market = vb["market"]

                # Evitar duplicados
                existing = (
                    db.query(Prediction)
                    .filter(Prediction.match_id == match_id, Prediction.market == market)
                    .first()
                )

                kelly_info = kelly.calculate_stake(
                    model_prob=vb["model_probability"],
                    decimal_odds=vb["best_odds"],
                    bankroll=DEFAULT_BANKROLL,
                )

                if existing:
                    existing.model_probability = vb["model_probability"]
                    existing.best_odds = vb["best_odds"]
                    existing.bookmaker = vb["bookmaker"]
                    existing.edge = vb["edge"]
                    existing.is_value_bet = True
                    existing.suggested_stake = kelly_info["stake_pct"]
                else:
                    pred_obj = Prediction(
                        match_id=match_id,
                        market=market,
                        model_probability=vb["model_probability"],
                        best_odds=vb["best_odds"],
                        bookmaker=vb["bookmaker"],
                        edge=vb["edge"],
                        is_value_bet=True,
                        suggested_stake=kelly_info["stake_pct"],
                    )
                    db.add(pred_obj)
                    saved += 1

            log.info(f"[JOB] run_predictions: {len(value_bets)} value bets, {saved} nuevas guardadas.")

    except Exception as e:
        log.error(f"[JOB] run_predictions falló: {e}")


def send_daily_alerts_job():
    """Job: envía alertas de value bets del día."""
    try:
        from bot.alerts import send_daily_alerts
        sent = send_daily_alerts()
        log.info(f"[JOB] send_daily_alerts: {sent} alertas enviadas")
    except Exception as e:
        log.error(f"[JOB] send_daily_alerts falló: {e}")


def run_predictions_and_alert_changes():
    """Job: recalcula predicciones y alerta si hay cambios significativos."""
    log.info("[JOB] Revisión de tarde: recalculando predicciones...")
    run_predictions()
    send_daily_alerts_job()


def update_results_and_pnl():
    """Job: actualiza resultados y calcula P/L del día."""
    try:
        from data.results_updater import update_results
        updated = update_results()
        log.info(f"[JOB] update_results: {updated} partidos actualizados")
    except Exception as e:
        log.error(f"[JOB] update_results falló: {e}")


def retrain_model():
    """Job semanal: re-entrena el modelo con los datos más recientes."""
    log.info("[JOB] Re-entrenamiento semanal del modelo...")
    run_predictions()


def send_weekly_report_job():
    """Job: envía resumen semanal de rendimiento."""
    try:
        from bot.alerts import send_weekly_report
        send_weekly_report()
        log.info("[JOB] Resumen semanal enviado.")
    except Exception as e:
        log.error(f"[JOB] send_weekly_report falló: {e}")


def build_scheduler() -> BackgroundScheduler:
    """Construye el scheduler con todos los jobs programados."""
    scheduler = BackgroundScheduler(timezone=BOGOTA_TZ)

    # 8:00 AM — Descargar cuotas
    scheduler.add_job(fetch_and_save_odds, CronTrigger(hour=8, minute=0, timezone=BOGOTA_TZ), id="fetch_odds_am")

    # 8:30 AM — Ejecutar modelo predictivo
    scheduler.add_job(run_predictions, CronTrigger(hour=8, minute=30, timezone=BOGOTA_TZ), id="run_predictions_am")

    # 9:00 AM — Enviar alertas
    scheduler.add_job(send_daily_alerts_job, CronTrigger(hour=9, minute=0, timezone=BOGOTA_TZ), id="send_alerts_am")

    # 2:00 PM — Segunda revisión de cuotas
    scheduler.add_job(fetch_and_save_odds, CronTrigger(hour=14, minute=0, timezone=BOGOTA_TZ), id="fetch_odds_pm")

    # 2:30 PM — Recalcular y alertar cambios
    scheduler.add_job(run_predictions_and_alert_changes, CronTrigger(hour=14, minute=30, timezone=BOGOTA_TZ), id="predictions_pm")

    # 11:00 PM — Actualizar resultados y P/L
    scheduler.add_job(update_results_and_pnl, CronTrigger(hour=23, minute=0, timezone=BOGOTA_TZ), id="update_results")

    # Lunes 7:00 AM — Re-entrenar modelo
    scheduler.add_job(retrain_model, CronTrigger(day_of_week="mon", hour=7, minute=0, timezone=BOGOTA_TZ), id="retrain_model")

    # Lunes 7:30 AM — Resumen semanal
    scheduler.add_job(send_weekly_report_job, CronTrigger(day_of_week="mon", hour=7, minute=30, timezone=BOGOTA_TZ), id="weekly_report")

    log.info("Scheduler configurado con 8 jobs.")
    return scheduler
