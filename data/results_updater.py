import requests
from datetime import datetime, timezone
from database.db import get_db
from database.models import Match, Prediction, UserBet
from database.queries import get_match_by_teams_and_date
from config import LEAGUES, ODDS_API_KEY, ODDS_API_BASE_URL
from utils.logger import log


def fetch_scores(sport_key: str, days_from: int = 3) -> list:
    """Obtiene resultados de partidos recientes desde The Odds API."""
    if not ODDS_API_KEY:
        log.warning("ODDS_API_KEY no configurada. Saltando actualización de resultados.")
        return []

    url = f"{ODDS_API_BASE_URL}/sports/{sport_key}/scores/"
    params = {
        "apiKey": ODDS_API_KEY,
        "daysFrom": days_from,
    }

    try:
        response = requests.get(url, params=params, timeout=30)
        response.raise_for_status()
        return response.json()
    except Exception as e:
        log.error(f"Error obteniendo resultados para {sport_key}: {e}")
        return []


def update_results():
    """Actualiza resultados de partidos finalizados y calcula P/L."""
    total_updated = 0

    for league_name, league_info in LEAGUES.items():
        sport_key = league_info["odds_api_key"]
        log.info(f"Actualizando resultados: {league_name}")
        scores = fetch_scores(sport_key)

        with get_db() as db:
            for event in scores:
                try:
                    if not event.get("completed", False):
                        continue

                    home_team = event.get("home_team", "")
                    away_team = event.get("away_team", "")
                    commence_time = event.get("commence_time", "")

                    if not home_team or not away_team or not commence_time:
                        continue

                    match_date = datetime.fromisoformat(commence_time.replace("Z", "+00:00"))
                    match = get_match_by_teams_and_date(db, home_team, away_team, match_date)

                    if match is None:
                        continue

                    if match.status == "finished":
                        continue

                    # Extraer goles del resultado
                    scores_data = event.get("scores", [])
                    home_goals = None
                    away_goals = None

                    for score in scores_data:
                        name = score.get("name", "")
                        value = score.get("score")
                        if name == home_team:
                            try:
                                home_goals = int(value)
                            except (TypeError, ValueError):
                                pass
                        elif name == away_team:
                            try:
                                away_goals = int(value)
                            except (TypeError, ValueError):
                                pass

                    if home_goals is None or away_goals is None:
                        continue

                    match.status = "finished"
                    match.home_goals = home_goals
                    match.away_goals = away_goals
                    total_updated += 1

                    # Calcular P/L de apuestas del usuario
                    _calculate_pnl(db, match)

                except Exception as e:
                    log.warning(f"Error procesando resultado: {e}")
                    continue

    log.info(f"Resultados actualizados: {total_updated} partidos.")
    return total_updated


def _calculate_pnl(db, match: Match):
    """Calcula profit/loss de predicciones para un partido finalizado."""
    home_goals = match.home_goals
    away_goals = match.away_goals
    total_goals = home_goals + away_goals

    # Resolver predicciones
    predictions = db.query(Prediction).filter(Prediction.match_id == match.id).all()
    for pred in predictions:
        outcome = _resolve_market(pred.market, home_goals, away_goals)
        pred_won = outcome

        # Actualizar apuestas del usuario ligadas a esta predicción
        user_bets = (
            db.query(UserBet)
            .filter(UserBet.prediction_id == pred.id, UserBet.result == "pending")
            .all()
        )
        for bet in user_bets:
            if pred_won:
                bet.result = "win"
                bet.profit_loss = bet.stake_amount * (bet.odds_taken - 1)
            else:
                bet.result = "loss"
                bet.profit_loss = -bet.stake_amount

    # Resolver FundamentalBets ligados a este partido
    from database.models import FundamentalBet
    fund_bets = (
        db.query(FundamentalBet)
        .filter(FundamentalBet.match_id == match.id, FundamentalBet.resultado == "pending")
        .all()
    )
    for fb in fund_bets:
        won = _resolve_market(fb.market, home_goals, away_goals)
        if won:
            fb.resultado = "win"
            fb.profit_loss = round((fb.cuota - 1), 4)  # ganancia en unidades (flat stake 1u)
        else:
            fb.resultado = "loss"
            fb.profit_loss = -1.0

    log.info(
        f"P/L calculado: {match.home_team} {home_goals}-{away_goals} {match.away_team}"
    )


def _resolve_market(market: str, home_goals: int, away_goals: int) -> bool:
    """Determina si un mercado ganó basándose en el resultado."""
    total = home_goals + away_goals
    if market == "over_2.5":
        return total > 2
    elif market == "under_2.5":
        return total <= 2
    elif market == "btts_yes":
        return home_goals > 0 and away_goals > 0
    elif market == "btts_no":
        return home_goals == 0 or away_goals == 0
    elif market == "home_win" or market == "1x2_home":
        return home_goals > away_goals
    elif market == "draw" or market == "1x2_draw":
        return home_goals == away_goals
    elif market == "away_win" or market == "1x2_away":
        return away_goals > home_goals
    return False
