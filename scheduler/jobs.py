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
        import time
        from data.odds_api import fetch_and_save_all_odds
        from database.db import get_db
        from database.queries import set_app_config
        result = fetch_and_save_all_odds()
        log.info(f"[JOB] fetch_and_save_odds: {result['total']} partidos | "
                 f"OK: {result['ok']} | Fallos: {result['failed']}")
        with get_db() as db:
            set_app_config(db, "last_odds_fetch_ts", str(time.time()))
    except Exception as e:
        log.error(f"[JOB] fetch_and_save_odds falló: {e}")


def run_predictions():
    """Job: ejecuta el modelo en todos los partidos próximos con cuotas."""
    try:
        from database.db import get_db
        from database.models import Match, Odds, Prediction
        from database.queries import get_upcoming_matches
        from data.odds_api import get_best_odds_by_market
        from models.model_cache import get_or_train_model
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

            log.info(f"[PRED] Partidos históricos en DB: {len(historical)}")

            if len(historical) < 100:
                log.warning(f"[PRED] Datos insuficientes para entrenar ({len(historical)} partidos, mínimo 100). "
                            "Ejecuta la descarga histórica primero.")
                return

            # Ligas representadas
            leagues_in_db = {}
            for m in historical:
                leagues_in_db[m.league] = leagues_in_db.get(m.league, 0) + 1
            for league, cnt in sorted(leagues_in_db.items()):
                log.info(f"[PRED]   {league}: {cnt} partidos históricos")

            # Preparar DataFrame para entrenamiento (incluye liga para calibración)
            data = [
                {
                    "HomeTeam": m.home_team,
                    "AwayTeam": m.away_team,
                    "FTHG": m.home_goals,
                    "FTAG": m.away_goals,
                    "Date": m.match_date,
                    "League": m.league,
                }
                for m in historical
            ]
            df = pd.DataFrame(data)

            # Obtener modelo (caché compartido — solo entrena si es necesario)
            model = get_or_train_model(df)

            # Obtener partidos próximos (próximos 3 días)
            upcoming = get_upcoming_matches(db, days_ahead=3)
            log.info(f"[PRED] Partidos próximos (3 días): {len(upcoming)}")

            if not upcoming:
                log.warning("[PRED] No hay partidos próximos en DB. "
                            "¿Se descargaron cuotas con fetch_and_save_odds?")
                # Mostrar cuántos partidos hay en total scheduled
                total_scheduled = db.query(MatchModel).filter(MatchModel.status == "scheduled").count()
                log.info(f"[PRED] Total partidos scheduled en DB: {total_scheduled}")
                return

            # Generar predicciones y loguear detalle
            predictions_map = {}
            odds_map = {}
            matches_sin_cuotas = []

            for match in upcoming:
                try:
                    pred = model.predict_match(match.home_team, match.away_team, league=match.league)
                    # Guardar contexto de liga y xG implícito para uso downstream (value_finder)
                    pred["_league"] = match.league
                    pred["_total_xg"] = pred["home_expected_goals"] + pred["away_expected_goals"]
                    predictions_map[match.id] = pred

                    odds = get_best_odds_by_market(db, match.id)
                    if odds:
                        odds_map[match.id] = odds
                        # Log detallado de probabilidades y edges
                        log.info(
                            f"[PRED] {match.home_team} vs {match.away_team} "
                            f"({match.match_date.strftime('%d/%m %H:%M')} UTC)"
                        )
                        log.info(
                            f"[PRED]   Modelo → xG: {pred['home_expected_goals']:.2f}-{pred['away_expected_goals']:.2f} | "
                            f"1X2: {pred['home_win']*100:.1f}%/{pred['draw']*100:.1f}%/{pred['away_win']*100:.1f}%"
                        )
                        log.info(
                            f"[PRED]   Over2.5: modelo={pred['over_2.5']*100:.1f}% | "
                            f"BTTS: modelo={pred['btts_yes']*100:.1f}%"
                        )
                        # Calcular y loguear edges antes del filtro
                        markets_check = [
                            ("over_2.5", "over_2.5"), ("under_2.5", "under_2.5"),
                            ("btts_yes", "btts_yes"), ("home_win", "1x2_home"),
                            ("draw", "1x2_draw"), ("away_win", "1x2_away"),
                        ]
                        for model_key, odds_key in markets_check:
                            if odds_key in odds:
                                mp = pred.get(model_key, 0)
                                best = odds[odds_key]["odds"]
                                edge = (mp * best) - 1
                                flag = " ✅ VALUE" if edge >= MIN_EDGE else ""
                                log.info(
                                    f"[PRED]   {model_key}: prob={mp*100:.1f}% "
                                    f"cuota={best:.2f} ({odds[odds_key]['bookmaker']}) "
                                    f"edge={edge*100:+.1f}%{flag}"
                                )
                    else:
                        matches_sin_cuotas.append(f"{match.home_team} vs {match.away_team}")

                except Exception as e:
                    log.warning(f"[PRED] Error prediciendo {match.home_team} vs {match.away_team}: {e}")
                    continue

            if matches_sin_cuotas:
                log.warning(f"[PRED] {len(matches_sin_cuotas)} partidos SIN cuotas en DB:")
                for m in matches_sin_cuotas:
                    log.warning(f"[PRED]   - {m}")

            log.info(f"[PRED] Resumen: {len(predictions_map)} predicciones, "
                     f"{len(odds_map)} con cuotas, "
                     f"{len(matches_sin_cuotas)} sin cuotas")

            # Encontrar value bets
            value_bets = value_finder.find_value_bets(predictions_map, odds_map)

            saved = 0
            for vb in value_bets:
                match_id = vb["match_id"]
                market = vb["market"]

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

                # Convertir np.float64 → float nativo (PostgreSQL no acepta tipos NumPy)
                model_prob = float(vb["model_probability"])
                best_odds  = float(vb["best_odds"])
                edge       = float(vb["edge"])
                stake_pct  = float(kelly_info["stake_pct"])

                if existing:
                    existing.model_probability = model_prob
                    existing.best_odds = best_odds
                    existing.bookmaker = vb["bookmaker"]
                    existing.edge = edge
                    existing.is_value_bet = True
                    existing.suggested_stake = stake_pct
                else:
                    pred_obj = Prediction(
                        match_id=match_id,
                        market=market,
                        model_probability=model_prob,
                        best_odds=best_odds,
                        bookmaker=vb["bookmaker"],
                        edge=edge,
                        is_value_bet=True,
                        suggested_stake=stake_pct,
                    )
                    db.add(pred_obj)
                    saved += 1

            log.info(f"[PRED] Resultado final: {len(value_bets)} value bets (edge≥{MIN_EDGE*100:.0f}%), "
                     f"{saved} nuevas guardadas.")

    except Exception as e:
        log.error(f"[JOB] run_predictions falló: {e}", exc_info=True)


