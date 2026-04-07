import io
import requests
import pandas as pd
from datetime import datetime, timezone
from database.db import get_db
from database.queries import upsert_match
from config import LEAGUES, FOOTBALL_DATA_BASE_URL, HISTORICAL_SEASONS
from utils.logger import log


def _season_to_years(season_code: str):
    """Convierte '2526' a (2025, 2026)."""
    y1 = int("20" + season_code[:2])
    y2 = int("20" + season_code[2:])
    return y1, y2


def _download_csv(league_code: str, season: str) -> pd.DataFrame | None:
    url = f"{FOOTBALL_DATA_BASE_URL}/{season}/{league_code}.csv"
    try:
        response = requests.get(url, timeout=30)
        response.raise_for_status()
        df = pd.read_csv(io.StringIO(response.text), on_bad_lines="skip")
        # Filtrar filas sin datos mínimos
        df = df.dropna(subset=["HomeTeam", "AwayTeam", "FTHG", "FTAG"])
        return df
    except requests.exceptions.HTTPError as e:
        if response.status_code == 404:
            log.debug(f"CSV no encontrado (temporada en curso o no disponible): {url}")
        else:
            log.warning(f"Error descargando {url}: {e}")
        return None
    except Exception as e:
        log.warning(f"Error procesando {url}: {e}")
        return None


def _parse_date(date_str: str) -> datetime | None:
    for fmt in ("%d/%m/%Y", "%d/%m/%y", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(date_str.strip(), fmt)
            return dt.replace(tzinfo=timezone.utc)
        except (ValueError, AttributeError):
            continue
    return None


def _save_matches_to_db(df: pd.DataFrame, league_name: str):
    saved = 0
    with get_db() as db:
        for _, row in df.iterrows():
            date = _parse_date(str(row.get("Date", "")))
            if date is None:
                continue
            try:
                home_goals = int(row["FTHG"])
                away_goals = int(row["FTAG"])
            except (ValueError, TypeError):
                continue

            upsert_match(
                db=db,
                league=league_name,
                home_team=str(row["HomeTeam"]).strip(),
                away_team=str(row["AwayTeam"]).strip(),
                match_date=date,
                status="finished",
                home_goals=home_goals,
                away_goals=away_goals,
            )
            saved += 1
    return saved


def download_historical_data(leagues: dict = None, seasons: list = None):
    """Descarga CSVs históricos y los guarda en la DB."""
    if leagues is None:
        leagues = LEAGUES
    if seasons is None:
        seasons = HISTORICAL_SEASONS

    total = 0
    for league_name, league_info in leagues.items():
        code = league_info.get("football_data_code")
        if not code:
            log.info(f"  -> {league_name}: sin datos históricos en football-data.co.uk (solo cuotas)")
            continue
        for season in seasons:
            log.info(f"Descargando {league_name} temporada {season}...")
            df = _download_csv(code, season)
            if df is not None and not df.empty:
                saved = _save_matches_to_db(df, league_name)
                log.info(f"  -> {saved} partidos guardados ({league_name} {season})")
                total += saved
            else:
                log.debug(f"  -> Sin datos para {league_name} {season}")

    log.info(f"Descarga histórica completada: {total} partidos en total.")
    return total


def update_current_season(leagues: dict = None):
    """Descarga el CSV de la temporada actual para cada liga."""
    if leagues is None:
        leagues = LEAGUES

    current_year = datetime.now().year
    # Determinar código de temporada actual
    # Si estamos entre julio y diciembre: temporada empieza este año
    month = datetime.now().month
    if month >= 7:
        season = f"{str(current_year)[2:]}{str(current_year + 1)[2:]}"
    else:
        season = f"{str(current_year - 1)[2:]}{str(current_year)[2:]}"

    total = 0
    for league_name, league_info in leagues.items():
        code = league_info.get("football_data_code")
        if not code:
            continue
        log.info(f"Actualizando temporada actual {season} para {league_name}...")
        df = _download_csv(code, season)
        if df is not None and not df.empty:
            saved = _save_matches_to_db(df, league_name)
            log.info(f"  -> {saved} partidos actualizados ({league_name})")
            total += saved

    return total
