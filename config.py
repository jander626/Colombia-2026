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
# Rotación de keys: índice actual (1, 2 o 3) y lista completa
ODDS_API_KEY_INDEX = int(os.getenv("ODDS_API_KEY_INDEX", "0"))  # 0 = no configurado
ODDS_API_KEYS = {
    1: os.getenv("ODDS_API_KEY_1", ""),
    2: os.getenv("ODDS_API_KEY_2", ""),
    3: os.getenv("ODDS_API_KEY_3", ""),
}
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
    # ── Ligas con datos históricos completos (football-data.co.uk + odds) ──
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
    "Eredivisie": {
        "football_data_code": "N1",
        "odds_api_key": "soccer_netherlands_eredivisie",
    },
    "Primeira Liga": {
        "football_data_code": "P1",
        "odds_api_key": "soccer_portugal_primeira_liga",
    },
    "Süper Lig": {
        "football_data_code": "T1",
        "odds_api_key": "soccer_turkey_super_league",
    },
    "Belgian First Division": {
        "football_data_code": "B1",
        "odds_api_key": "soccer_belgium_first_div",
    },
    # ── Competencias europeas: solo cuotas (equipos ya están en el modelo
    #    a través de sus ligas domésticas; equipos desconocidos usan media) ──
    "Champions League": {
        "football_data_code": None,
        "odds_api_key": "soccer_uefa_champs_league",
    },
    "Europa League": {
        "football_data_code": None,
        "odds_api_key": "soccer_uefa_europa_league",
    },
}

FOOTBALL_DATA_BASE_URL = "https://www.football-data.co.uk/mmz4281"
ODDS_API_BASE_URL = "https://api.the-odds-api.com/v4"

# Temporadas a descargar (formato: "2526" para 2025-2026)
HISTORICAL_SEASONS = ["2122", "2223", "2324", "2425", "2526"]

ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
TAVILY_API_KEY = os.getenv("TAVILY_API_KEY", "")