def send_daily_alerts_job():
    """Job: envía alertas de value bets y luego el análisis fundamental."""
    try:
        from bot.alerts import send_daily_alerts
        sent = send_daily_alerts()
        log.info(f"[JOB] send_daily_alerts: {sent} alertas enviadas")
    except Exception as e:
        log.error(f"[JOB] send_daily_alerts falló: {e}")

    # Mensaje 2: análisis fundamental (llega justo después del de predicciones)
    run_fundamental_analysis_job()


def fetch_predict_pm():
    """Job 4:30 PM: fetch de cuotas del día + predicciones.
    Es el único fetch diario. La revisión de 11:59 PM reutiliza estas cuotas
    (~7.5h después, dentro de la regla de 20h)."""
    log.info("[JOB] 4:30 PM — Descargando cuotas y recalculando predicciones...")
    fetch_and_save_odds()
    run_predictions()


def night_check_job():
    """Job 11:59 PM: segunda revisión del día — corre predicciones con cuotas actuales
    y envía solo las apuestas nuevas no notificadas antes."""
    log.info("[JOB] Segunda revisión nocturna (11:59 PM COL)...")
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


def run_fundamental_analysis_job():
    """Job: análisis fundamental con Claude API + Tavily."""
    try:
        from bot.fundamental_analysis import run_fundamental_analysis
        saved = run_fundamental_analysis()
        log.info(f"[JOB] fundamental_analysis: {saved} apuestas guardadas")
    except Exception as e:
        log.error(f"[JOB] fundamental_analysis falló: {e}", exc_info=True)


def build_scheduler() -> BackgroundScheduler:
    """Construye el scheduler con todos los jobs programados."""
    scheduler = BackgroundScheduler(timezone=BOGOTA_TZ)

    # misfire_grace_time: si el job arrancó tarde (deploy), ejecutarlo igual dentro de esta ventana
    GRACE = 3600  # 1 hora de gracia

    # ── TARDE: único fetch del día ───────────────────────────────────────────
    # 4:30 PM — Descargar cuotas + ejecutar modelo (datos frescos del día)
    scheduler.add_job(fetch_predict_pm, CronTrigger(hour=16, minute=30, timezone=BOGOTA_TZ), id="fetch_predict_pm", misfire_grace_time=GRACE)

    # 5:00 PM — Primera notificación del día
    scheduler.add_job(send_daily_alerts_job, CronTrigger(hour=17, minute=0, timezone=BOGOTA_TZ), id="send_alerts_pm", misfire_grace_time=GRACE)

    # ── NOCHE: cierre del día ────────────────────────────────────────────────
    # 11:00 PM — Actualizar resultados y P/L
    scheduler.add_job(update_results_and_pnl, CronTrigger(hour=23, minute=0, timezone=BOGOTA_TZ), id="update_results", misfire_grace_time=GRACE)

    # 11:59 PM — Segunda revisión: re-corre modelo (cuotas del 4:30 PM, ~7.5h) + alertas nuevas
    scheduler.add_job(night_check_job, CronTrigger(hour=23, minute=59, timezone=BOGOTA_TZ), id="night_check", misfire_grace_time=GRACE)

    # ── SEMANAL ──────────────────────────────────────────────────────────────
    # Lunes 7:00 AM — Re-entrenar modelo
    scheduler.add_job(retrain_model, CronTrigger(day_of_week="mon", hour=7, minute=0, timezone=BOGOTA_TZ), id="retrain_model", misfire_grace_time=GRACE)

    # Lunes 7:30 AM — Resumen semanal
    scheduler.add_job(send_weekly_report_job, CronTrigger(day_of_week="mon", hour=7, minute=30, timezone=BOGOTA_TZ), id="weekly_report", misfire_grace_time=GRACE)

    log.info("Scheduler configurado con 6 jobs diarios + 2 semanales.")
    return scheduler
