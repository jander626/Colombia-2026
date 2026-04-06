import os
from pathlib import Path

# Cargar .env solo en desarrollo local (en Railway las variables vienen de os.environ)
_env_file = Path(__file__).parent / ".env"
if _env_file.exists():
    from dotenv import load_dotenv
    load_dotenv(dotenv_path=_env_file, override=False)

TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")
ODDS_API_KEY = os.getenv("ODDS_API_KEY", "")
DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///data/betting_bot.db")
# Railway provee URLs con prefijo "postgres://" pero SQLAlchemy 2.0 requiere "postgresql://"
if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql://", 1)
TIMEZONE = os.getenv("TIMEZONE", "America/Bogota")
MIN_EDGE = float(os.getenv("MIN_EDGE", "0.05"))
KELLY_FRACTION = float(os.getenv("KELLY_FRACTION", "0.25"))
MAX_STAKE_PCT = float(os.getenv("MAX_STAKE_PCT", "0.05"))
DEFAULT_BANKROLL = float(os.getenv("DEFAULT_BANKROLL", "500000"))

LEAGUES = {
    "Premier League": {
        "football_data_code": "E0",
        "odds_api_key": "soccer_epl",
    },
    "La Liga": {
        "football_data_code": "SP1",
        "odds_api_key": "soccer_spain_la_liga",
    },
    "Serie A": {
        "football_data_code": "I1",
        "odds_api_key": "soccer_italy_serie_a",
    },
    "Bundesliga": {
        "football_data_code": "D1",
        "odds_api_key": "soccer_germany_bundesliga",
    },
    "Ligue 1": {
        "football_data_code": "F1",
        "odds_api_key": "soccer_france_ligue_one",
    },
}

FOOTBALL_DATA_BASE_URL = "https://www.football-data.co.uk/mmz4281"
ODDS_API_BASE_URL = "https://api.the-odds-api.com/v4"

# Temporadas a descargar (formato: "2526" para 2025-2026)
HISTORICAL_SEASONS = ["2122", "2223", "2324", "2425", "2526"]
