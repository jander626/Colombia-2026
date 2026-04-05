import requests
from datetime import datetime, timezone
from database.db import get_db
from database.models import Odds
from database.queries import get_match_by_teams_and_date, upsert_match
from config import LEAGUES, ODDS_API_KEY, ODDS_API_BASE_URL
from utils.logger import log


def fetch_upcoming_odds(sport_key: str, timeout: int = 10) -> list:
    """Obtiene cuotas de partidos próximos desde The Odds API.
    timeout: segundos máximos por request (default 10)."""
    if not ODDS_API_KEY:
        log.warning("ODDS_API_KEY no configurada. Saltando fetch de cuotas.")
        return []

    url = f"{ODDS_API_BASE_URL}/sports/{sport_key}/odds/"
    params = {
        "apiKey": ODDS_API_KEY,
        "regions": "eu",
        "markets": "h2h,totals",
        "oddsFormat": "decimal",
    }

    try:
        response = requests.get(url, params=params, timeout=timeout)
        response.raise_for_status()
        data = response.json()
        remaining = response.headers.get("x-requests-remaining", "?")
        log.info(f"Odds API: {len(data)} partidos para {sport_key} | Requests restantes: {remaining}")
        return data
    except requests.exceptions.Timeout:
        log.warning(f"Odds API: timeout ({timeout}s) para {sport_key}. Continuando con otras ligas.")
        return []
    except requests.exceptions.HTTPError:
        code = response.status_code
        if code == 401:
            log.error("Odds API: API key inválida o sin saldo.")
        elif code == 429:
            log.warning("Odds API: límite de requests alcanzado.")
        elif code == 503:
            log.warning(f"Odds API: servicio no disponible (503) para {sport_key}. Continuando.")
        else:
            log.warning(f"Odds API: HTTP {code} para {sport_key}. Continuando.")
        return []
    except Exception as e:
        log.warning(f"Odds API: error en {sport_key}: {e}. Continuando.")
        return []


def save_odds_to_db(odds_data: list, league_name: str):
    """Parsea y guarda cuotas en la DB. Crea partidos si no existen."""
    if not odds_data:
        return 0

    saved = 0
    with get_db() as db:
        for event in odds_data:
            try:
                home_team = event.get("home_team", "")
                away_team = event.get("away_team", "")
                commence_time = event.get("commence_time", "")

                if not home_team or not away_team or not commence_time:
                    continue

                match_date = datetime.fromisoformat(
                    commence_time.replace("Z", "+00:00")
                )

                # Upsert del partido
                match = upsert_match(
                    db=db,
                    league=league_name,
                    home_team=home_team,
                    away_team=away_team,
                    match_date=match_date,
                    status="scheduled",
                )

                # Procesar bookmakers
                bookmakers = event.get("bookmakers", [])
                for bm in bookmakers:
                    bookmaker_name = bm.get("key", "unknown")
                    for market in bm.get("markets", []):
                        market_key = market.get("key", "")

                        if market_key == "h2h":
                            outcomes = {o["name"]: o["price"] for o in market.get("outcomes", [])}
                            _save_odd(db, match.id, bookmaker_name, "1x2_home", outcomes.get(home_team))
                            _save_odd(db, match.id, bookmaker_name, "1x2_away", outcomes.get(away_team))
                            # Draw no siempre está en h2h de fútbol americano pero sí en soccer
                            for name, price in outcomes.items():
                                if name not in (home_team, away_team):
                                    _save_odd(db, match.id, bookmaker_name, "1x2_draw", price)

                        elif market_key == "totals":
                            for outcome in market.get("outcomes", []):
                                point = outcome.get("point", 0)
                                name = outcome.get("name", "")
                                price = outcome.get("price")
                                if abs(point - 2.5) < 0.01:
                                    if name == "Over":
                                        _save_odd(db, match.id, bookmaker_name, "over_2.5", price)
                                    elif name == "Under":
                                        _save_odd(db, match.id, bookmaker_name, "under_2.5", price)

                saved += 1
            except Exception as e:
                log.warning(f"Error procesando evento de cuotas: {e}")
                continue

    return saved


def _save_odd(db, match_id: int, bookmaker: str, market: str, odds_value: float | None):
    """Guarda una cuota individual en la DB."""
    if odds_value is None or odds_value <= 1.0:
        return
    implied_prob = 1 / odds_value
    odd = Odds(
        match_id=match_id,
        bookmaker=bookmaker,
        market=market,
        odds_value=odds_value,
        implied_probability=implied_prob,
        captured_at=datetime.now(timezone.utc),
    )
    db.add(odd)


def fetch_and_save_all_odds() -> dict:
    """
    Descarga cuotas de todas las ligas configuradas.
    Siempre completa todas las ligas aunque alguna falle.
    Retorna dict con resultados por liga: {"ok": [...], "failed": [...], "total": int}
    """
    ok_leagues = []
    failed_leagues = []
    total = 0

    for league_name, league_info in LEAGUES.items():
        sport_key = league_info["odds_api_key"]
        log.info(f"Descargando cuotas: {league_name} ({sport_key})")
        try:
            data = fetch_upcoming_odds(sport_key, timeout=10)
            saved = save_odds_to_db(data, league_name)
            log.info(f"  -> {saved} partidos guardados ({league_name})")
            total += saved
            ok_leagues.append(league_name)
        except Exception as e:
            log.warning(f"  -> FALLO {league_name}: {e}. Continuando con otras ligas.")
            failed_leagues.append(league_name)

    log.info(f"Fetch completado: {total} partidos | OK: {len(ok_leagues)} ligas | Fallos: {len(failed_leagues)} ligas")
    return {"ok": ok_leagues, "failed": failed_leagues, "total": total}


def get_best_odds_by_market(db, match_id: int) -> dict:
    """Retorna la mejor cuota por mercado para un partido dado."""
    from database.models import Odds
    from sqlalchemy import func

    results = {}
    markets = ["over_2.5", "under_2.5", "btts_yes", "btts_no", "1x2_home", "1x2_draw", "1x2_away"]

    for market in markets:
        best = (
            db.query(Odds)
            .filter(Odds.match_id == match_id, Odds.market == market)
            .order_by(Odds.odds_value.desc())
            .first()
        )
        if best:
            results[market] = {
                "odds": best.odds_value,
                "bookmaker": best.bookmaker,
                "implied_prob": best.implied_probability,
            }

    return results
